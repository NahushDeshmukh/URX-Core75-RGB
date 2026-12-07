"""GUI Step 2c: animated preview, timer lifecycle, generated effect controls, palette editor, drag-and-undo. Headless (offscreen); needs
PySide6 (project .venv only), skipped otherwise. Offline: no HID, no packets."""
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QObject, Qt                          # noqa: E402
from PySide6.QtTest import QTest                                # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget            # noqa: E402

from gui.app import build_session                               # noqa: E402
from gui.keyboard_widget import KeyboardWidget                  # noqa: E402
from gui.main_window import MainWindow                          # noqa: E402
from src.app import BASE_LAYER                                  # noqa: E402
from src.engine import BlendMode, EffectInfo, ParamSpec, StaticColor, validate_config   # noqa: E402
from src.engine.frame import EngineError                        # noqa: E402
from src.models import EffectTypeSpec, ModelError, register_effect_type   # noqa: E402
from src.models import layer_models as LM                       # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


class StubDialogs:
    def __init__(self):
        self.colour, self.errors = (10, 20, 30), []

    def confirm(self, title, text):
        return True

    def ask_text(self, title, label, default=""):
        return None

    def ask_unsaved(self, text):
        return "discard"

    def error(self, text):
        self.errors.append(text)

    def pick_color(self, initial):
        return self.colour                                   # a scripted answer; None would mean "cancelled"


def make_window(tmp_path):
    d = StubDialogs()
    w = MainWindow(build_session(tmp_path), dialogs=d)
    w.resize(1560, 900)
    w.d = d
    return w


@pytest.fixture
def win(qapp, tmp_path):
    w = make_window(tmp_path)
    yield w
    w.driver.shutdown()
    w.session._listeners.clear()
    w.close()


class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def hist(w):
    return len(w.session._undo)


def phase(w, layer_id="layer-1"):
    return w.preview.phase_clock.phases[layer_id]


def add(w, effect_type, **kw):
    return w.session.add_effect_layer(effect_type, use_selection=False, **kw)


def run_frames(w, n, dt=0.05):
    for _ in range(n):
        w.driver.step(dt)


# ================================================================== timer lifecycle
def test_timer_defaults_to_30_fps_and_uses_the_preview_controllers_clock(win):
    assert win.preview.settings.preview_fps == 30 and win.driver.timer.interval() == 33
    assert win.driver.preview is win.preview and win.transport.preview is win.preview                  # one clock, not a second one
    assert not hasattr(win.driver, "clock") and not hasattr(win.driver, "phase_clock")
    assert win.driver.timer.timerType() == Qt.PreciseTimer


def test_timer_runs_only_while_playing_and_something_animated_is_visible(win):
    s, d = win.session, win.driver
    assert not d.running                                                   # empty scene
    add(win, "static")
    add(win, "gradient")
    assert not d.running                                                   # nothing that moves
    w = add(win, "wave")
    assert d.running
    win.transport.play.click()                                             # pause
    assert not d.running and not win.preview.playing and win.transport.play.text() == "Play"
    win.transport.play.click()                                             # play
    assert d.running and win.transport.play.text() == "Pause"
    s.set_layer_enabled(w, False)
    assert not d.running                                                   # the only animated layer is off
    s.set_layer_enabled(w, True)
    assert d.running
    s.set_layer_speed(w, 0)
    assert not d.running                                                   # speed 0 = frozen: nothing to animate
    s.set_layer_speed(w, 1.0)
    assert d.running
    win.toolbar.mode.setCurrentIndex(win.toolbar.mode.findData("base"))
    win.toolbar.mode.activated.emit(win.toolbar.mode.currentIndex())
    assert not d.running and "Base-only" in win.transport.status.text()    # base-only view shows no animation
    win.toolbar.mode.setCurrentIndex(win.toolbar.mode.findData("composite"))
    win.toolbar.mode.activated.emit(win.toolbar.mode.currentIndex())
    assert d.running


def test_timer_follows_undo_redo_and_new_scene(win):
    s, d = win.session, win.driver
    w = add(win, "wave")
    assert d.running
    s.undo()
    assert not d.running
    s.redo()
    assert d.running
    s.new_scene()
    assert not d.running


def test_paused_or_idle_time_is_never_accumulated(win):
    clock = FakeClock()
    win.driver._now = clock
    w = add(win, "wave")
    win.driver.timer.stop()
    win.driver._last = None
    win.driver.sync()                                                      # (re)start: reference time = now (100.0)
    clock.t = 100.033
    win.driver._on_timeout()
    p1 = phase(win, w)
    assert p1 == pytest.approx(0.033 / 4.0)
    win.transport.play.click()                                             # pause
    clock.t = 5000.0                                                       # a very long pause
    win.transport.play.click()                                             # play again: reference time taken NOW
    clock.t = 5000.033
    win.driver._on_timeout()
    assert phase(win, w) == pytest.approx(p1 + 0.033 / 4.0)                # only the 33 ms since playing resumed
    assert win.preview.time == pytest.approx(0.066)


def test_slow_frames_do_not_cause_large_jumps(win):
    clock = FakeClock()
    win.driver._now = clock
    w = add(win, "wave")
    win.driver.timer.stop(); win.driver._last = None; win.driver.sync()
    clock.t += 7.0                                                         # the GUI froze for 7 seconds
    win.driver._on_timeout()
    assert phase(win, w) == pytest.approx(0.25 / 4.0)                      # capped to one max step (0.25 s)
    assert win.preview.time == pytest.approx(0.25)
    assert win.driver.step(100.0) is True and win.preview.time == pytest.approx(0.5)


