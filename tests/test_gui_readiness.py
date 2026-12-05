"""Everything a GUI will need, exercised WITHOUT a GUI, a keyboard or the shipped (empty) layout.
A synthetic layout is used only inside these tests; nothing here is a claim about the real URX key positions."""
import subprocess
import sys
from pathlib import Path

import pytest

from src.app import default_scene_storage
from src.devices import (Confidence, DeviceProfile, DeviceProfileError, KeyboardLayout, KeyMapping, LayoutKey, LinearRgbTranslation,
                         TableTranslation, URX_CORE75_SE_ID, get_profile)
from src.engine import Frame
from src.models import LayerModel, hex_to_rgb, new_scene, rgb_to_hex
from src.storage import SceneStorage, SceneStorageError

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- generic translation (not a universal linear rule)
def test_table_translation_lets_a_device_define_its_own_mapping():
    t = TableTranslation(offsets=(6, 0, 3), size=9)
    m = [KeyMapping("A", 0, 6, Confidence.CAPTURE_SUPPORTED, "e"), KeyMapping("B", 1, 0, Confidence.CAPTURE_SUPPORTED, "e")]
    p = DeviceProfile("odd_kb", "Odd", 3, tuple(m), None, t)            # offset != led*3 is fine for THIS device
    assert p.offset_for_key("A") == 6 and p.led_for_key("A") == 0 and p.key_for_offset(0) == "B" and p.buffer_size == 9
    f = p.frame_from_key_colors({"A": (1, 2, 3)})
    assert f.color(0) == (1, 2, 3)
    with pytest.raises(DeviceProfileError, match="does not match LED index"):
        DeviceProfile("odd_kb", "Odd", 3, (KeyMapping("A", 0, 3, Confidence.CAPTURE_SUPPORTED, "e"),), None, t)
    with pytest.raises(DeviceProfileError, match="invalid RGB buffer offset"):
        DeviceProfile("odd_kb", "Odd", 3, (KeyMapping("A", 0, 4, Confidence.CAPTURE_SUPPORTED, "e"),), None, t)


def test_table_translation_validation():
    for kw in (dict(offsets=(), size=9), dict(offsets=(0, 0), size=9), dict(offsets=(0, 2), size=9), dict(offsets=(0, 9), size=9),
               dict(offsets=(-3,), size=9), dict(offsets=(0,), size=0), dict(offsets=(True,), size=9)):
        with pytest.raises(DeviceProfileError):
            TableTranslation(**kw)
    with pytest.raises(DeviceProfileError, match="3 offsets"):
        DeviceProfile("odd_kb", "Odd", 4, (), None, TableTranslation((0, 3, 6), 9))


def test_generic_profile_does_not_force_the_linear_rule_but_urx_does():
    assert isinstance(get_profile(URX_CORE75_SE_ID).translation, LinearRgbTranslation)
    with pytest.raises(DeviceProfileError):
        LinearRgbTranslation(0)
    with pytest.raises(DeviceProfileError):
        DeviceProfile("x_kb", "X", 4, (), None, "linear")
    four = DeviceProfile("x_kb", "X", 4, (KeyMapping("A", 1, 4, Confidence.CAPTURE_SUPPORTED, "e"),), None, LinearRgbTranslation(4))
    assert four.buffer_size == 16 and four.offset_for_key("A") == 4          # a 4-byte-per-LED device is expressible


def test_urx_profile_still_enforces_three_byte_linear_offsets():
    urx = get_profile(URX_CORE75_SE_ID)
    for m in urx.mappings:
        assert m.buffer_offset == m.led_index * 3
    with pytest.raises(DeviceProfileError, match="does not match LED index"):
        DeviceProfile(urx.profile_id, urx.name, urx.led_count, (KeyMapping("A", 45, 138, Confidence.CAPTURE_SUPPORTED, "e"),), None, urx.translation)


# ---------------------------------------------------------------- default storage with device check
def test_default_scene_storage_validates_device_layout_but_allows_neutral(tmp_path):
    st = default_scene_storage(tmp_path)
    st.save(new_scene("Neutral 8", 8, scene_id="neutral8"))                      # no device_layout: always accepted
    st.save(new_scene("Neutral 128", 128, scene_id="neutral128"))
    st.save(new_scene("URX", 128, scene_id="urx", device_layout=URX_CORE75_SE_ID))
    with pytest.raises(SceneStorageError, match="has 8 LEDs"):
        st.save(new_scene("Bad count", 8, scene_id="badcount", device_layout=URX_CORE75_SE_ID))
    with pytest.raises(SceneStorageError, match="unknown device profile"):
        st.save(new_scene("Bad id", 128, scene_id="badid", device_layout="no_such_kb"))
    assert sorted(s.scene_id for s in st.list_scenes()) == ["neutral128", "neutral8", "urx"]


