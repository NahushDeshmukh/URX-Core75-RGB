"""GUI Step 1, Qt-free part: colour input, multi-key scene edits, the editor session (selection, undo/redo, save/load), preview and
view geometry. Runs under any Python (no PySide6 needed). Offline only: no HID, no packets."""
import pytest

from gui.geometry import KEY_INSET, fit_transform, hit_test, padded, rect_px
from src.app import (BASE_LAYER, ColorInputError, EditorError, EditorSession, PreviewController, SceneOpError, clear_key_colors,
                     default_scene_storage, format_hex, parse_color_text, parse_hex, parse_rgb, set_key_colors, split_mapped)
from src.devices import URX_CORE75_SE_ID, get_profile
from src.models import LayerModel, new_scene

P = get_profile(URX_CORE75_SE_ID)
MAPPED = {m.key_id for m in P.mappings}


def session(tmp_path):
    return EditorSession(P, default_scene_storage(tmp_path))


# ------------------------------------------------------------------ colour input
@pytest.mark.parametrize("text,rgb", [("#00FFAA", (0, 255, 170)), ("00ffaa", (0, 255, 170)), ("  #FF0000 ", (255, 0, 0)),
                                      ("#000000", (0, 0, 0)), ("AbCdEf", (171, 205, 239))])
def test_parse_hex_valid(text, rgb):
    assert parse_hex(text) == rgb == parse_color_text(text)


@pytest.mark.parametrize("text", ["", " ", "#FFF", "FFF", "#GGGGGG", "#12345", "#1234567", "##FFFFFF", "red", "0x00FFAA", None, 123, "#FF FF FF"])
def test_parse_hex_and_text_reject_invalid(text):
    with pytest.raises(ColorInputError):
        parse_color_text(text)


def test_parse_rgb_valid_and_text_forms():
    assert parse_rgb(0, 128, 255) == (0, 128, 255) and parse_rgb("1", " 2 ", "3") == (1, 2, 3)
    assert parse_color_text("255, 0, 128") == (255, 0, 128) and parse_color_text("1 2 3") == (1, 2, 3)
    assert parse_color_text("123456") == (0x12, 0x34, 0x56)             # six digits are HEX, not three channels


@pytest.mark.parametrize("vals", [(256, 0, 0), (-1, 0, 0), (0, 0, 300), (1.5, 0, 0), (True, 0, 0), ("a", 0, 0), ("", 0, 0), (None, 0, 0), ("-1", 0, 0)])
def test_parse_rgb_rejects_invalid(vals):
    with pytest.raises(ColorInputError):
        parse_rgb(*vals)


def test_parse_color_text_rejects_bad_rgb_triples():
    for t in ("256, 0, 0", "1, 2", "1, 2, 3, 4", "1.5, 0, 0", "-1, 0, 0"):
        with pytest.raises(ColorInputError):
            parse_color_text(t)
    assert format_hex((0, 255, 170)) == "#00FFAA"


# ------------------------------------------------------------------ multi-key scene edit
def scene128(**kw):
    return new_scene("S", 128, scene_id="s1", device_layout=URX_CORE75_SE_ID, **kw)


def test_set_key_colors_is_one_new_scene_and_leaves_input_untouched():
    s = scene128()
    out = set_key_colors(s, P, ["Esc", "a", "S"], (1, 2, 3))
    assert out is not s and s.base.colors == ()
    assert [out.base.color(i) for i in (0, 45, 46)] == [(1, 2, 3)] * 3 and out.base.color(47) == (0, 0, 0)


def test_set_key_colors_carries_effect_layers_unchanged():
    layer = LayerModel("l1", "L", "static", blend_mode="additive", opacity=0.4, config={"color": "#102030"}, mask=(0, 45))
    s = scene128().add_layer(layer)
    out = set_key_colors(s, P, ["A"], (9, 9, 9))
    assert out.layers == s.layers and out.layers[0] is s.layers[0]


def test_set_key_colors_refuses_unmapped_and_changes_nothing():
    s = scene128()
    for keys in (["A", "Z"], ["Tab"], ["knob"], ["Nope"]):
        with pytest.raises(SceneOpError, match="no RGB mapping"):
            set_key_colors(s, P, keys, (1, 1, 1))
    with pytest.raises(SceneOpError, match="no keys"):
        set_key_colors(s, P, [], (1, 1, 1))
    for bad in ((256, 0, 0), (1, 2), "#FFFFFF", None):
        with pytest.raises(SceneOpError):
            set_key_colors(s, P, ["A"], bad)
    assert s.base.colors == ()