def test_the_real_timer_ticks_while_playing_and_stops_when_paused(win):
    w = add(win, "wave")
    t0 = win.driver.ticks
    QTest.qWait(250)
    assert win.driver.ticks - t0 >= 3 and phase(win, w) > 0 and win.preview.time > 0
    win.transport.play.click()
    n, tm = win.driver.ticks, win.preview.time
    QTest.qWait(150)
    assert win.driver.ticks == n and win.preview.time == tm                # no ticks, no time while paused


def test_closing_the_window_stops_the_timer_for_good(qapp, tmp_path):
    w = make_window(tmp_path)
    add(w, "wave")
    assert w.driver.running
    w.close()
    assert not w.driver.running and w.driver._closed
    w.driver.sync()
    assert not w.driver.running                                            # nothing can restart it
    n = w.driver.ticks
    QTest.qWait(100)
    assert w.driver.ticks == n


def test_a_declined_close_keeps_the_animation_running(qapp, tmp_path):
    w = make_window(tmp_path)
    add(w, "wave")
    w.d.ask_unsaved = lambda text: "cancel"
    w.close()
    assert w.driver.running and not w.driver._closed
    w.driver.shutdown()
    w.session._listeners.clear()
    w.d.ask_unsaved = lambda text: "discard"
    w.close()


# ================================================================== transport controls
def test_play_pause_reset_and_preview_speed(win):
    w = add(win, "wave")
    run_frames(win, 10)                                                    # 0.5 s of animation
    assert win.preview.time == pytest.approx(0.5) and win.transport.time.text() == "0:00.50"
    p = phase(win, w)
    win.transport.play.click()
    assert win.driver.step(1.0) is False and phase(win, w) == p and win.transport.status.text() == "Paused"
    win.transport.play.click()
    win.transport.speed.setCurrentIndex(win.transport.speed.findData(2.0))
    win.transport.speed.activated.emit(win.transport.speed.currentIndex())
    assert win.preview.time_scale == 2.0
    win.driver.step(0.1)
    assert phase(win, w) == pytest.approx(p + 0.2 / 4.0)                   # the preview runs twice as fast
    win.transport.reset.click()
    assert dict(win.preview.phase_clock.phases) == {} and win.preview.time == 0.0 and win.transport.time.text() == "0:00.00"
    assert win.preview.playing and win.preview.time_scale == 2.0 and win.driver.running   # reset keeps play state and speed
    assert win.keyboard.displayed_color("A") == win.preview.key_colors(win.session.scene)["A"]       # repainted at phase 0


def test_the_progress_indicator_shows_the_position_in_one_base_period(win):
    add(win, "wave")
    run_frames(win, 20)                                                    # 1.0 s of a 4 s period
    assert win.transport.cycle.value() == pytest.approx(250, abs=2)
    run_frames(win, 60)                                                    # 4.0 s total
    assert win.transport.cycle.value() <= 5 or win.transport.cycle.value() >= 995


def test_a_new_or_loaded_scene_restarts_the_animation(win):
    w = add(win, "wave")
    run_frames(win, 10)
    win.session.rename("Keep"); saved = win.session.save()
    assert phase(win, w) > 0
    win.session.new_scene()
    assert dict(win.preview.phase_clock.phases) == {} and win.preview.time == 0.0
    win.session.load_scene(saved.scene_id)
    assert dict(win.preview.phase_clock.phases) == {} and win.driver.running


# ================================================================== multiple simultaneous effects and layers
def shown(win):
    return dict(win.keyboard._colors)


def test_three_effects_run_together_and_match_the_engine_composite(win):
    s = win.session
    s.set_selection(["A"]); s.apply_color((0, 255, 170)); s.clear_selection()
    g = add(win, "gradient", opacity=0.5)
    w = add(win, "wave", opacity=0.5)
    b = add(win, "breathing", palette=[WHITE], opacity=0.5)
    assert [l.layer_id for l in s.scene.layers] == [g, w, b] and win.driver.running
    run_frames(win, 15)
    assert phase(win, w) > 0 and phase(win, b) > 0 and phase(win, g) >= 0
    colours = shown(win)
    assert colours == win.preview.key_colors(s.display_scene) and len(set(colours.values())) > 8
    assert colours == win.preview.key_colors(s.scene)
    before = dict(colours)
    run_frames(win, 5)
    assert shown(win) != before                                            # it really moves


def test_each_effect_can_be_disabled_and_re_enabled_independently_without_rebuilding(win):
    s = win.session
    g, w = add(win, "gradient", opacity=0.6), add(win, "wave", opacity=0.6)
    run_frames(win, 6)
    both = shown(win)
    configs = {l.layer_id: l for l in s.scene.layers}
    s.set_layer_enabled(w, False)
    only_g = shown(win)
    s.set_layer_enabled(w, True); s.set_layer_enabled(g, False)
    only_w = shown(win)
    assert len({tuple(sorted(x.items())) for x in (both, only_g, only_w)}) == 3
    s.set_layer_enabled(g, True)
    assert {l.layer_id: l for l in s.scene.layers} == configs              # every setting preserved by the toggles
    assert shown(win) == both
    assert phase(win, w) > 0 and phase(win, g) >= 0                        # and nothing restarted