def test_plain_scene_storage_stays_check_free_and_default_folder_wiring(tmp_path, monkeypatch):
    SceneStorage(tmp_path).save(new_scene("x", 8, scene_id="x", device_layout="no_such_kb"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "la"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "la"))
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path / "home"))
    st = default_scene_storage()
    assert st.directory.is_dir() and st.directory.name == "scenes"
    assert tmp_path in st.directory.parents                                        # redirected; the real AppData was not touched


def test_app_and_storage_import_no_hardware_code():
    code = ("import sys; sys.path.insert(0, r'%s'); import src.app, src.storage; "
            "print([m for m in sys.modules if m in ('hid','PySide6') or m.startswith(('src.hid_device','src.recovery','src.controller',"
            "'src.rgb_buffer','src.live_stage','src.hid_enumerate','gui'))])" % ROOT)
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.stdout.strip() == "[]", r.stderr + r.stdout
    code2 = "import sys; sys.path.insert(0, r'%s'); import src.storage; print('src.devices' in sys.modules)" % ROOT
    r = subprocess.run([sys.executable, "-I", "-c", code2], capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.stdout.strip() == "False", r.stderr                                    # storage alone does not pull in devices


# ---------------------------------------------------------------- the GUI workflow, headless
def _demo_profile():
    keys = [("Esc", 0), ("A", 1), ("S", 2), ("D", 3)]
    maps = tuple(KeyMapping(k, i, i * 3, Confidence.PHYSICALLY_CONFIRMED if k in ("Esc", "A") else Confidence.CAPTURE_SUPPORTED, "demo evidence") for k, i in keys)
    lay = KeyboardLayout("demo_kb", "Demo", (LayoutKey("Esc", 0, 0), LayoutKey("A", 0, 1), LayoutKey("S", 1, 1), LayoutKey("D", 2, 1)))
    return DeviceProfile("demo_kb", "Demo", 8, maps, lay, LinearRgbTranslation(3))


def test_headless_gui_workflow_draw_select_edit_preview_save_load(tmp_path):
    p = _demo_profile()
    # drawing: geometry from the layout, joined to RGB info by key id only
    drawn = [(k.key_id, k.x, k.y, k.width, k.height, p.has_mapping(k.key_id), p.mapping(k.key_id).confidence) for k in p.layout.keys]
    assert len(drawn) == 4 and all(d[5] for d in drawn)
    # selecting one or several keys: a GUI keeps a set of key ids; each resolves to an LED
    selection = ["A", "s", "D"]
    leds = [p.led_for_key(k) for k in selection]
    assert leds == [1, 2, 3]
    # changing colours: the picker gives '#RRGGBB'; the base layer takes an LED index
    scene = new_scene("Demo", p.led_count, scene_id="demo", device_layout=None)
    for k in selection:
        scene = scene.with_base_color(p.led_for_key(k), hex_to_rgb("#00FFAA"))
    # displaying base colours per key
    base_view = p.key_colors_from_frame(scene.base.to_frame())
    assert base_view == {"Esc": (0, 0, 0), "A": (0, 255, 170), "S": (0, 255, 170), "D": (0, 255, 170)}
    assert rgb_to_hex(base_view["A"]) == "#00FFAA" and scene.base.is_assigned(1) and not scene.base.is_assigned(0)
    # software preview, with an effect layer on top and no keyboard
    scene = scene.add_layer(LayerModel("tint", "Tint", "static", blend_mode="additive", opacity=1.0, config={"color": "#000040"}, mask=(1, 2)))
    preview = p.key_colors_from_frame(scene.render(0.0))
    assert preview["A"] == (0, 255, 234) and preview["D"] == (0, 255, 170) and preview["Esc"] == (0, 0, 0)
    # preview is a pure function of the scene: the base is unchanged by effects (base stays independent)
    assert p.key_colors_from_frame(scene.base.to_frame()) == base_view
    # edit history for undo/redo: scenes are immutable, so earlier versions are simply kept
    history = [scene]
    history.append(scene.set_enabled("tint", False))
    assert history[0].render() != history[1].render() and history[0].layers[0].enabled
    # save, list, load, rename, delete
    st = SceneStorage(tmp_path)
    saved = st.save(scene)
    assert st.load("demo") == saved and [s.scene_id for s in st.list_scenes()] == ["demo"]
    assert st.rename("demo", "Renamed").name == "Renamed" and st.exists("demo")
    st.delete("demo")
    assert st.list_scenes() == []


def test_multi_key_edit_is_all_or_nothing_at_the_frame_level():
    p = _demo_profile()
    base = Frame.black(8)
    with pytest.raises(DeviceProfileError):
        p.frame_from_key_colors({"A": (1, 1, 1), "Missing": (2, 2, 2)}, base)
    assert base == Frame.black(8)
    out = p.frame_from_key_colors({"A": (1, 1, 1), "S": (2, 2, 2)}, base)
    assert out.changed_leds(base) == [1, 2]
