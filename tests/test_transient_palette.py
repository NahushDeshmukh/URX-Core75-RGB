"""Step 2c, Qt-free part: transient (drag) edits in the editor session and the palette editing rules. Offline: no HID, no packets."""
from __future__ import annotations

from dataclasses import replace

import pytest

from src.app import (EditorError, EditorSession, PRESETS, PaletteError, add_color, can_add, can_remove, default_scene_storage, move_color,
                     preset, remove_color, sample_strip, set_color)
from src.devices import URX_CORE75_SE_ID, get_profile
from src.models import effect_info_for
from src.models.layer_models import MAX_PALETTE

P = get_profile(URX_CORE75_SE_ID)
RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)


def session(tmp_path):
    s = EditorSession(P, default_scene_storage(tmp_path))
    s.events = {"full": 0, "transient": 0}
    s.subscribe(lambda: s.events.__setitem__("full", s.events["full"] + 1))
    s.subscribe_transient(lambda: s.events.__setitem__("transient", s.events["transient"] + 1))
    return s


def content(s):
    return replace(s.scene, created=None, modified=None)


def with_wave(tmp_path):
    s = session(tmp_path)
    return s, s.add_effect_layer("wave", use_selection=False)


# ================================================================== transient edits
def test_a_drag_changes_only_what_is_displayed_never_the_committed_scene_or_history(tmp_path):
    s, a = with_wave(tmp_path)
    committed, h = content(s), len(s._undo)
    for v in (1.5, 2.0, 2.5, 3.0):
        s.preview_layer_change(a, speed=v)
        assert s.display_scene.get_layer(a).speed == v
        assert content(s) == committed and s.scene.get_layer(a).speed == 1.0                # the committed scene is untouched
        assert len(s._undo) == h and not s.can_redo
    assert s.has_preview_edit and s.events["transient"] == 4


def test_a_drag_ends_as_exactly_one_undo_entry_and_undo_redo_restore_the_right_scenes(tmp_path):
    s, a = with_wave(tmp_path)
    before, h = content(s), len(s._undo)
    for v in (1.5, 2.0, 2.5, 3.0):
        s.preview_layer_change(a, speed=v)
    assert s.commit_preview("Change speed") is True
    assert len(s._undo) == h + 1 and not s.has_preview_edit and s.scene.get_layer(a).speed == 3.0 and s.display_scene is s.scene
    after = content(s)
    assert s.undo() and content(s) == before and s.scene.get_layer(a).speed == 1.0
    assert s.redo() and content(s) == after and s.scene.get_layer(a).speed == 3.0


def test_a_normal_edit_at_the_end_of_a_drag_is_one_entry_too(tmp_path):
    """The GUI commits the final slider value through the ordinary setter: same single entry, and the candidate is dropped."""
    s, a = with_wave(tmp_path)
    h = len(s._undo)
    for v in (1.5, 2.0, 2.5):
        s.preview_layer_change(a, speed=v)
    s.set_layer_speed(a, 2.5)
    assert len(s._undo) == h + 1 and not s.has_preview_edit and s.display_scene is s.scene and s.undo_label == "Change speed"


def test_cancel_leaves_nothing_applied(tmp_path):
    s, a = with_wave(tmp_path)
    before, h = content(s), len(s._undo)
    s.preview_layer_change(a, speed=4.0)
    s.cancel_preview()
    assert not s.has_preview_edit and s.display_scene is s.scene and content(s) == before and len(s._undo) == h
    s.cancel_preview()                                                                     # cancelling again is harmless
    assert s.commit_preview("x") is False and len(s._undo) == h