def test_base_colour_changes_keep_effects_configured_and_running(win):
    s = win.session
    w = add(win, "wave", opacity=0.5)
    run_frames(win, 5)
    layers, p = s.scene.layers, phase(win, w)
    s.set_selection(["D"]); s.apply_color(BLUE)
    assert s.scene.layers == layers and phase(win, w) == p and win.driver.running
    s.undo()
    assert s.scene.layers == layers


def test_layer_ordering_changes_the_composite_and_keeps_every_setting(win):
    s = win.session
    a = add(win, "static", config={"color": "#FF0000"}, palette=(), blend_mode="replace")
    b = add(win, "static", config={"color": "#0000FF"}, palette=(), blend_mode="replace")
    assert win.keyboard.displayed_color("A") == BLUE
    s.select_layer(a)
    win.layers.up.click()
    assert [l.layer_id for l in s.scene.layers] == [b, a] and win.keyboard.displayed_color("A") == RED
    win.layers.down.click()
    assert win.keyboard.displayed_color("A") == BLUE
    s.undo()
    assert win.keyboard.displayed_color("A") == RED


def test_add_effect_menu_lists_the_registry_and_adds_layers(win):
    names = [a.text() for a in win.layers.add_menu.actions()]
    assert names == ["Static colour", "Colour gradient", "Gradient wave", "Breathing", "Colour cycle", "Key press flash (simulated)"]
    h = hist(win)
    next(a for a in win.layers.add_menu.actions() if a.text() == "Breathing").trigger()
    assert hist(win) == h + 1 and win.session.scene.layers[-1].effect_type == "breathing" and win.driver.running
    assert win.session.selected_layer == "layer-1" and win.effects.type_combo.currentData() == "breathing"


def test_duplicate_remove_and_the_base_layer_always_stays(win):
    s = win.session
    a = add(win, "wave", speed=2.0)
    win.layers.duplicate.click()
    assert [l.layer_id for l in s.scene.layers] == [a, "layer-2"] and s.scene.get_layer("layer-2").speed == 2.0
    win.layers.remove.click()
    win.layers.list.setCurrentRow(win.layers.list.count() - 1)
    assert s.selected_layer == BASE_LAYER and not win.layers.remove.isEnabled() and not win.layers.duplicate.isEnabled()
    last = win.layers.list.item(win.layers.list.count() - 1)
    assert last.data(Qt.UserRole) == BASE_LAYER and not (last.flags() & Qt.ItemIsUserCheckable)
    s.select_layer(a); win.layers.remove.click()
    assert s.scene.layers == () and win.layers.list.count() == 1           # the base layer is still there


def test_the_effect_panel_is_empty_for_the_base_layer(win):
    add(win, "wave")
    assert win.effects.content.isVisibleTo(win.effects)
    win.session.select_layer(BASE_LAYER)
    assert not win.effects.content.isVisibleTo(win.effects) and win.effects.placeholder.isVisibleTo(win.effects)


# ================================================================== replace + coverage
def test_replace_disables_the_opacity_slider_but_coverage_still_applies(win):
    s = win.session
    s.set_selection(["A"]); s.apply_color((0, 255, 170)); s.clear_selection()
    b = add(win, "breathing", palette=[WHITE], blend_mode="replace")
    lp = win.layers
    assert not lp.opacity.isEnabled() and "Replace ignores opacity" in lp.note.text()
    run_frames(win, 40, 0.05)                                              # 2 s: phase 0.5 = the breathing trough (coverage 0)
    assert phase(win, b) == pytest.approx(0.5)
    assert win.keyboard.displayed_color("A") == (0, 255, 170)              # coverage 0: the base shows through even in Replace
    run_frames(win, 40, 0.05)                                              # 4 s: back at the peak
    assert win.keyboard.displayed_color("A") == WHITE
    s.set_layer_blend_mode(b, "alpha")
    assert lp.opacity.isEnabled()


# ================================================================== generated controls
def test_controls_are_generated_from_the_registry_metadata(win):
    expect = {"static": {"color"}, "gradient": {"angle"}, "wave": {"angle", "wavelength"},
              "breathing": {"min_level", "step_palette"}, "colour_cycle": {"spread", "angle"}}
    for effect_type, keys in expect.items():
        win.session.new_scene()
        add(win, effect_type)
        e = win.effects
        info = win.session.scene.layers[0].info
        assert set(e._controls) == keys == {p.key for p in info.params}, effect_type
        assert e.speed.isVisibleTo(e) is info.uses_speed and e.direction_row.isVisibleTo(e) is info.uses_direction
        assert e.palette.isVisibleTo(e) is info.uses_palette
        assert e.type_combo.currentData() == effect_type and e.name.text() == info.display_name
        for k, c in e._controls.items():
            assert c.kind == next(p.kind for p in info.params if p.key == k)


@pytest.fixture
def custom_win(qapp, tmp_path, monkeypatch):
    """A window for a registry that also knows a made-up 'sparkle' effect with one parameter of EVERY kind, to prove that the controls
    come from metadata alone (the GUI contains no code that knows 'sparkle')."""
    monkeypatch.setattr(LM, "_REGISTRY", dict(LM._REGISTRY))
    info = EffectInfo("sparkle", "Sparkle", "test effect",
                      (ParamSpec("density", "Density", "float", 0.5, 0.0, 1.0, 0.05), ParamSpec("count", "Count", "int", 3, 1, 9, 1),
                       ParamSpec("glow", "Glow", "bool", False), ParamSpec("mode", "Mode", "choice", "soft", choices=("soft", "hard")),
                       ParamSpec("tint", "Tint", "colour", "#FF8800")),
                      uses_palette=True, min_palette=2, uses_speed=True, uses_direction=True, default_palette=(RED, BLUE))

    def prepare(config):
        try:
            return validate_config(info, config)
        except EngineError as e:
            raise ModelError(str(e)) from None
    register_effect_type(EffectTypeSpec("sparkle", prepare, lambda layer: StaticColor((9, 9, 9)), info))
    w = make_window(tmp_path)
    yield w
    w.driver.shutdown()
    w.session._listeners.clear()
    w.close()