def test_set_key_colors_requires_a_compatible_scene():
    from src.devices import DeviceProfileError
    with pytest.raises(DeviceProfileError):
        set_key_colors(new_scene("x", 8, scene_id="x1"), P, ["A"], (1, 1, 1))


def test_split_mapped_and_clear_key_colors():
    assert split_mapped(P, ["a", "Z", "A", "esc"]) == (["A", "Esc"], ["Z"])
    s = set_key_colors(scene128(), P, ["A", "S"], (5, 5, 5))
    c = clear_key_colors(s, P, ["A"])
    assert not c.base.is_assigned(45) and c.base.is_assigned(46)
    with pytest.raises(SceneOpError):
        clear_key_colors(s, P, ["Z"])


# ------------------------------------------------------------------ selection
def test_single_click_selects_one_key_and_replaces_selection(tmp_path):
    s = session(tmp_path)
    s.select_key("a")
    assert s.selection == ("A",)
    s.select_key("S")
    assert s.selection == ("S",)


def test_additive_selection_toggles_and_keeps_layout_order(tmp_path):
    s = session(tmp_path)
    for k in ("S", "Esc", "A"):
        s.select_key(k, additive=True)
    assert s.selection == ("Esc", "A", "S")                        # layout order, not click order
    s.select_key("A", additive=True)
    assert s.selection == ("Esc", "S")
    s.select_key("S", additive=True)
    s.select_key("Esc", additive=True)
    assert s.selection == ()


def test_select_all_mapped_clear_and_unknown_key(tmp_path):
    s = session(tmp_path)
    s.select_all_mapped()
    assert set(s.selection) == MAPPED and len(s.selection) == 16 and s.selected_unmapped == ()
    s.clear_selection()
    assert s.selection == ()
    with pytest.raises(EditorError):
        s.select_key("NoSuchKey")
    with pytest.raises(EditorError):
        s.select_key("knob")                                        # the knob is not a key
    with pytest.raises(EditorError):
        s.set_selection(["A", "Nope"])
    assert s.selection == ()