def test_dragging_back_to_the_start_value_makes_no_entry_and_clears_the_candidate(tmp_path):
    s, a = with_wave(tmp_path)
    h = len(s._undo)
    s.preview_layer_change(a, speed=3.0)
    assert s.has_preview_edit
    s.preview_layer_change(a, speed=1.0)                                                   # identical to the committed scene
    assert not s.has_preview_edit and s.display_scene is s.scene
    s.preview_layer_change(a, speed=3.0)
    s.set_layer_speed(a, 1.0)                                                              # released at the original value
    assert len(s._undo) == h and not s.has_preview_edit and s.scene.get_layer(a).speed == 1.0
    s.preview_layer_change(a, speed=3.0)
    assert s.commit_preview("x") is True
    s.preview_layer_change(a, speed=1.0)
    s.preview_layer_change(a, speed=3.0)                                                   # equal to the committed 3.0 again
    assert s.commit_preview("x") is False and len(s._undo) == h + 1


def test_invalid_input_changes_nothing_and_keeps_the_last_valid_candidate(tmp_path):
    s, a = with_wave(tmp_path)
    committed = content(s)
    s.preview_layer_change(a, speed=2.0)
    shown = s.display_scene
    for bad in ({"speed": -1}, {"speed": "fast"}, {"direction": "up"}, {"opacity": 3}, {"palette": ()}, {"mask": (-1,)}):
        with pytest.raises(EditorError):
            s.preview_layer_change(a, **bad)
        assert s.display_scene is shown and content(s) == committed                       # no partially applied scene
    with pytest.raises(EditorError):
        s.preview_layer_param(a, "wavelength", 99)
    with pytest.raises(EditorError):
        s.preview_layer_param(a, "nonsense", 1)
    with pytest.raises(EditorError):
        s.preview_layer_change("ghost", speed=2.0)
    assert s.display_scene is shown
    s.cancel_preview()
    assert s.display_scene is s.scene and content(s) == committed


def test_preview_layer_param_shows_the_change_and_commit_stores_it_as_config(tmp_path):
    s, a = with_wave(tmp_path)
    s.preview_layer_param(a, "wavelength", 3.0)
    assert s.display_scene.get_layer(a).config["wavelength"] == 3.0 and s.scene.get_layer(a).config["wavelength"] == 1.0
    assert s.commit_preview("Change wavelength") and s.scene.get_layer(a).config["wavelength"] == 3.0


def test_any_real_edit_undo_redo_or_scene_replacement_drops_the_candidate(tmp_path):
    for action in (lambda s, a: s.set_layer_opacity(a, 0.5), lambda s, a: s.undo(), lambda s, a: s.new_scene(),
                   lambda s, a: s.set_selection(["A"]) or s.apply_color(RED)):
        s, a = with_wave(tmp_path)
        s.set_layer_speed(a, 2.0)
        s.preview_layer_change(a, speed=5.0)
        action(s, a)
        assert not s.has_preview_edit and s.display_scene is s.scene
    s, a = with_wave(tmp_path)
    s.set_layer_speed(a, 2.0)
    s.undo()
    s.preview_layer_change(a, speed=5.0)
    s.redo()
    assert not s.has_preview_edit and s.scene.get_layer(a).speed == 2.0


def test_the_transient_notification_is_light_and_a_commit_sends_the_full_one(tmp_path):
    s, a = with_wave(tmp_path)
    full0 = s.events["full"]
    for v in (1.5, 2.0, 2.5):
        s.preview_layer_change(a, speed=v)
    assert s.events["full"] == full0 and s.events["transient"] == 3                       # no full refresh while dragging
    s.set_layer_speed(a, 2.5)
    assert s.events["full"] == full0 + 1


def test_saving_during_a_drag_saves_the_committed_scene_not_the_candidate(tmp_path):
    s, a = with_wave(tmp_path)
    s.preview_layer_change(a, speed=7.0)
    saved = s.save()
    assert saved.get_layer(a).speed == 1.0 and s.has_preview_edit


def test_transient_edits_do_not_touch_runtime_phase_state_or_the_scene_json(tmp_path):
    from src.app import PreviewController
    s, a = with_wave(tmp_path)
    pv = PreviewController(P)
    pv.tick(s.display_scene, 1.0)
    p = pv.phase_clock.phases[a]
    s.preview_layer_change(a, speed=3.0)
    assert pv.phase_clock.phases[a] == p                                                   # a drag cannot restart the animation
    pv.tick(s.display_scene, 0.2)
    assert pv.phase_clock.phases[a] == pytest.approx(p + 3.0 * 0.2 / 4.0)                  # the new speed applies from the next tick