def test_a_new_effect_gets_working_controls_of_every_kind_without_any_gui_code(custom_win):
    w = custom_win
    lid = add(w, "sparkle")
    e = w.effects
    assert set(e._controls) == {"density", "count", "glow", "mode", "tint"}
    assert [e._controls[k].kind for k in ("density", "count", "glow", "mode", "tint")] == ["float", "int", "bool", "choice", "colour"]
    assert w.effects.type_combo.findData("sparkle") >= 0 and e.palette.isVisibleTo(e) and e.speed.isVisibleTo(e)
    h = hist(w)
    e._controls["density"].widget.spin.setValue(0.75)
    e._controls["count"].widget.spin.setValue(5)
    e._controls["glow"].widget.click()
    e._controls["mode"].combo.setCurrentIndex(1); e._controls["mode"].combo.activated.emit(1)
    e._controls["tint"].hex.setText("#00ff00"); e._controls["tint"].hex.returnPressed.emit()
    assert w.session.scene.get_layer(lid).config == {"density": 0.75, "count": 5, "glow": True, "mode": "hard", "tint": "#00FF00"}
    assert hist(w) == h + 5                                                  # one undo entry per user edit
    for _ in range(5):
        w.session.undo()
    assert w.session.scene.get_layer(lid).config == LM.effect_info_for("sparkle").defaults()
    assert e._controls["count"].widget.spin.value() == 3 and not e._controls["glow"].widget.isChecked()   # controls follow the scene
    # the palette minimum for this type is 2: it comes from the registry, nothing in the GUI knows it
    e.palette.list.setCurrentRow(0)
    assert e.palette.palette == (RED, BLUE) and not e.palette.remove_btn.isEnabled() and "at least 2" in e.palette.remove_btn.toolTip()


def test_invalid_input_shows_an_error_and_keeps_the_previous_valid_configuration(custom_win):
    w = custom_win
    lid = add(w, "sparkle")
    e = w.effects
    good, h = w.session.scene.get_layer(lid), hist(w)
    c = e._controls["tint"]
    c.hex.setText("#12"); c.hex.returnPressed.emit()                         # not a colour
    assert e.error.text()                                                     # the user is told why
    assert w.session.scene.get_layer(lid) == good and hist(w) == h
    c.hex.setText("#0000ff"); c.hex.returnPressed.emit()
    assert w.session.scene.get_layer(lid).config["tint"] == "#0000FF" and hist(w) == h + 1
    e._preview(speed=-5)                                                      # an invalid drag value
    assert e.error.text() and not w.session.has_preview_edit and w.session.scene.get_layer(lid).speed == 1.0
    assert e.speed.value() == 1.0                                             # the control went back to the valid value
    e._run(lambda: w.session.set_layer_param(lid, "density", 5.0))            # out of range
    assert "density" in e.error.text() and w.session.scene.get_layer(lid).config["density"] == 0.5
    assert e._controls["density"].widget.value() == 0.5


# ================================================================== editing through the panel
def test_changing_the_effect_type_keeps_settings_and_is_one_undo_step(win):
    s = win.session
    a = add(win, "wave", speed=2.0, direction="reverse", blend_mode="screen", opacity=0.7, palette=[RED, GREEN, BLUE])
    s.set_layer_param(a, "angle", 30.0)
    h = hist(win)
    e = win.effects
    e.type_combo.setCurrentIndex(e.type_combo.findData("gradient")); e.type_combo.activated.emit(e.type_combo.currentIndex())
    l = s.scene.get_layer(a)
    assert hist(win) == h + 1 and l.effect_type == "gradient" and l.config == {"angle": 30.0}
    assert (l.speed, l.direction, l.blend_mode, l.opacity, l.palette) == (2.0, "reverse", BlendMode.SCREEN, 0.7, (RED, GREEN, BLUE))
    assert set(e._controls) == {"angle"} and not e.speed.isVisibleTo(e)      # the panel rebuilt itself for the new type
    s.undo()
    assert s.scene.get_layer(a).effect_type == "wave" and set(e._controls) == {"angle", "wavelength"}


def test_direction_enabled_name_and_mask_edits(win):
    s = win.session
    a = add(win, "wave")
    e = win.effects
    h = hist(win)
    e.direction.setCurrentIndex(1); e.direction.activated.emit(1)
    assert s.scene.get_layer(a).direction == "reverse" and hist(win) == h + 1
    e.enabled.click()
    assert not s.scene.get_layer(a).enabled and not win.driver.running
    e.enabled.click()
    assert s.scene.get_layer(a).enabled and win.driver.running
    e.name.setText("Aurora"); e.name.editingFinished.emit()
    assert s.scene.get_layer(a).name == "Aurora" and s.undo_label == "Rename layer"
    e.name.setText("   "); e.name.editingFinished.emit()
    assert e.error.text() and s.scene.get_layer(a).name == "Aurora" and e.name.text() == "Aurora"       # reverted, scene untouched
    assert e.mask_text.text() == "All keys" and not e.mask_set.isEnabled() and not e.mask_clear.isEnabled()
    s.set_selection(["Esc", "Q", "Tab"])
    assert e.mask_set.isEnabled()                                            # a mapped key is selected
    e.mask_set.click()
    assert s.scene.get_layer(a).mask == (0, 30) and e.mask_text.text().startswith("2 keys: Esc, Q")      # Tab has no mapping: skipped
    e.mask_clear.click()
    assert s.scene.get_layer(a).mask is None and e.mask_text.text() == "All keys"
    s.undo()
    assert s.scene.get_layer(a).mask == (0, 30)