def test_unmapped_keys_are_selectable_but_not_editable(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A", "Z", "Tab"])
    assert s.selected_mapped == ("A",) and s.selected_unmapped == ("Tab", "Z")
    s.set_selection(["Z", "Tab"])
    with pytest.raises(EditorError, match="no editable key"):
        s.apply_color((1, 2, 3))
    assert not s.can_undo and s.scene.base.colors == ()


def test_selection_is_not_part_of_undo_history(tmp_path):
    s = session(tmp_path)
    s.select_key("A")
    s.select_all_mapped()
    assert not s.can_undo and s.undo_label is None                  # selection never creates an undo entry


# ------------------------------------------------------------------ colour apply, undo, redo
def test_multi_key_colour_change_is_exactly_one_undo_step(tmp_path):
    s = session(tmp_path)
    s.set_selection(["Esc", "Q", "A", "S", "Enter"])
    res = s.apply_color((0, 255, 170))
    assert res.applied == ("Esc", "Q", "A", "S", "Enter") and res.skipped_unmapped == ()
    assert len(s._undo) == 1 and s.undo_label == "Colour #00FFAA on 5 keys"
    assert all(s.scene.base.color(P.led_for_key(k)) == (0, 255, 170) for k in res.applied)
    assert s.undo() and s.scene.base.colors == () and not s.can_undo and s.can_redo
    assert s.redo() and s.scene.base.color(0) == (0, 255, 170) and len(s.scene.base.colors) == 5


def test_apply_color_skips_unmapped_selected_keys_and_reports_them(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A", "Z", "Space"])
    res = s.apply_color((1, 2, 3))
    assert res.applied == ("A",) and res.skipped_unmapped == ("Z", "Space")      # layout order
    assert dict(s.scene.base.colors) == {45: (1, 2, 3)}


def test_applying_the_same_colour_again_records_nothing(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A"])
    s.apply_color((1, 2, 3))
    s.apply_color((1, 2, 3))
    assert len(s._undo) == 1


def test_invalid_colour_is_rejected_and_nothing_changes(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A"])
    for bad in ((256, 0, 0), (1, 2), "#FFFFFF", None, (1.5, 0, 0)):
        with pytest.raises(EditorError):
            s.apply_color(bad)
    assert not s.can_undo and s.scene.base.colors == ()


def test_new_edit_clears_redo_and_undo_redo_walk_the_history(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A"])
    for c in ((1, 0, 0), (2, 0, 0), (3, 0, 0)):
        s.apply_color(c)
    s.undo()
    s.undo()
    assert s.scene.base.color(45) == (1, 0, 0) and s.can_redo
    s.apply_color((9, 9, 9))
    assert not s.can_redo and s.scene.base.color(45) == (9, 9, 9)
    s.undo()
    assert s.scene.base.color(45) == (1, 0, 0)
    assert not session(tmp_path).undo() and not session(tmp_path).redo()


def test_undo_restores_scene_without_losing_effect_layer_configuration(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A", "S"])
    s.apply_color((0, 255, 170))
    lid = s.add_static_layer((0, 0, 255))
    s.set_layer_blend_mode(lid, "additive")
    s.set_layer_opacity(lid, 0.35)
    layer_before = s.scene.get_layer(lid)
    assert (layer_before.blend_mode.value, layer_before.opacity, layer_before.mask) == ("additive", 0.35, (45, 46))
    s.set_selection(["Esc"])
    s.apply_color((255, 0, 0))                                      # an edit AFTER the layer exists
    assert s.undo()
    assert s.scene.get_layer(lid) == layer_before                   # layer config intact after undo
    assert s.scene.base.color(0) == (0, 0, 0) and s.scene.base.color(45) == (0, 255, 170)
    assert s.redo() and s.scene.get_layer(lid) == layer_before and s.scene.base.color(0) == (255, 0, 0)
    for _ in range(4):
        s.undo()                                                    # undo the Esc colour, opacity, blend mode, add layer
    assert s.scene.layers == () and s.selected_layer == BASE_LAYER
    for _ in range(4):
        s.redo()
    assert s.scene.get_layer(lid) == layer_before


def test_layer_edits_are_one_undo_step_each(tmp_path):
    s = session(tmp_path)
    a = s.add_static_layer((1, 1, 1), use_selection=False)
    b = s.add_static_layer((2, 2, 2), use_selection=False)
    assert (a, b) == ("layer-1", "layer-2") and s.scene.get_layer(a).mask is None
    n = len(s._undo)
    s.set_layer_enabled(a, False)
    s.move_layer(a, +1)
    assert [l.layer_id for l in s.scene.layers] == [b, a] and not s.scene.get_layer(a).enabled and len(s._undo) == n + 2
    s.move_layer(a, +1)                                             # already on top: no-op, no history entry
    assert len(s._undo) == n + 2
    s.remove_layer(b)
    assert [l.layer_id for l in s.scene.layers] == [a]
    s.undo()
    assert [l.layer_id for l in s.scene.layers] == [b, a]
    with pytest.raises(EditorError):
        s.move_layer("nope", 1)
    with pytest.raises(EditorError):
        s.set_layer_opacity(a, 1.5)
    with pytest.raises(EditorError):
        s.select_layer("nope")


def test_selected_layer_falls_back_to_base_when_removed(tmp_path):
    s = session(tmp_path)
    lid = s.add_static_layer((1, 1, 1), use_selection=False)
    assert s.selected_layer == lid
    s.remove_layer(lid)
    assert s.selected_layer == BASE_LAYER


# ------------------------------------------------------------------ scene management from the session (the GUI workflow)
def test_new_scene_is_device_bound_and_clean_history(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A"])
    s.apply_color((1, 2, 3))
    s.new_scene("Fresh")
    assert s.scene.name == "Fresh" and s.scene.device_layout == URX_CORE75_SE_ID and s.scene.led_count == 128
    assert not s.can_undo and s.scene.base.colors == () and s.is_dirty and not s.is_persisted


def test_save_load_round_trip_through_the_session(tmp_path):
    s = session(tmp_path)
    s.set_selection(["Esc", "A", "S"])
    s.apply_color((0, 255, 170))
    lid = s.add_static_layer((0, 0, 255))
    s.set_layer_blend_mode(lid, "screen")
    s.rename("My scene")
    assert s.is_dirty
    saved = s.save()
    assert not s.is_dirty and s.is_persisted and saved.created and saved.modified and s.can_undo       # history survives a save
    sid = s.scene.scene_id
    t = session(tmp_path)
    assert [x.scene_id for x in t.list_saved()] == [sid]
    t.load_scene(sid)
    assert t.scene == s.scene and not t.is_dirty and not t.can_undo
    assert t.scene.get_layer(lid).blend_mode.value == "screen"


def test_dirty_tracking_ignores_storage_timestamps_and_follows_undo(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A"])
    s.apply_color((1, 2, 3))
    s.save()
    assert not s.is_dirty
    s.apply_color((4, 5, 6))
    assert s.is_dirty
    s.undo()
    assert not s.is_dirty                                           # back to the saved content
    s.redo()
    assert s.is_dirty


def test_save_twice_overwrites_own_scene_and_never_another(tmp_path):
    s = session(tmp_path)
    s.save()
    s.set_selection(["A"])
    s.apply_color((1, 2, 3))
    s.save()
    assert len(s.list_saved()) == 1
    other = session(tmp_path)                                       # a different new scene id: a separate file
    other.save()
    assert len(other.list_saved()) == 2


def test_delete_scene_removes_file_and_keeps_open_scene_as_unsaved(tmp_path):
    s = session(tmp_path)
    s.save()
    sid = s.scene.scene_id
    s.delete_scene(sid)
    assert s.list_saved() == [] and s.is_dirty and not s.is_persisted and s.scene.scene_id == sid
    s.save()                                                        # can be saved again
    assert len(s.list_saved()) == 1
    with pytest.raises(EditorError):
        s.delete_scene("does-not-exist")


def test_load_errors_become_editor_errors(tmp_path):
    s = session(tmp_path)
    with pytest.raises(EditorError, match="cannot open"):
        s.load_scene("missing")
    (tmp_path / "bad.scene.json").write_text("{", encoding="utf-8")
    with pytest.raises(EditorError):
        s.load_scene("bad")
    from src.storage import SceneStorage
    SceneStorage(tmp_path).save(new_scene("Neutral 8", 8, scene_id="n8"))        # device-neutral but wrong size for this keyboard
    with pytest.raises(EditorError, match="has 8 LEDs"):
        s.load_scene("n8")
    SceneStorage(tmp_path).save(new_scene("Neutral 128", 128, scene_id="n128"))   # device-neutral and right size: fine
    s.load_scene("n128")
    assert s.scene.device_layout is None


def test_session_uses_default_check_storage_and_refuses_unknown_device_layout(tmp_path):
    s = session(tmp_path)
    s.scene = new_scene("x", 128, scene_id="x1", device_layout="no_such_kb")
    with pytest.raises(EditorError, match="unknown device profile"):
        s.save()


def test_rename_is_one_undo_step_and_validated(tmp_path):
    s = session(tmp_path)
    s.rename("Renamed")
    assert s.scene.name == "Renamed" and s.undo_label == "Rename scene"
    s.undo()
    assert s.scene.name == "Untitled scene"
    with pytest.raises(EditorError):
        s.rename("   ")


def test_listeners_are_notified_on_every_state_change(tmp_path):
    s = session(tmp_path)
    calls = []
    s.subscribe(lambda: calls.append(1))
    s.select_key("A")
    s.apply_color((1, 2, 3))
    s.undo()
    s.redo()
    s.clear_selection()
    assert len(calls) >= 5


def test_history_is_bounded(tmp_path):
    from src.app.editor import MAX_HISTORY
    s = session(tmp_path)
    s.set_selection(["A"])
    for i in range(MAX_HISTORY + 20):
        s.apply_color((i % 256, i // 256, 7))
    assert len(s._undo) == MAX_HISTORY


# ------------------------------------------------------------------ preview
def test_preview_composite_versus_base_only(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A", "S"])
    s.apply_color((0, 0, 100))
    s.add_static_layer((100, 0, 0))                                   # masked to A and S, alpha, opacity 1.0 -> covers the base
    pv = PreviewController(P)
    assert pv.key_colors(s.scene)["A"] == (100, 0, 0)
    pv.mode = "base"
    assert pv.key_colors(s.scene)["A"] == (0, 0, 100)
    s.set_layer_enabled("layer-1", False)
    pv.mode = "composite"
    assert pv.key_colors(s.scene)["A"] == (0, 0, 100)
    with pytest.raises(ValueError):
        pv.mode = "wireframe"
    assert set(pv.key_colors(s.scene)) == MAPPED                       # only mapped keys have a colour


def test_preview_replace_ignores_opacity(tmp_path):
    s = session(tmp_path)
    lid = s.add_static_layer((10, 20, 30), use_selection=False)
    s.set_layer_blend_mode(lid, "replace")
    s.set_layer_opacity(lid, 0.1)
    assert PreviewController(P).key_colors(s.scene)["A"] == (10, 20, 30)


# ------------------------------------------------------------------ view geometry (no Qt)
LAYOUT = P.layout


@pytest.mark.parametrize("w,h", [(560, 250), (800, 700), (1000, 430), (1600, 500), (1200, 1200), (3000, 1000)])
def test_fit_transform_keeps_the_whole_case_inside_and_centred(w, h):
    t = fit_transform(LAYOUT.bounds, w, h)
    x0, y0, x1, y1 = padded(LAYOUT.bounds)
    (l, tp), (r, b) = t.to_px(x0, y0), t.to_px(x1, y1)
    assert 0 <= l and 0 <= tp and r <= w + 1e-6 and b <= h + 1e-6
    assert abs((l + r) / 2 - w / 2) < 1e-6 and abs((tp + b) / 2 - h / 2) < 1e-6


def test_scaling_is_proportional_and_aspect_is_preserved_on_resize():
    a, b = fit_transform(LAYOUT.bounds, 800, 700, margin=0), fit_transform(LAYOUT.bounds, 1600, 1400, margin=0)
    assert abs(b.scale / a.scale - 2.0) < 1e-9
    k = LAYOUT.key("Enter")
    ra, rb = rect_px(a, k.x, k.y, k.width, k.height), rect_px(b, k.x, k.y, k.width, k.height)
    assert abs(rb[2] / ra[2] - 2) < 1e-9 and abs(ra[2] / ra[3] - rb[2] / rb[3]) < 1e-9
    wide = fit_transform(LAYOUT.bounds, 2000, 400)                  # a very wide window is limited by height, never stretched
    assert abs(wide.scale - fit_transform(LAYOUT.bounds, 400 * 3, 400).scale) < 1e-9


def test_pixel_unit_round_trip():
    t = fit_transform(LAYOUT.bounds, 900, 500)
    x, y = t.to_units(*t.to_px(3.25, 2.5))
    assert abs(x - 3.25) < 1e-9 and abs(y - 2.5) < 1e-9


def test_every_key_is_hit_at_its_centre_and_gaps_hit_nothing():
    t = fit_transform(LAYOUT.bounds, 1000, 430)
    for k in LAYOUT.keys:
        l, tp, w, h = rect_px(t, k.x, k.y, k.width, k.height, KEY_INSET)
        assert hit_test(LAYOUT.keys, t, l + w / 2, tp + h / 2) == k.key_id
    a, s_ = LAYOUT.key("A"), LAYOUT.key("S")
    gap = t.to_px(a.x + a.width, a.y + 0.5)                          # exactly on the border between A and S
    assert hit_test(LAYOUT.keys, t, *gap) is None
    assert hit_test(LAYOUT.keys, t, -5, -5) is None


def test_knob_is_never_hit_as_a_key_and_no_key_rect_leaves_the_widget():
    t = fit_transform(LAYOUT.bounds, 1000, 430)
    e = LAYOUT.elements[0]
    l, tp, w, h = rect_px(t, e.x, e.y, e.width, e.height)
    assert hit_test(LAYOUT.keys, t, l + w / 2, tp + h / 2) is None
    for k in LAYOUT.keys:
        l, tp, w, h = rect_px(t, k.x, k.y, k.width, k.height, KEY_INSET)
        assert l >= 0 and tp >= 0 and l + w <= 1000 and tp + h <= 430


# ------------------------------------------------------------------ mapping vs layout (the editing rule)
def test_every_layout_key_is_listed_and_only_mapped_keys_are_editable():
    assert len(LAYOUT.keys) == 81 and MAPPED <= set(LAYOUT.key_ids)
    editable = {k for k in LAYOUT.key_ids if P.has_mapping(k)}
    assert editable == MAPPED and len(set(LAYOUT.key_ids) - editable) == 65
    assert {m.key_id for m in P.mappings if m.physically_confirmed} == {"Esc", "A", "S"}
    assert all(m.confidence.value == "capture_supported" for m in P.mappings if m.key_id not in ("Esc", "A", "S"))


def test_visual_position_is_never_used_for_the_buffer_offset(tmp_path):
    from src.devices import DeviceProfile, KeyboardLayout, LayoutKey
    shuffled = KeyboardLayout(LAYOUT.layout_id, LAYOUT.name, tuple(LayoutKey(k.key_id, k.x, k.y + 10, k.width, k.height) for k in LAYOUT.keys[::-1]))
    q = DeviceProfile(P.profile_id, P.name, P.led_count, P.mappings, shuffled, P.translation)
    s = EditorSession(q, default_scene_storage(tmp_path))
    s.set_selection(["A"])
    s.apply_color((1, 2, 3))
    assert s.scene.base.is_assigned(135 // 3) and len(s.scene.base.colors) == 1
