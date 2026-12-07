"""Step 2d: simulated key events and the reactive effect, at engine and preview-controller level. Qt-free and offline: events come only from
explicit `press` calls; nothing reads a keyboard, nothing opens a device, no timer is involved (time is passed in)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.app import EditorSession, PreviewController, default_scene_storage
from src.devices import URX_CORE75_SE_ID, get_profile
from src.engine import (BaseLayer, EffectLayer, EngineError, EventLog, Frame, KeyEvent, LayerStack, MAX_EVENTS, Reactive, RenderContext,
                        RenderRuntime, compose, create_effect, effect_info, effect_names, validate_config)
from src.engine.animated import DECAYS, decay_level
from src.engine.colour import quantise_unit
from src.models import ModelError, scene_to_dict

ROOT = Path(__file__).resolve().parent.parent
P = get_profile(URX_CORE75_SE_ID)
RED, GREEN, BLUE, WHITE, BLACK = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (0, 0, 0)


def fx(palette=(WHITE,), **cfg):
    return create_effect("reactive", palette, cfg)


def ctx(events, t, n=4, positions=None, extent=(1.0, 1.0)):
    return RenderContext(t, n, 0.0, positions, tuple(events), extent=extent)


def cov(effect, events, t, **kw):
    return list(effect.render_rgba(ctx(events, t, **kw)).alpha)


# a row of LEDs exactly one key apart: x = 0, .25, .5, .75 with extent (4, 1) -> distances of 1, 2, 3 keys
ROW = ((0.0, 0.5), (0.25, 0.5), (0.5, 0.5), (0.75, 0.5))
ROW_EXTENT = (4.0, 1.0)


# ================================================================== event model
def test_key_event_validation():
    assert KeyEvent(3, 1.5, 7) == KeyEvent(3, 1.5, 7)
    for bad in ({"led": -1, "t": 0.0}, {"led": 1.0, "t": 0.0}, {"led": 0, "t": float("nan")}, {"led": 0, "t": "x"}, {"led": 0, "t": 0.0, "seq": -1}):
        with pytest.raises(EngineError):
            KeyEvent(**bad)


def test_event_log_records_in_order_with_running_sequence_numbers():
    log = EventLog()
    a, b = log.press(5, 0.25), log.press(9, 0.5)
    assert (a.seq, b.seq) == (0, 1) and log.events == (a, b) and len(log) == 2


def test_event_log_is_bounded_and_drops_the_oldest_first():
    log = EventLog()
    for i in range(MAX_EVENTS + 10):
        log.press(i % 5, float(i))
    assert len(log) == MAX_EVENTS == 64
    assert log.events[0].seq == 10 and log.events[-1].seq == MAX_EVENTS + 9
    with pytest.raises(EngineError):
        EventLog(0)


def test_prune_drops_exactly_the_events_that_reached_their_lifetime():
    log = EventLog()
    for t in (0.0, 0.4, 0.9):
        log.press(1, t)
    assert log.prune(1.0, 1.0) == 1 and [e.t for e in log.events] == [0.4, 0.9]       # age 1.0 is expired, age 0.6 is alive
    assert log.prune(1.0, 1.0) == 0
    assert log.prune(5.0, 1.0) == 2 and len(log) == 0


def test_clear_empties_the_log_and_restarts_the_sequence():
    log = EventLog()
    log.press(1, 0.0)
    log.press(2, 0.0)
    log.clear()
    assert len(log) == 0 and log.press(3, 1.0).seq == 0


# ================================================================== decay curves and exact coverage
@pytest.mark.parametrize("kind", DECAYS)
def test_every_decay_starts_full_ends_at_zero_and_never_rises(kind):
    assert decay_level(kind, 0.0) == pytest.approx(1.0) and decay_level(kind, 1.0) == 0.0 and decay_level(kind, 7.0) == 0.0
    levels = [decay_level(kind, i / 200) for i in range(201)]
    assert all(a >= b for a, b in zip(levels, levels[1:])) and all(0.0 <= v <= 1.0 for v in levels)


def test_decay_values_at_known_ages():
    assert decay_level("linear", 0.25) == 0.75
    assert decay_level("ease_out", 0.5) == 0.25
    assert decay_level("exponential", 0.5) < decay_level("linear", 0.5) < 1.0       # drops faster than linear early on
    assert decay_level("ease_out", 0.5) < decay_level("linear", 0.5)


def test_coverage_is_exact_at_fixed_ages_and_expires_at_the_fade_time():
    e = fx(fade_seconds=2.0)
    ev = [KeyEvent(1, 10.0, 0)]
    assert cov(e, ev, 9.0)[1] == 0                                                # before the press: nothing
    assert cov(e, ev, 10.0)[1] == 255                                             # at the press: full
    assert cov(e, ev, 10.5)[1] == quantise_unit(0.75)                             # a quarter of the fade
    assert cov(e, ev, 11.0)[1] == quantise_unit(0.5) and cov(e, ev, 11.0)[0] == 0   # other keys stay transparent
    assert cov(e, ev, 12.0)[1] == 0 and cov(e, ev, 99.0)[1] == 0                  # fade over


def test_no_events_means_a_fully_transparent_layer():
    out = fx().render_rgba(ctx([], 3.0))
    assert set(out.alpha) == {0}


def test_events_on_leds_outside_the_frame_are_ignored():
    assert cov(fx(), [KeyEvent(99, 0.0, 0)], 0.1) == [0, 0, 0, 0]


# ================================================================== overlapping events
def test_overlapping_presses_on_one_key_use_the_newest_and_never_add_up():
    e = fx(fade_seconds=1.0)
    ev = [KeyEvent(2, 0.0, 0), KeyEvent(2, 0.5, 1)]
    assert cov(e, ev, 0.6)[2] == quantise_unit(0.9)                               # the newer press (age 0.1) wins; 0.4 + 0.9 is not summed
    assert max(cov(e, ev, 0.5)) == 255


def test_presses_on_different_keys_are_independent_and_simultaneous():
    e = fx(fade_seconds=1.0)
    ev = [KeyEvent(0, 0.0, 0), KeyEvent(3, 0.5, 1)]
    assert cov(e, ev, 0.5) == [quantise_unit(0.5), 0, 0, 255]


def test_simultaneous_presses_of_the_same_key_tie_to_the_newest_event():
    e = fx([RED, GREEN], fade_seconds=1.0, colour_mode="step")
    out = e.render_rgba(ctx([KeyEvent(1, 0.0, 0), KeyEvent(1, 0.0, 1)], 0.2))
    assert out.frame.colors()[1] == GREEN                                         # seq 1 (the newer one) is palette[1]


# ================================================================== colour
def test_fixed_colour_mode_uses_the_first_palette_colour_for_every_press():
    out = fx([RED, GREEN, BLUE]).render_rgba(ctx([KeyEvent(0, 0.0, 0), KeyEvent(1, 0.0, 1), KeyEvent(2, 0.0, 2)], 0.1))
    assert out.frame.colors()[:3] == [RED, RED, RED]


def test_step_colour_mode_takes_the_next_palette_colour_on_every_press_and_wraps():
    log = EventLog()
    for led in (0, 1, 2, 3):
        log.press(led, 0.0)
    out = fx([RED, GREEN, BLUE], colour_mode="step").render_rgba(ctx(log.events, 0.1))
    assert out.frame.colors() == [RED, GREEN, BLUE, RED]


# ================================================================== trail
def test_trail_radius_zero_lights_only_the_pressed_key():
    assert cov(fx(trail_radius=0.0), [KeyEvent(1, 0.0, 0)], 0.0, positions=ROW, extent=ROW_EXTENT) == [0, 255, 0, 0]


def test_trail_falls_off_linearly_with_distance_in_key_units_and_stops_at_the_radius():
    e = fx(trail_radius=3.0, fade_seconds=1.0)
    c = cov(e, [KeyEvent(0, 0.0, 0)], 0.0, positions=ROW, extent=ROW_EXTENT)
    assert c == [255, quantise_unit(1 - 1 / 3), quantise_unit(1 - 2 / 3), 0]      # 1 key away: 2/3, 2 keys: 1/3, 3 keys (= radius): none


def test_trail_fades_with_the_press_and_vanishes_with_it():
    e = fx(trail_radius=3.0, fade_seconds=1.0)
    c = cov(e, [KeyEvent(0, 0.0, 0)], 0.5, positions=ROW, extent=ROW_EXTENT)
    assert c[0] == quantise_unit(0.5) and c[1] == quantise_unit(0.5 * (2 / 3))
    assert cov(e, [KeyEvent(0, 0.0, 0)], 1.0, positions=ROW, extent=ROW_EXTENT) == [0, 0, 0, 0]


def test_trail_uses_the_real_distance_including_the_vertical_direction():
    pos = ((0.5, 0.0), (0.5, 0.5), (0.5, 1.0))
    e = fx(trail_radius=4.0)
    c = cov(e, [KeyEvent(0, 0.0, 0)], 0.0, n=3, positions=pos, extent=(10.0, 4.0))      # 2 keys and 4 keys below
    assert c == [255, quantise_unit(0.5), 0]


def test_trail_overlap_takes_the_strongest_contribution_without_adding():
    e = fx(trail_radius=3.0)
    ev = [KeyEvent(0, 0.0, 0), KeyEvent(2, 0.0, 1)]
    c = cov(e, ev, 0.0, positions=ROW, extent=ROW_EXTENT)
    assert c[1] == quantise_unit(1 - 1 / 3) and c[0] == 255 and c[2] == 255          # LED 1 is 1 key from both: still 2/3, not 4/3


def test_trail_skips_leds_without_a_position_and_needs_positions_at_all():
    pos = ((0.0, 0.5), None, (0.5, 0.5), None)
    e = fx(trail_radius=4.0)
    c = cov(e, [KeyEvent(0, 0.0, 0)], 0.0, positions=pos, extent=ROW_EXTENT)
    assert c[1] == 0 and c[3] == 0 and c[2] > 0
    assert cov(e, [KeyEvent(0, 0.0, 0)], 0.0, positions=None) == [255, 0, 0, 0]     # no positions: only the pressed key


def test_a_press_on_an_led_without_a_position_is_ignored():
    pos = (None, (0.25, 0.5), (0.5, 0.5), (0.75, 0.5))                # LED 0 is an unmapped key: it never starts a flash
    assert cov(fx(trail_radius=4.0), [KeyEvent(0, 0.0, 0)], 0.0, positions=pos, extent=ROW_EXTENT) == [0, 0, 0, 0]


# ================================================================== settings and registry
def test_reactive_is_in_the_catalog_with_registry_driven_metadata():
    assert "reactive" in effect_names()
    info = effect_info("reactive")
    assert info.uses_palette and info.min_palette == 1 and info.uses_positions and not info.uses_speed and not info.uses_direction
    assert [p.key for p in info.params] == ["fade_seconds", "decay", "trail_radius", "colour_mode"]
    assert validate_config(info, {}) == {"fade_seconds": 1.0, "decay": "linear", "trail_radius": 0.0, "colour_mode": "fixed"}
    assert isinstance(create_effect("reactive"), Reactive) and create_effect("reactive").palette == (WHITE,)


@pytest.mark.parametrize("bad", [{"fade_seconds": 0.0}, {"fade_seconds": 11.0}, {"decay": "bounce"}, {"trail_radius": -1.0},
                                 {"trail_radius": 9.0}, {"colour_mode": "random"}, {"nonsense": 1}])
def test_invalid_reactive_settings_are_refused_not_ignored(bad):
    with pytest.raises(EngineError):
        create_effect("reactive", (WHITE,), bad)


def test_reactive_needs_at_least_one_palette_colour_when_given_explicitly():
    from src.engine.params import check_palette
    with pytest.raises(EngineError):
        check_palette(effect_info("reactive"), ())


# ================================================================== compositing with the base layer
def stack(effect, base=BLUE, n=4, **kw):
    return LayerStack(BaseLayer(Frame.filled(n, base)), (EffectLayer("r", "r", effect, **kw),))


def test_reactive_leaves_the_base_colours_untouched_where_there_is_no_flash():
    rt = RenderRuntime(events=(KeyEvent(1, 0.0, 0),))
    out = compose(stack(fx([RED])), 0.0, rt).colors()
    assert out == [BLUE, RED, BLUE, BLUE]


def test_a_fading_flash_blends_back_into_the_base_with_the_documented_formula():
    rt = RenderRuntime(events=(KeyEvent(1, 0.0, 0),))
    half = compose(stack(fx([RED], fade_seconds=1.0)), 0.5, rt).colors()[1]
    c = quantise_unit(0.5)
    assert half == tuple((u * (255 - c) + r * c + 127) // 255 for u, r in zip(BLUE, RED))
    assert compose(stack(fx([RED], fade_seconds=1.0)), 1.0, rt).colors() == [BLUE] * 4


def test_the_layer_mask_limits_where_the_flash_is_painted():
    rt = RenderRuntime(events=(KeyEvent(0, 0.0, 0), KeyEvent(1, 0.0, 1)))
    out = compose(stack(fx([RED]), mask=frozenset({1})), 0.0, rt).colors()
    assert out == [BLUE, RED, BLUE, BLUE]


def test_disabled_reactive_layer_ignores_events():
    rt = RenderRuntime(events=(KeyEvent(1, 0.0, 0),))
    assert compose(stack(fx([RED]), enabled=False), 0.0, rt).colors() == [BLUE] * 4


def test_rendering_is_deterministic():
    rt = RenderRuntime(events=(KeyEvent(1, 0.0, 0), KeyEvent(2, 0.2, 1)), positions=ROW, extent=ROW_EXTENT)
    st = stack(fx([RED, GREEN], trail_radius=2.0, decay="exponential", colour_mode="step"))
    assert compose(st, 0.3, rt) == compose(st, 0.3, rt)


# ================================================================== PreviewController: presses, expiry, pause, reset
def session(tmp_path):
    return EditorSession(P, default_scene_storage(tmp_path))


def reactive_session(tmp_path, **cfg):
    s = session(tmp_path)
    lid = s.add_effect_layer("reactive", use_selection=False)
    for k, v in cfg.items():
        s.set_layer_param(lid, k, v)
    return s, lid, PreviewController(P)


def lit(preview, scene, key):
    return preview.key_colors(scene)[key]


def test_a_press_is_recorded_without_the_clock_running_and_needs_ticks_afterwards(tmp_path):
    s, lid, pv = reactive_session(tmp_path)
    assert not pv.needs_ticks(s.scene)                                    # a configured reactive layer with no events: nothing to run
    pv.pause()                                                            # even with the clock stopped ...
    assert pv.press_key(s.scene, "A")                                     # ... a mapped key press is accepted
    assert pv.needs_ticks(s.scene) and lit(pv, s.scene, "A") == WHITE


def test_unmapped_keys_and_scenes_without_an_enabled_reactive_layer_record_nothing(tmp_path):
    s, lid, pv = reactive_session(tmp_path)
    assert not pv.press_key(s.scene, "Tab") and len(pv.events) == 0       # Tab has no RGB mapping
    s.set_layer_enabled(lid, False)
    assert not pv.can_press(s.scene) and not pv.press_key(s.scene, "A") and len(pv.events) == 0
    s2 = session(tmp_path / "other")
    assert not PreviewController(P).press_key(s2.scene, "A")


def test_a_flash_fades_with_animation_time_and_expires_so_ticks_are_no_longer_needed(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=1.0)
    pv.press_key(s.scene, "A")
    assert pv.tick(s.scene, 0.2) is True and pv.needs_ticks(s.scene)
    mid = lit(pv, s.scene, "A")
    assert mid != WHITE and mid != P and mid[0] > 0
    for _ in range(4):
        pv.tick(s.scene, 0.2)
    assert pv.time == pytest.approx(1.0) and len(pv.events) == 0 and not pv.needs_ticks(s.scene)
    assert lit(pv, s.scene, "A") == s.scene.base.to_frame().colors()[P.mapping("A").led_index]     # back to the base colour


def test_the_frame_that_clears_the_last_flash_is_reported_as_changed(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=0.25)
    pv.press_key(s.scene, "A")
    assert pv.tick(s.scene, 0.25) is True and len(pv.events) == 0         # the repaint that removes the flash
    assert pv.tick(s.scene, 0.1) is False                                 # afterwards an idle tick changes nothing


def test_pausing_freezes_the_fade_and_resuming_continues_without_a_jump(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=1.0)
    pv.press_key(s.scene, "A")
    pv.tick(s.scene, 0.25)
    before = lit(pv, s.scene, "A")
    pv.pause()
    assert pv.tick(s.scene, 5.0) is False and lit(pv, s.scene, "A") == before and len(pv.events) == 1
    pv.play()
    pv.tick(s.scene, 0.1)
    assert lit(pv, s.scene, "A") != before and len(pv.events) == 1        # 0.35 s of the 1 s fade has been lived, not 5.35


def test_a_press_while_paused_starts_fading_only_when_playback_resumes(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=1.0)
    pv.pause()
    pv.press_key(s.scene, "A")
    assert lit(pv, s.scene, "A") == WHITE
    pv.tick(s.scene, 3.0)
    assert lit(pv, s.scene, "A") == WHITE
    pv.play()
    pv.tick(s.scene, 0.25)
    assert lit(pv, s.scene, "A") != WHITE


def test_preview_speed_scales_the_fade(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=1.0)
    pv.time_scale = 4.0
    pv.press_key(s.scene, "A")
    pv.tick(s.scene, 0.25)                                                # one animation second
    assert len(pv.events) == 0


def test_reset_clears_events_and_time_but_keeps_play_state(tmp_path):
    s, lid, pv = reactive_session(tmp_path)
    pv.press_key(s.scene, "A")
    pv.tick(s.scene, 0.1)
    pv.reset()
    assert len(pv.events) == 0 and pv.time == 0.0 and pv.playing and lit(pv, s.scene, "A") != WHITE


def test_new_or_loaded_scene_clears_events_through_attach(tmp_path):
    s, lid, pv = reactive_session(tmp_path)
    pv.attach(s)
    pv.press_key(s.scene, "A")
    s.new_scene("Fresh")
    assert len(pv.events) == 0


def test_events_are_dropped_as_soon_as_no_enabled_reactive_layer_is_left(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=5.0)
    pv.press_key(s.scene, "A")
    s.set_layer_enabled(lid, False)
    assert not pv.needs_ticks(s.scene)                                     # nothing reacts any more
    pv.tick(s.scene, 0.1)
    assert len(pv.events) == 0
    s.set_layer_enabled(lid, True)
    assert not pv.needs_ticks(s.scene) and lit(pv, s.scene, "A") != WHITE


def test_several_simultaneous_presses_each_fade_on_their_own_clock(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=1.0)
    pv.press_key(s.scene, "A")
    pv.tick(s.scene, 0.25)
    pv.tick(s.scene, 0.25)                                                 # (one tick advances at most 0.25 s)
    pv.press_key(s.scene, "S")
    pv.press_key(s.scene, "Esc")
    a0, s0 = lit(pv, s.scene, "A"), lit(pv, s.scene, "S")
    assert lit(pv, s.scene, "Esc") == WHITE and s0 == WHITE and a0 != WHITE
    pv.tick(s.scene, 0.25)
    pv.tick(s.scene, 0.25)                                                 # A has now expired, S and Esc are half way
    assert len(pv.events) == 2 and lit(pv, s.scene, "S") != WHITE


def test_phase_of_other_layers_is_unaffected_by_presses_and_expiry(tmp_path):
    s, lid, pv = reactive_session(tmp_path)
    wave = s.add_effect_layer("wave", use_selection=False)
    reference = PreviewController(P)
    for step in range(10):
        if step == 3:
            pv.press_key(s.scene, "A")
        pv.tick(s.scene, 0.1)
        reference.tick(s.scene, 0.1)
    assert pv.phase_clock.phases[wave] == pytest.approx(reference.phase_clock.phases[wave])
    pv.pause()
    p = pv.phase_clock.phases[wave]
    pv.press_key(s.scene, "S")
    pv.tick(s.scene, 1.0)
    assert pv.phase_clock.phases[wave] == p                                # paused: a press moves nothing


def test_editing_the_reactive_layer_keeps_live_events_and_other_phases(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=2.0)
    wave = s.add_effect_layer("wave", use_selection=False)
    pv.press_key(s.scene, "A")
    pv.tick(s.scene, 0.5)
    p = pv.phase_clock.phases[wave]
    s.set_layer_param(lid, "decay", "ease_out")
    s.set_layer_palette(lid, [RED, BLUE])
    assert len(pv.events) == 1 and pv.phase_clock.phases[wave] == p


def test_ticks_stop_being_needed_for_a_reactive_layer_when_the_scene_has_no_press(tmp_path):
    s, lid, pv = reactive_session(tmp_path)
    assert pv.tick(s.scene, 0.1) is False


# ================================================================== never persisted, never hardware
def test_events_and_timestamps_are_never_part_of_the_scene_json(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=1.5, trail_radius=2.0)
    pv.press_key(s.scene, "A")
    pv.tick(s.scene, 0.3)
    text = json.dumps(scene_to_dict(s.scene))
    assert "event" not in text.lower() and "seq" not in text and "0.3" not in text
    cfg = json.loads(text)["layers"][0]["config"]
    assert set(cfg) == {"fade_seconds", "decay", "trail_radius", "colour_mode"}
    s.save()
    saved = "".join(p.read_text() for p in Path(tmp_path).rglob("*.json"))
    assert "event" not in saved.lower() and '"seq"' not in saved


def test_reactive_layer_round_trips_and_older_builds_would_reject_it_clearly(tmp_path):
    from src.models import scene_from_dict
    s, lid, pv = reactive_session(tmp_path, decay="exponential", trail_radius=1.5, colour_mode="step")
    again = scene_from_dict(json.loads(json.dumps(scene_to_dict(s.scene))))
    assert again == s.scene and again.get_layer(lid).config["decay"] == "exponential"
    assert scene_to_dict(s.scene)["schema_version"] == 1                    # unchanged
    d = json.loads(json.dumps(scene_to_dict(s.scene)))
    d["layers"][0]["effect_type"] = "reactive_v9"                           # what a build without 'reactive' sees: an unknown type
    with pytest.raises(Exception) as e:
        scene_from_dict(d)
    assert "reactive_v9" in str(e.value) and "unsupported effect type" in str(e.value)


def test_invalid_reactive_layer_data_is_refused_by_the_model(tmp_path):
    s, lid, pv = reactive_session(tmp_path)
    with pytest.raises(ModelError):
        s.scene.get_layer(lid).changed(config={"fade_seconds": -1})
    with pytest.raises(ModelError):
        s.scene.get_layer(lid).changed(config={"decay": "nope", "fade_seconds": 1.0, "trail_radius": 0.0, "colour_mode": "fixed"})


def test_engine_and_app_code_for_events_import_no_qt_and_no_hardware_modules():
    code = ("import sys; sys.modules['hid']=None; sys.modules['usb']=None\n"
            f"sys.path.insert(0, r'{ROOT}')\n"
            "import src.engine, src.app\n"
            "bad = [m for m in sys.modules if sys.modules[m] is not None and (m.split('.')[0] in ('PySide6','hid','usb') or m in ('src.hid_device','src.controller','src.recovery'))]\n"
            "print('BAD', bad)\n")
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert out.returncode == 0 and "BAD []" in out.stdout, out.stdout + out.stderr


def test_no_keyboard_listener_or_hardware_name_appears_in_the_event_code():
    for rel in ("src/engine/runtime.py", "src/engine/animated.py", "src/app/preview.py", "gui/preview_driver.py"):
        text = (ROOT / rel).read_text(encoding="utf-8").lower()
        for needle in ("pynput", "keyboard.hook", "import hid", "import usb", "win32api", "getasynckeystate", "setwindowshookex", "import keyboard"):
            assert needle not in text, (rel, needle)


# ================================================================== key-mask semantics (review correction)
def mctx(events, t, mask, positions=ROW, extent=ROW_EXTENT, n=4):
    return RenderContext(t, n, 0.0, positions, tuple(events), extent=extent, mask=None if mask is None else frozenset(mask))


def mcov(effect, events, t, mask, **kw):
    return list(effect.render_rgba(mctx(events, t, mask, **kw)).alpha)


def test_engine_case_1_an_event_outside_the_mask_is_ignored_even_next_to_masked_keys():
    e = fx(trail_radius=3.0)
    assert mcov(e, [KeyEvent(3, 0.0, 0)], 0.0, mask={0, 1}) == [0, 0, 0, 0]          # LED 3 is outside {0, 1}: no flash, no trail


def test_engine_case_2_an_event_inside_the_mask_still_trails():
    e = fx(trail_radius=3.0)
    c = mcov(e, [KeyEvent(0, 0.0, 0)], 0.0, mask={0, 1})
    assert c[0] == 255 and c[1] == quantise_unit(1 - 1 / 3)


def test_engine_case_3_the_trail_reaches_only_leds_inside_the_mask():
    e = fx(trail_radius=3.0)
    c = mcov(e, [KeyEvent(0, 0.0, 0)], 0.0, mask={0, 2})                              # LED 1 is mapped and close, but outside the mask
    assert c[0] == 255 and c[1] == 0 and c[2] == quantise_unit(1 - 2 / 3) and c[3] == 0


def test_engine_case_4_unmapped_leds_neither_start_nor_receive():
    pos = ((0.0, 0.5), None, (0.5, 0.5), None)                                        # LEDs 1 and 3 are unmapped
    e = fx(trail_radius=8.0)
    assert mcov(e, [KeyEvent(0, 0.0, 0)], 0.0, mask=None, positions=pos)[1::2] == [0, 0]
    assert mcov(e, [KeyEvent(1, 0.0, 0), KeyEvent(3, 0.0, 1)], 0.0, mask=None, positions=pos) == [0, 0, 0, 0]
    assert mcov(e, [KeyEvent(0, 0.0, 0)], 0.0, mask={0, 1, 2, 3}, positions=pos)[1::2] == [0, 0]       # a mask cannot make them reactive


def test_the_mask_context_is_filled_in_per_layer_by_the_compositor():
    a = EffectLayer("a", "a", fx([RED]), mask=frozenset({0}))
    b = EffectLayer("b", "b", fx([GREEN]), mask=frozenset({1}))
    st = LayerStack(BaseLayer(Frame.filled(4, BLUE)), (a, b))
    rt = RenderRuntime(events=(KeyEvent(0, 0.0, 0), KeyEvent(1, 0.0, 1), KeyEvent(2, 0.0, 2)), positions=ROW, extent=ROW_EXTENT)
    assert compose(st, 0.0, rt).colors() == [RED, GREEN, BLUE, BLUE]                  # each layer reacts only to presses inside its own mask


# --- the same four cases through the preview controller (real device profile, real key mapping)
def masked_session(tmp_path, keys, **cfg):
    s, lid, pv = reactive_session(tmp_path, **cfg)
    s.set_layer_mask(lid, keys)
    return s, lid, pv


def changed_leds(pv, scene):
    base = scene.base.to_frame().colors()
    return {i for i, (a, b) in enumerate(zip(pv.frame(scene).colors(), base)) if a != b}


def led(key):
    return P.mapping(key).led_index


def test_case_1_pressing_a_key_outside_the_mask_is_rejected_and_creates_no_event(tmp_path):
    s, lid, pv = masked_session(tmp_path, ["Q", "W"])
    assert pv.press_rejection(s.scene, "E") == "masked" and pv.press_rejection(s.scene, "Q") is None
    assert not pv.press_key(s.scene, "E") and len(pv.events) == 0 and not pv.needs_ticks(s.scene)
    assert not pv.press_key(s.scene, "Esc") and len(pv.events) == 0
    assert changed_leds(pv, s.scene) == set()


def test_case_2_pressing_a_key_inside_the_mask_is_accepted_and_can_trail(tmp_path):
    s, lid, pv = masked_session(tmp_path, ["Q", "W", "E"], trail_radius=2.0, fade_seconds=1.0)
    assert pv.press_key(s.scene, "Q") and len(pv.events) == 1
    assert changed_leds(pv, s.scene) == {led("Q"), led("W")}                           # W is 1 key away (inside the radius); E is exactly 2 (not)


def test_case_3_the_trail_output_is_limited_to_mapped_keys_inside_the_mask(tmp_path):
    keys = ["Q", "W", "A"]
    s, lid, pv = masked_session(tmp_path, keys, trail_radius=8.0, fade_seconds=5.0)
    for k in keys:
        assert pv.press_key(s.scene, k)
    assert changed_leds(pv, s.scene) == {led(k) for k in keys}                         # E, S, Esc ... are mapped and near, but outside the mask
    base = s.scene.base.to_frame().colors()
    for outside in ("E", "R", "S", "D", "Esc"):
        assert pv.key_colors(s.scene)[outside] == base[led(outside)]


def test_case_3b_with_no_mask_the_trail_reaches_mapped_keys_only(tmp_path):
    s, lid, pv = reactive_session(tmp_path, trail_radius=8.0, fade_seconds=5.0)
    assert pv.press_key(s.scene, "A")
    got = changed_leds(pv, s.scene)
    assert len(got) > 1 and got <= {m.led_index for m in P.mappings}                  # a real trail, and nothing outside the mapping


def test_case_4_unmapped_keys_never_generate_or_receive_led_output(tmp_path):
    s, lid, pv = reactive_session(tmp_path, trail_radius=8.0, fade_seconds=5.0)
    assert pv.press_rejection(s.scene, "Tab") == "unmapped" and not pv.press_key(s.scene, "Tab")
    for k in [m.key_id for m in P.mappings]:
        pv.press_key(s.scene, k)                                                       # every mapped key at once, biggest trail
    mapped = {m.led_index for m in P.mappings}
    unmapped_leds = set(range(P.led_count)) - mapped
    assert len(pv.events) == len(mapped) and unmapped_leds
    assert changed_leds(pv, s.scene) <= mapped
    frame, base = pv.frame(s.scene).colors(), s.scene.base.to_frame().colors()
    assert all(frame[i] == base[i] for i in unmapped_leds)                             # every unmapped LED is exactly its base colour


def test_with_two_reactive_layers_a_press_is_accepted_if_any_layer_admits_it_and_each_reacts_only_inside_its_mask(tmp_path):
    s, lid, pv = masked_session(tmp_path, ["Q"], fade_seconds=5.0)
    b = s.add_effect_layer("reactive", use_selection=False)
    s.set_layer_mask(b, ["Esc"])
    s.set_layer_palette(b, [GREEN])
    assert pv.press_rejection(s.scene, "W") == "masked"                                # neither layer admits W
    assert pv.press_key(s.scene, "Q") and pv.press_key(s.scene, "Esc")
    assert changed_leds(pv, s.scene) == {led("Q"), led("Esc")}
    assert lit(pv, s.scene, "Q") == WHITE and lit(pv, s.scene, "Esc") == GREEN         # Esc's flash comes from layer b only


def test_a_mask_edit_hides_old_events_on_keys_that_are_now_masked_out_without_losing_them(tmp_path):
    s, lid, pv = reactive_session(tmp_path, fade_seconds=5.0)
    assert pv.press_key(s.scene, "A") and lit(pv, s.scene, "A") == WHITE
    s.set_layer_mask(lid, ["Q"])
    assert lit(pv, s.scene, "A") != WHITE                                               # the layer no longer paints A
    s.clear_layer_mask(lid)
    assert lit(pv, s.scene, "A") == WHITE and len(pv.events) == 1


# ================================================================== undo / redo and the lifetime of events (attached preview)
def attached(tmp_path, **cfg):
    s, lid, pv = reactive_session(tmp_path, **cfg)
    pv.attach(s)
    return s, lid, pv


def test_events_survive_undo_and_redo_of_unrelated_settings_while_a_reactive_layer_remains(tmp_path):
    s, lid, pv = attached(tmp_path, fade_seconds=5.0)
    wave = s.add_effect_layer("wave", use_selection=False)
    assert pv.press_key(s.scene, "A") and pv.press_key(s.scene, "S")
    events = pv.events.events
    s.set_layer_speed(wave, 2.5)
    s.set_layer_opacity(wave, 0.4)
    s.set_layer_param(lid, "decay", "ease_out")                                         # a setting of the reactive layer itself
    s.set_layer_palette(lid, [RED, BLUE])
    s.set_selection(["A"])
    s.apply_color(GREEN)                                                                # a base colour edit
    assert pv.events.events == events
    for _ in range(5):
        s.undo()
        assert pv.events.events == events
    for _ in range(5):
        s.redo()
        assert pv.events.events == events
    assert s.scene.get_layer(lid).config["decay"] == "ease_out" and len(pv.events) == 2


def test_events_are_cleared_at_once_when_the_last_reactive_layer_is_removed_and_not_resurrected(tmp_path):
    s, lid, pv = attached(tmp_path, fade_seconds=5.0)
    pv.press_key(s.scene, "A")
    s.remove_layer(lid)
    assert len(pv.events) == 0                                                          # no tick needed
    s.undo()                                                                            # the layer is back ...
    assert s.scene.get_layer(lid) and len(pv.events) == 0 and not pv.needs_ticks(s.scene)       # ... but the old flash is gone
    assert pv.press_key(s.scene, "A") and len(pv.events) == 1


def test_events_are_cleared_at_once_when_the_last_reactive_layer_is_disabled(tmp_path):
    s, lid, pv = attached(tmp_path, fade_seconds=5.0)
    pv.press_key(s.scene, "A")
    s.set_layer_enabled(lid, False)
    assert len(pv.events) == 0
    s.set_layer_enabled(lid, True)
    assert len(pv.events) == 0 and not pv.needs_ticks(s.scene)
    pv.press_key(s.scene, "A")
    s.undo()                                                                            # undo of the enable: disabled again
    assert len(pv.events) == 0 and not pv.can_press(s.scene)


def test_events_stay_while_any_other_enabled_reactive_layer_remains(tmp_path):
    s, lid, pv = attached(tmp_path, fade_seconds=5.0)
    other = s.add_effect_layer("reactive", use_selection=False)
    pv.press_key(s.scene, "A")
    events = pv.events.events
    s.set_layer_enabled(lid, False)
    assert pv.events.events == events
    s.remove_layer(other)
    assert len(pv.events) == 0                                                          # now none is left


def test_undoing_back_past_the_creation_of_the_only_reactive_layer_clears_events(tmp_path):
    s, lid, pv = attached(tmp_path)
    pv.press_key(s.scene, "A")
    while s.scene.layers:
        s.undo()
    assert len(pv.events) == 0