def test_masked_effect_only_changes_the_masked_keys(win):
    s = win.session
    s.set_selection(["A", "S"])
    w = s.add_effect_layer("wave", blend_mode="replace")
    s.clear_selection()
    assert s.scene.get_layer(w).mask == (45, 46)
    run_frames(win, 10)
    c = shown(win)
    base = win.preview.key_colors(replace(s.scene, layers=()))
    assert {k for k in c if c[k] != base[k]} <= {"A", "S"} and c["A"] != base["A"]


# ================================================================== palette editor
def palette_of(w, lid="layer-1"):
    return w.session.scene.get_layer(lid).palette


def test_palette_editor_add_edit_set_reorder_remove_preset_each_one_undo_step(win):
    s = win.session
    a = add(win, "wave", palette=[RED, GREEN, BLUE])
    pe = win.effects.palette
    assert pe.palette == (RED, GREEN, BLUE) and pe.list.count() == 3 and pe.bar.palette_colors == (RED, GREEN, BLUE)
    h = hist(win)
    pe.add_btn.click()                                                       # colour dialog -> (10, 20, 30)
    assert palette_of(win) == (RED, GREEN, BLUE, (10, 20, 30)) and hist(win) == h + 1 and pe.list.currentRow() == 3
    pe.hex.setText("#ffffff"); pe.add_hex_btn.click()
    assert palette_of(win)[-1] == WHITE and hist(win) == h + 2
    pe.list.setCurrentRow(0)
    pe.hex.setText("#0a0b0c"); pe.set_btn.click()
    assert palette_of(win)[0] == (10, 11, 12) and hist(win) == h + 3
    pe.list.setCurrentRow(1)
    pe.edit_btn.click()
    assert palette_of(win)[1] == (10, 20, 30)
    win.d.colour = None                                                      # the user cancels the dialog
    pe.edit_btn.click(); pe.add_btn.click()
    assert hist(win) == h + 4 and len(palette_of(win)) == 5
    win.d.colour = (1, 2, 3)
    pe.list.setCurrentRow(4)
    pe.up_btn.click()
    assert palette_of(win)[3] == WHITE and palette_of(win)[4] == (10, 20, 30) and pe.list.currentRow() == 3
    pe.down_btn.click()
    assert palette_of(win)[4] == WHITE
    pe.remove_btn.click()
    assert len(palette_of(win)) == 4 and WHITE not in palette_of(win)
    pe.presets.setCurrentIndex(pe.presets.findData("Fire")); pe.presets.activated.emit(pe.presets.currentIndex())
    assert palette_of(win) == ((255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0)) and pe.presets.currentIndex() == 0
    assert pe.bar.palette_colors == palette_of(win)
    n = hist(win) - h
    for _ in range(n):
        s.undo()
    assert palette_of(win) == (RED, GREEN, BLUE) and pe.palette == (RED, GREEN, BLUE)       # undo restores colours and the editor


def test_palette_editor_respects_the_registry_minimum_and_never_discards_silently(win):
    a = add(win, "wave", palette=[RED, GREEN])
    pe = win.effects.palette
    pe.list.setCurrentRow(0)
    assert pe.remove_btn.isEnabled()
    pe.remove_btn.click()
    assert palette_of(win) == (GREEN,)
    assert not pe.remove_btn.isEnabled() and "at least 1" in pe.remove_btn.toolTip()        # wave needs one colour
    h = hist(win)
    pe._remove()                                                             # even if triggered anyway
    assert "at least 1" in pe.error.text() and palette_of(win) == (GREEN,) and hist(win) == h
    win.session.new_scene()
    c = add(win, "colour_cycle", palette=[RED])
    pe = win.effects.palette
    pe.list.setCurrentRow(0)
    assert pe.remove_btn.isEnabled()                                         # colour cycle may be empty: the rainbow
    pe.remove_btn.click()
    assert palette_of(win) == () and pe.bar.palette_colors == ()


def test_palette_editor_rejects_bad_hex_and_keeps_everything(win):
    add(win, "wave", palette=[RED, GREEN])
    pe = win.effects.palette
    h = hist(win)
    for bad in ("", "red", "#12345", "#GGGGGG", "##FFFFFF"):
        pe.hex.setText(bad); pe.add_hex_btn.click()
        assert pe.error.text() and palette_of(win) == (RED, GREEN) and hist(win) == h
    pe.list.setCurrentRow(0)
    pe.hex.setText("#zzz"); pe.set_btn.click()
    assert pe.error.text() and palette_of(win) == (RED, GREEN)
    pe.hex.setText("#00ff00"); pe.hex.returnPressed.emit()
    assert not pe.error.text() and palette_of(win)[0] == GREEN