# ================================================================== palette rules
PAL = (RED, GREEN, BLUE)


def test_add_remove_set_move_return_new_palettes_and_never_mutate():
    assert add_color(PAL, WHITE) == (RED, GREEN, BLUE, WHITE) and add_color(PAL, WHITE, 0) == (WHITE, RED, GREEN, BLUE)
    assert remove_color(PAL, 1) == (RED, BLUE) and set_color(PAL, 2, WHITE) == (RED, GREEN, WHITE)
    assert move_color(PAL, 0, +1) == (GREEN, RED, BLUE) and move_color(PAL, 2, -1) == (RED, BLUE, GREEN)
    assert move_color(PAL, 0, -1) == PAL and move_color(PAL, 2, +1) == PAL                  # at the end: unchanged, not an error
    assert PAL == (RED, GREEN, BLUE)


def test_minimum_size_from_the_registry_is_enforced_and_nothing_is_dropped_silently():
    for name, minimum in (("wave", 1), ("gradient", 1), ("breathing", 1), ("colour_cycle", 0)):
        assert effect_info_for(name).min_palette == minimum
    assert remove_color((RED, GREEN), 0, minimum=1) == (GREEN,)
    with pytest.raises(PaletteError, match="at least 1 palette colour"):
        remove_color((RED,), 0, minimum=1)
    with pytest.raises(PaletteError, match="at least 2 palette colours"):
        remove_color((RED, GREEN), 0, minimum=2)
    assert remove_color((RED,), 0, minimum=0) == ()                                         # an effect that allows it (rainbow)
    assert can_remove((RED, GREEN), 1) and not can_remove((RED,), 1) and can_remove((RED,), 0)


def test_invalid_colours_indices_and_the_maximum_are_refused():
    for bad in ((256, 0, 0), (1, 2), "red", None, (1.5, 0, 0), (True, 0, 0)):
        with pytest.raises(PaletteError):
            add_color(PAL, bad)
        with pytest.raises(PaletteError):
            set_color(PAL, 0, bad)
    for i in (-1, 3, 1.0, None):
        for fn in (lambda: remove_color(PAL, i), lambda: set_color(PAL, i, RED), lambda: move_color(PAL, i, 1)):
            with pytest.raises(PaletteError):
                fn()
    full = tuple((i, 0, 0) for i in range(MAX_PALETTE))
    assert not can_add(full) and can_add(full[:-1])
    with pytest.raises(PaletteError, match="at most"):
        add_color(full, RED)


def test_presets_are_valid_for_every_effect_that_uses_a_palette():
    assert "Rainbow" in PRESETS and "White" in PRESETS
    for name in PRESETS:
        pal = preset(name)
        assert pal and all(len(c) == 3 and all(type(v) is int and 0 <= v <= 255 for v in c) for c in pal) and len(pal) <= MAX_PALETTE
    with pytest.raises(PaletteError):
        preset("Neon")


def test_a_preset_can_be_applied_to_a_layer_through_the_session_as_one_undo_step(tmp_path):
    s, a = with_wave(tmp_path)
    h = len(s._undo)
    s.set_layer_palette(a, preset("Fire"))
    assert s.scene.get_layer(a).palette == preset("Fire") and len(s._undo) == h + 1


def test_sample_strip_spans_the_palette_first_to_last():
    strip = sample_strip((RED, BLUE), 5)
    assert strip[0] == RED and strip[-1] == BLUE and len(strip) == 5 and len(set(strip)) == 5
    assert sample_strip((RED,), 3) == [RED] * 3 and sample_strip((), 4) == [] and sample_strip(PAL, 0) == []
    assert sample_strip(PAL, 1) == [RED]