def test_palette_editor_hides_when_the_effect_has_no_palette(win):
    add(win, "gradient")
    assert win.effects.palette.isVisibleTo(win.effects)
    win.session.new_scene()
    add(win, "static")
    assert not win.effects.palette.isVisibleTo(win.effects)


def test_palette_changes_do_not_restart_the_animation(win):
    a = add(win, "wave")
    run_frames(win, 10)
    p = phase(win, a)
    win.effects.palette.hex.setText("#112233"); win.effects.palette.add_hex_btn.click()
    win.effects.palette.presets.setCurrentIndex(2); win.effects.palette.presets.activated.emit(2)
    assert phase(win, a) == p and win.driver.running


# ================================================================== slider drag: transient preview, one undo entry
def drag(slider, *positions):
    slider.setSliderDown(True)
    for p in positions:
        slider.setValue(p)


def test_speed_slider_drag_is_a_live_preview_and_one_undo_entry(win):
    s = win.session
    a = add(win, "wave")
    run_frames(win, 10)
    p, h, before = phase(win, a), hist(win), s.scene
    row = win.effects.speed
    refreshes = {"layers": 0, "effects": 0}
    orig_l, orig_e = win.layers.refresh, win.effects.refresh
    win.layers.refresh = lambda: (refreshes.__setitem__("layers", refreshes["layers"] + 1), orig_l())[1]
    win.effects.refresh = lambda: (refreshes.__setitem__("effects", refreshes["effects"] + 1), orig_e())[1]
    drag(row.slider, 20, 40, 60)                                             # speed 1.0 -> 2.0 -> 3.0 while the button is down
    assert s.has_preview_edit and s.display_scene.get_layer(a).speed == pytest.approx(3.0)
    assert s.scene is before and hist(win) == h and not s.can_redo           # nothing committed, no undo entries
    assert phase(win, a) == p                                                # the phase is untouched by the drag
    assert refreshes == {"layers": 0, "effects": 0}                          # and no panel was rebuilt during it
    assert row.spin.value() == pytest.approx(3.0)
    win.driver.step(0.2)
    assert phase(win, a) == pytest.approx(p + 3.0 * 0.2 / 4.0)               # the live preview already runs at the dragged speed
    colours_during = shown(win)
    row.slider.setSliderDown(False)                                          # release
    assert hist(win) == h + 1 and not s.has_preview_edit and s.scene.get_layer(a).speed == pytest.approx(3.0)
    assert s.undo_label == "Change speed" and shown(win) == colours_during
    s.undo()
    assert s.scene.get_layer(a).speed == 1.0 and row.spin.value() == 1.0 and row.slider.value() == 20
    s.redo()
    assert s.scene.get_layer(a).speed == pytest.approx(3.0) and row.spin.value() == pytest.approx(3.0)
    assert phase(win, a) > p                                                 # undo/redo never restarted it
    win.layers.refresh, win.effects.refresh = orig_l, orig_e


def test_opacity_slider_drag_is_one_undo_entry_and_updates_the_preview_continuously(win):
    s = win.session
    s.set_selection(["A"]); s.apply_color(BLUE); s.clear_selection()
    a = add(win, "static", config={"color": "#FF0000"}, palette=())
    h, lp = hist(win), win.layers
    seen = []
    drag(lp.opacity, 100, 75, 50, 25)
    seen.append(win.keyboard.displayed_color("A"))
    assert s.has_preview_edit and hist(win) == h and s.scene.get_layer(a).opacity == 1.0 and lp.opacity_value.text() == "25%"
    assert seen[0] != RED and seen[0] != BLUE                                # a mix of red over blue at 25%
    lp.opacity.setSliderDown(False)
    assert hist(win) == h + 1 and s.scene.get_layer(a).opacity == 0.25 and s.undo_label == "Change opacity"
    s.undo()
    assert s.scene.get_layer(a).opacity == 1.0 and lp.opacity.value() == 100 and win.keyboard.displayed_color("A") == RED
    s.redo()
    assert s.scene.get_layer(a).opacity == 0.25 and lp.opacity.value() == 25


def test_escape_or_cancel_during_a_drag_applies_nothing(win):
    s = win.session
    a = add(win, "wave")
    h, before = hist(win), s.scene
    row = win.effects.speed
    drag(row.slider, 40, 80)
    assert s.has_preview_edit
    assert row.slider.cancel_drag() is True
    assert not s.has_preview_edit and s.scene is before and hist(win) == h and not row.slider.isSliderDown()
    assert row.slider.value() == 20 and row.spin.value() == 1.0 and s.display_scene.get_layer(a).speed == 1.0
    assert row.slider.cancel_drag() is False                                 # nothing to cancel any more
    drag(win.layers.opacity, 10)                                             # same for the layer panel's slider
    assert s.has_preview_edit
    win.layers.opacity.cancel_drag()
    assert not s.has_preview_edit and hist(win) == h and win.layers.opacity.value() == 100 and win.layers.opacity_value.text() == "100%"


def test_releasing_at_the_original_value_makes_no_entry(win):
    s = win.session
    add(win, "wave")
    h = hist(win)
    row = win.effects.speed
    drag(row.slider, 60, 20)                                                 # out and back to speed 1.0
    row.slider.setSliderDown(False)
    assert hist(win) == h and not s.has_preview_edit and s.display_scene is s.scene


def test_a_non_drag_slider_change_commits_immediately(win):
    s = win.session
    a = add(win, "wave")
    h = hist(win)
    win.effects.speed.slider.setValue(40)                                    # keyboard / groove click: not a drag
    assert hist(win) == h + 1 and s.scene.get_layer(a).speed == pytest.approx(2.0) and not s.has_preview_edit
    win.effects.speed.spin.setValue(4.5)                                     # exact entry commits too
    assert hist(win) == h + 2 and s.scene.get_layer(a).speed == 4.5 and win.effects.speed.slider.value() == 90
    win.effects.speed.spin.setValue(60.0)                                    # beyond the soft slider range: typing still works
    assert s.scene.get_layer(a).speed == 60.0 and win.effects.speed.slider.value() == 200


def test_a_parameter_slider_drag_is_one_undo_entry_and_keeps_the_phase(win):
    s = win.session
    a = add(win, "wave")
    run_frames(win, 8)
    p, h = phase(win, a), hist(win)
    ctl = win.effects._controls["wavelength"].widget
    drag(ctl.slider, 20, 40, 60)
    assert s.has_preview_edit and s.display_scene.get_layer(a).config["wavelength"] > 1.0 and s.scene.get_layer(a).config["wavelength"] == 1.0
    assert hist(win) == h and phase(win, a) == p
    colours = shown(win)
    ctl.slider.setSliderDown(False)
    assert hist(win) == h + 1 and shown(win) == colours and phase(win, a) == p
    s.undo()
    assert s.scene.get_layer(a).config["wavelength"] == 1.0 and phase(win, a) == p


def test_the_driver_follows_a_drag_that_changes_whether_animation_is_needed(win):
    a = add(win, "wave")
    assert win.driver.running
    drag(win.effects.speed.slider, 0)                                        # dragging to speed 0 freezes the preview ...
    assert not win.driver.running
    win.effects.speed.slider.cancel_drag()                                   # ... and cancelling brings the animation back
    assert win.driver.running


# ================================================================== phase continuity through the GUI
def test_phase_survives_edits_made_through_the_widgets(win):
    a = add(win, "wave")
    run_frames(win, 12)
    p = phase(win, a)
    e, lp = win.effects, win.layers
    e.speed.spin.setValue(2.5)
    e.direction.setCurrentIndex(1); e.direction.activated.emit(1)
    e.palette.hex.setText("#abcdef"); e.palette.add_hex_btn.click()
    lp.opacity.setValue(40)
    lp.blend.setCurrentIndex(lp.blend.findData("additive")); lp.blend.activated.emit(lp.blend.currentIndex())
    win.session.set_selection(["A", "S"])
    e.mask_set.click()
    e._controls["wavelength"].widget.spin.setValue(3.0)
    e.type_combo.setCurrentIndex(e.type_combo.findData("colour_cycle")); e.type_combo.activated.emit(e.type_combo.currentIndex())
    assert phase(win, a) == p                                                # nothing restarted, nothing jumped
    win.driver.step(0.2)
    assert phase(win, a) == pytest.approx(p - 2.5 * 0.2 / 4.0)               # reversed, at the new speed, from where it was


# ================================================================== efficient repainting
def test_a_frame_repaints_only_the_keys_that_changed(win):
    s = win.session
    s.set_selection(["A", "S"])
    w = s.add_effect_layer("colour_cycle", blend_mode="replace")             # masked to A and S only
    s.clear_selection()
    win.show()
    QApplication.processEvents()
    win.driver.timer.stop()                                                  # frames come ONLY from the manual step() calls below: a live
    #                                                                          30 fps tick inside processEvents() would advance the animation
    #                                                                          on a slow machine and legitimately repaint A and S
    kb = win.keyboard
    painted = []
    orig = kb._paint_key
    kb._paint_key = lambda p, t, k, sel: (painted.append(k.key_id), orig(p, t, k, sel))[1]
    kb.update()
    QApplication.processEvents()
    full = len(painted)
    assert full == len(kb.layout_.keys)                                      # a structural repaint draws everything
    painted.clear()
    win.driver.step(0.25)
    QApplication.processEvents()
    assert 0 < len(painted) <= 6 and {"A", "S"} <= set(painted)              # only A, S (and at most a neighbour or two) were drawn
    assert len(painted) < full / 10
    painted.clear()
    kb.refresh_colors()
    QApplication.processEvents()
    assert painted == []                                                     # unchanged colours: no repaint at all
    kb._paint_key = orig


def test_unchanged_colours_repaint_nothing_however_long_the_event_loop_takes(win):
    """Regression for an intermittent failure of the test above: its timing depended on the live preview timer. Here the wall-clock delay
    that a loaded machine causes is forced on purpose (far longer than the timer interval) while the timer is stopped: no tick may happen
    and nothing may be repainted. With the timer left running the same delay produces exactly one real tick and an A/S repaint."""
    import time
    s = win.session
    s.set_selection(["A", "S"])
    s.add_effect_layer("colour_cycle", blend_mode="replace")
    s.clear_selection()
    win.show()
    QApplication.processEvents()
    assert win.driver.running                                                # the premise: the timer really is live in this window
    win.driver.timer.stop()
    kb = win.keyboard
    painted = []
    orig = kb._paint_key
    kb._paint_key = lambda p, t, k, sel: (painted.append(k.key_id), orig(p, t, k, sel))[1]
    win.driver.step(0.25)
    QApplication.processEvents()
    assert {"A", "S"} <= set(painted)
    painted.clear()
    ticks = win.driver.ticks
    time.sleep(3 * win.driver.timer.interval() / 1000)                       # deliberately longer than one timer interval
    kb.refresh_colors()
    QApplication.processEvents()
    assert win.driver.ticks == ticks and painted == []
    kb._paint_key = orig


def test_animation_ticks_rebuild_no_panels_and_create_no_widgets(win):
    for t in ("gradient", "wave", "breathing"):
        add(win, t, opacity=0.5)
    counts = {"refresh": 0}
    for name in ("layers", "effects", "scenes", "picker", "toolbar"):
        panel = getattr(win, name)
        orig = panel.refresh
        panel.refresh = (lambda o=orig: (counts.__setitem__("refresh", counts["refresh"] + 1), o())[1])
    widgets_before = len(win.findChildren(QWidget))
    objects_before = len(win.findChildren(QObject))
    full_refresh = []
    win.session.subscribe(lambda: full_refresh.append(1))
    run_frames(win, 60)
    assert counts["refresh"] == 0 and full_refresh == []
    assert len(win.findChildren(QWidget)) == widgets_before and len(win.findChildren(QObject)) == objects_before


def test_a_static_scene_ticks_nothing_and_repaints_nothing(win):
    add(win, "static")
    calls = []
    win.driver.on_frame = lambda: calls.append(1)
    assert win.driver.step(0.1) is False and calls == []


# ================================================================== unmapped keys
def test_only_mapped_keys_get_effect_colours_unmapped_keys_stay_dim(win):
    add(win, "wave", blend_mode="replace", opacity=1.0)
    add(win, "gradient", blend_mode="replace")
    run_frames(win, 10)
    kb, mapped = win.keyboard, {m.key_id for m in win.session.profile.mappings}
    assert set(kb._colors) == mapped and len(mapped) == 16
    for k in kb.layout_.keys:
        if k.key_id not in mapped:
            assert kb.displayed_color(k.key_id) is None                       # drawn dim and dashed, no generated colour
    assert all(kb.displayed_color(k) is not None for k in mapped)
    assert "No RGB mapping" in kb.tooltip_for("Tab")
    img = kb.grab().toImage()
    assert img.width() > 0                                                    # painting during animation works


# ================================================================== performance (the complete preview, not only the compositor)
def test_complete_preview_frame_cost_stays_well_inside_the_30_fps_budget(win):
    for t in ("gradient", "wave", "breathing", "colour_cycle"):
        add(win, t, opacity=0.6)
    win.show()
    QApplication.processEvents()
    win.driver.timer.stop()                                                   # frames are stepped by hand: the real timer would add unmeasured extra ticks
    run_frames(win, 10, 1 / 30)                                               # warm up
    best = float("inf")
    for _ in range(3):                                                        # best of three batches: a busy machine must not fail a code test
        n, t0 = 60, time.perf_counter()
        for _ in range(n):
            win.driver.step(1 / 30)                                           # tick + compose + colour update + repaint scheduling
            QApplication.processEvents()                                      # the actual painting
        best = min(best, (time.perf_counter() - t0) / n * 1000)
    assert best < 25, best                                                    # budget at 30 fps is 33 ms; typical result is far lower


# ================================================================== hardware independence
def test_animated_gui_session_touches_no_hardware_in_a_clean_process(tmp_path):
    code = f"""
import os, sys
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, r'{ROOT}')
sys.modules['hid'] = None
sys.modules['usb'] = None
from PySide6.QtWidgets import QApplication
app = QApplication([])
from gui.app import build_session
from gui.main_window import MainWindow
class D:
    def ask_unsaved(self, t): return 'discard'
    def error(self, t): pass
    def pick_color(self, c): return (1, 2, 3)
w = MainWindow(build_session(r'{tmp_path}'), dialogs=D())
w.show()
for t in ('gradient', 'wave', 'breathing', 'colour_cycle'):
    w.session.add_effect_layer(t, use_selection=False)
for _ in range(20):
    w.driver.step(0.05); app.processEvents()
w.effects.speed.slider.setSliderDown(True); w.effects.speed.slider.setValue(50); w.effects.speed.slider.setSliderDown(False)
w.close()
bad = [m for m in sys.modules if m.startswith(('src.hid_device', 'src.recovery', 'src.controller', 'src.rgb_buffer', 'src.live_stage',
                                               'src.hid_enumerate', 'src.dry_run'))]
print('BAD', bad, 'timer', w.driver.running)
"""
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    assert "BAD [] timer False" in r.stdout, r.stdout


def test_animating_and_editing_write_no_files_outside_the_scene_folder(win, tmp_path):
    before = sorted(p.name for p in tmp_path.iterdir())
    add(win, "wave")
    run_frames(win, 20)
    drag(win.effects.speed.slider, 30, 50)
    win.effects.speed.slider.setSliderDown(False)
    win.keyboard.grab()
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_new_gui_modules_import_no_hardware_code_and_the_engine_never_imports_the_gui():
    import ast
    forbidden = ("hid", "usb", "src.hid_device", "src.protocol", "src.recovery", "src.controller", "src.rgb_buffer", "src.live_stage")
    for name in ("widgets", "palette_editor", "effect_panel", "preview_driver", "transport_bar"):
        tree = ast.parse((ROOT / "gui" / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
            for m in mods:
                assert not any(m == f or m.startswith(f + ".") for f in forbidden), (name, m)
    for d in ("engine", "models", "storage", "devices", "app"):
        for f in (ROOT / "src" / d).glob("*.py"):
            text = f.read_text(encoding="utf-8")
            assert "PySide6" not in text and "from gui" not in text and "import gui" not in text, f.name
