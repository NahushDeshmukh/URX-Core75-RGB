"""Step C: device profile, layout, registry, scene compatibility. Offline only: no HID, no packets, no GUI."""
import ast
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

from src import key_mapping, protocol
from src.devices import (LinearRgbTranslation, TableTranslation, Confidence, DeviceProfile, DeviceProfileError, KeyboardLayout, KeyMapping, LayoutKey, URX_CORE75_SE_ID,
                         build_urx_core75_se_profile, check_scene_for_profile, default_scene_check, get_profile,
                         layout_from_dict, layout_to_dict, load_layout, register_profile, registered_profile_ids,
                         scene_key_colors, unregister_profile)
from src.devices.urx_core75_se import LAYOUT_PATH, LED_COUNT
from src.engine import Frame
from src.models import new_scene
from src.storage import SceneStorage, SceneStorageError

ROOT = Path(__file__).resolve().parent.parent


def km(key, led, conf=Confidence.CAPTURE_SUPPORTED, ev="test evidence", off=None):
    return KeyMapping(key, led, led * 3 if off is None else off, conf, ev)


def profile(maps=(), layout=None, n=8, pid="test_kb"):
    return DeviceProfile(pid, "Test keyboard", n, tuple(maps), layout)


# ------------------------------------------------------------------ layout
def test_layout_valid_and_lookup_case_insensitive():
    lay = KeyboardLayout("test_kb", "T", (LayoutKey("Esc", 0, 0), LayoutKey("A", 1.5, 1, 2, 1, row=1, column=0, label="A key")))
    assert lay.key("esc").key_id == "Esc" and lay.has_key("a") and not lay.has_key("Z") and lay.key_ids == ("Esc", "A")
    with pytest.raises(DeviceProfileError, match="no position"):
        lay.key("Z")


def test_layout_rejects_duplicate_identity_even_by_case():
    with pytest.raises(DeviceProfileError, match="duplicate physical key"):
        KeyboardLayout("test_kb", "T", (LayoutKey("A", 0, 0), LayoutKey("a", 1, 0)))


def test_layout_rejects_overlap_but_allows_touching():
    with pytest.raises(DeviceProfileError, match="overlap"):
        KeyboardLayout("test_kb", "T", (LayoutKey("A", 0, 0), LayoutKey("B", 0.5, 0)))
    KeyboardLayout("test_kb", "T", (LayoutKey("A", 0, 0), LayoutKey("B", 1, 0), LayoutKey("C", 0, 1)))


@pytest.mark.parametrize("kw", [dict(x=-1), dict(y=-0.1), dict(x=math.nan), dict(y=math.inf), dict(width=0), dict(height=-1),
                                dict(width=True), dict(x="1"), dict(row=-1), dict(column=1.5), dict(label=" "), dict(key_id=""),
                                dict(key_id=" A"), dict(key_id="x" * 33)])
def test_layout_key_rejects_bad_values(kw):
    args = dict(key_id="A", x=0, y=0)
    args.update(kw)
    with pytest.raises(DeviceProfileError):
        LayoutKey(**args)


def test_layout_json_round_trip_and_strict_fields():
    lay = KeyboardLayout("test_kb", "T", (LayoutKey("A", 0, 0, 1.25, 1, 0, 0, "A"),), "note")
    assert layout_from_dict(json.loads(json.dumps(layout_to_dict(lay)))) == lay
    d = layout_to_dict(lay)
    for mutate in (lambda x: x.update(extra=1), lambda x: x.pop("keys"), lambda x: x.update(unit="mm"),
                   lambda x: x.update(schema_version=2), lambda x: x["keys"][0].update(offset=3),
                   lambda x: x["keys"][0].pop("x"), lambda x: x.update(keys={})):
        bad = json.loads(json.dumps(d))
        mutate(bad)
        with pytest.raises(DeviceProfileError):
            layout_from_dict(bad)
    with pytest.raises(DeviceProfileError):
        layout_from_dict([])


def test_shipped_layout_is_complete_visual_layout_with_no_rgb_fields():
    lay = load_layout(LAYOUT_PATH)
    assert lay.layout_id == URX_CORE75_SE_ID and len(lay.keys) == 81 and "reference-image-derived" in lay.source
    raw = json.loads(LAYOUT_PATH.read_text(encoding="utf-8"))
    for k in raw["keys"] + raw["elements"]:
        assert not ({"led", "led_index", "offset", "buffer_offset", "confidence", "physically_confirmed"} & set(k))


def test_shipped_layout_knob_is_an_element_not_a_key():
    lay = load_layout(LAYOUT_PATH)
    assert [(e.element_id, e.kind) for e in lay.elements] == [("knob", "knob")]
    assert not lay.has_key("knob") and not get_profile(URX_CORE75_SE_ID).has_mapping("knob")


def test_shipped_layout_geometry_is_a_75_percent_ansi_board():
    lay = load_layout(LAYOUT_PATH)
    rows = {}
    for k in lay.keys:
        rows.setdefault(k.row, []).append(k)
    assert sorted(rows) == [0, 1, 2, 3, 4, 5] and [len(rows[r]) for r in range(6)] == [14, 15, 15, 14, 14, 9]
    w = {k.key_id: k.width for k in lay.keys}
    assert (w["Tab"], w["Caps"], w["LShift"], w["RShift"], w["Enter"], w["Backspace"], w["Space"]) == (1.5, 1.75, 2.25, 1.75, 2.25, 2.0, 6.25)
    for r in range(1, 5):                                           # rows 1-4 fill exactly 16u
        assert abs(max(k.x + k.width for k in rows[r]) - 16.0) < 1e-9
    assert lay.key("Up").x == lay.key("Down").x and lay.key("Home").x == lay.key("PgDn").x == 15.0
    assert lay.bounds[0] == 0.0 and 16.0 <= lay.bounds[2] < 16.2 and lay.bounds[3] == 6.0


def test_layout_elements_validation_and_backward_compatibility():
    from src.devices import LayoutElement
    k = LayoutKey("A", 0, 0)
    KeyboardLayout("test_kb", "T", (k,), elements=(LayoutElement("knob", "knob", 2, 0),))
    with pytest.raises(DeviceProfileError, match="overlaps key"):
        KeyboardLayout("test_kb", "T", (k,), elements=(LayoutElement("knob", "knob", 0.5, 0),))
    with pytest.raises(DeviceProfileError, match="collide"):
        KeyboardLayout("test_kb", "T", (k,), elements=(LayoutElement("a", "knob", 3, 0),))
    with pytest.raises(DeviceProfileError, match="duplicate element"):
        KeyboardLayout("test_kb", "T", elements=(LayoutElement("k", "knob", 0, 0), LayoutElement("K", "knob", 3, 0)))
    for bad in (dict(kind="button"), dict(width=0), dict(x=-1), dict(element_id="")):
        args = dict(element_id="knob", kind="knob", x=0, y=0)
        args.update(bad)
        with pytest.raises(DeviceProfileError):
            LayoutElement(**args)
    old = {"schema_version": 1, "layout_id": "test_kb", "name": "T", "unit": "key_unit", "keys": []}     # no source/elements: still valid
    assert layout_from_dict(old).elements == () and layout_from_dict(old).source == ""
    lay = KeyboardLayout("test_kb", "T", (k,), "n", "src", (LayoutElement("knob", "knob", 2, 0, label="Knob"),))
    assert layout_from_dict(json.loads(json.dumps(layout_to_dict(lay)))) == lay
    assert KeyboardLayout("test_kb", "T").bounds == (0.0, 0.0, 0.0, 0.0)
    bad = layout_to_dict(lay)
    bad["elements"][0]["led"] = 3
    with pytest.raises(DeviceProfileError):
        layout_from_dict(bad)


def test_layout_visual_position_never_decides_rgb_offset():
    p = get_profile(URX_CORE75_SE_ID)
    lay = p.layout
    assert p.offset_for_key("Q") == 90 and p.offset_for_key("A") == 135 and p.offset_for_key("Enter") == 168
    moved = KeyboardLayout(lay.layout_id, lay.name, tuple(LayoutKey(k.key_id, k.x + 0.01 * i, k.y) for i, k in enumerate(lay.keys)))
    q = DeviceProfile(p.profile_id, p.name, p.led_count, p.mappings, moved, p.translation)
    assert q.mappings == p.mappings and q.offset_for_key("Q") == 90


def test_load_layout_missing_or_bad_file(tmp_path):
    with pytest.raises(DeviceProfileError):
        load_layout(tmp_path / "nope.json")
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    with pytest.raises(DeviceProfileError):
        load_layout(tmp_path / "bad.json")


# ------------------------------------------------------------------ profile validation
def test_profile_valid_basic():
    p = profile([km("A", 1), km("B", 2)])
    assert p.buffer_size == 24 and p.mapped_keys == ("A", "B") and p.led_for_key("a") == 1 and p.offset_for_key("B") == 6
    assert p.key_for_led(1) == "A" and p.key_for_led(0) is None and p.key_for_offset(6) == "B"


def test_profile_duplicate_physical_key_identity():
    with pytest.raises(DeviceProfileError, match="duplicate physical key"):
        profile([km("A", 1), km("a", 2)])


def test_profile_duplicate_led_index_prohibited():
    with pytest.raises(DeviceProfileError, match="duplicate LED index"):
        profile([km("A", 1), km("B", 1, off=9)])


def test_profile_duplicate_buffer_offset_prohibited():
    with pytest.raises(DeviceProfileError, match="duplicate buffer offset"):
        profile([km("A", 1), km("B", 2, off=3)])


@pytest.mark.parametrize("off", [-3, 1, 2, 4, 24, 27, 100, True, 3.0, "3"])
def test_profile_invalid_buffer_offsets(off):
    with pytest.raises(DeviceProfileError):
        profile([KeyMapping("A", 1, off, Confidence.CAPTURE_SUPPORTED, "e")])


def test_profile_last_valid_offset_and_one_past():
    profile([km("A", 7)])                                     # offset 21 = last triplet of 24 bytes
    with pytest.raises(DeviceProfileError, match="outside"):
        profile([km("A", 8)])


def test_profile_offset_must_match_led_index():
    with pytest.raises(DeviceProfileError, match="does not match LED index"):
        profile([km("A", 1, off=6)])


@pytest.mark.parametrize("led", [-1, 1.0, True, "1"])
def test_mapping_rejects_bad_led_index(led):
    with pytest.raises(DeviceProfileError):
        KeyMapping("A", led, 3, Confidence.CAPTURE_SUPPORTED, "e")


def test_mapping_requires_evidence_unless_unverified():
    with pytest.raises(DeviceProfileError, match="evidence"):
        KeyMapping("A", 1, 3, Confidence.CAPTURE_SUPPORTED, " ")
    with pytest.raises(DeviceProfileError, match="evidence"):
        KeyMapping("A", 1, 3, Confidence.PHYSICALLY_CONFIRMED, "")
    KeyMapping("A", 1, 3, Confidence.UNVERIFIED, "")
    with pytest.raises(DeviceProfileError):
        KeyMapping("A", 1, 3, "capture_supported", "e")


@pytest.mark.parametrize("kw", [dict(led_count=0), dict(led_count=4097), dict(led_count=True), dict(led_count=1.5),
                                dict(profile_id="a b"), dict(name=" "), dict(translation="linear")])
def test_profile_rejects_bad_fields(kw):
    args = dict(profile_id="test_kb", name="T", led_count=8)
    args.update(kw)
    with pytest.raises(DeviceProfileError):
        DeviceProfile(**args)


def test_profile_rejects_non_mapping_objects_and_layout_id_mismatch():
    with pytest.raises(DeviceProfileError):
        DeviceProfile("test_kb", "T", 8, ("A",))
    with pytest.raises(DeviceProfileError, match="does not match profile id"):
        profile(layout=KeyboardLayout("other", "O"))
    with pytest.raises(DeviceProfileError):
        profile(layout="x")


# ------------------------------------------------------------------ missing / unknown / partial
def test_unknown_key_versus_known_but_unmapped_key():
    lay = KeyboardLayout("test_kb", "T", (LayoutKey("A", 0, 0), LayoutKey("B", 1, 0)))
    p = profile([km("A", 1)], lay)
    with pytest.raises(DeviceProfileError, match="unknown key"):
        p.mapping("Zzz")
    with pytest.raises(DeviceProfileError, match="no RGB mapping yet"):
        p.mapping("B")
    assert p.layout_keys_without_mapping() == ("B",) and p.mapped_keys_without_position() == ()
    assert not p.has_mapping("B") and not p.has_mapping(5)


def test_partial_profiles_are_valid():
    empty = profile()
    assert empty.mappings == () and empty.confirmed_keys == () and empty.key_for_led(3) is None
    only_mapping = profile([km("A", 1)])                      # no layout at all
    assert only_mapping.layout is None and only_mapping.mapped_keys_without_position() == ("A",)
    lay_only = profile(layout=KeyboardLayout("test_kb", "T", (LayoutKey("A", 0, 0),)))
    assert lay_only.layout_keys_without_mapping() == ("A",)


def test_progressive_extension_keeps_earlier_mappings():
    p = profile([km("A", 1)])
    p2 = DeviceProfile(p.profile_id, p.name, p.led_count, p.mappings + (km("B", 2),))
    assert p2.led_for_key("A") == 1 and p2.led_for_key("B") == 2


def test_key_for_led_and_offset_range_checks():
    p = profile([km("A", 1)])
    for bad in (-1, 8, 1.0, True):
        with pytest.raises(DeviceProfileError):
            p.key_for_led(bad)
    for bad in (-3, 24, 4, "3"):
        with pytest.raises(DeviceProfileError):
            p.key_for_offset(bad)


# ------------------------------------------------------------------ confidence
def test_confidence_is_kept_distinct_and_filterable():
    p = profile([km("A", 1, Confidence.PHYSICALLY_CONFIRMED), km("B", 2), km("C", 3, Confidence.UNVERIFIED, "")])
    assert p.confirmed_keys == ("A",) and p.keys_with(Confidence.CAPTURE_SUPPORTED) == ("B",) and p.keys_with(Confidence.UNVERIFIED) == ("C",)
    assert p.mapping("A", require_confirmed=True).physically_confirmed
    for k in ("B", "C"):
        with pytest.raises(DeviceProfileError, match="not physically confirmed"):
            p.mapping(k, require_confirmed=True)
        assert not p.mapping(k).physically_confirmed


# ------------------------------------------------------------------ the URX profile
def test_urx_profile_matches_key_mapping_exactly():
    p = build_urx_core75_se_profile()
    assert p.led_count == LED_COUNT == protocol.RGB_LEN // 3 == 128 and p.buffer_size == protocol.RGB_LEN
    assert len(p.mappings) == len(key_mapping.KEYS)
    for name, info in key_mapping.KEYS.items():
        m = p.mapping(name)
        assert (m.led_index, m.buffer_offset, m.physically_confirmed, m.evidence) == (info.led, info.offset, info.physically_confirmed, info.evidence)
        assert m.confidence is (Confidence.PHYSICALLY_CONFIRMED if info.physically_confirmed else Confidence.CAPTURE_SUPPORTED)


def test_urx_confirmed_keys_are_exactly_esc_a_s_and_nothing_is_unverified():
    p = build_urx_core75_se_profile()
    assert set(p.confirmed_keys) == {"Esc", "A", "S"}
    assert p.keys_with(Confidence.UNVERIFIED) == ()
    assert {m.key_id for m in p.mappings if m.confidence is Confidence.CAPTURE_SUPPORTED} == set(key_mapping.KEYS) - {"Esc", "A", "S"}
    assert (p.led_for_key("Esc"), p.led_for_key("A"), p.led_for_key("S")) == (0, 45, 46)
    assert (p.offset_for_key("Esc"), p.offset_for_key("A"), p.offset_for_key("S")) == (0, 135, 138)
    assert p.offset_for_key("R") == 99 and p.mapping("R").confidence is Confidence.CAPTURE_SUPPORTED


def test_urx_visible_but_unmapped_keys_have_no_rgb_mapping_and_other_names_are_unknown():
    p = build_urx_core75_se_profile()
    assert len(p.layout_keys_without_mapping()) == 81 - len(p.mappings) == 65
    for k in ("F1", "Space", "Backspace", "Z", "Tab", "Up", "Fn"):
        assert p.layout.has_key(k) and not p.has_mapping(k)
        with pytest.raises(DeviceProfileError, match="no RGB mapping yet"):
            p.mapping(k)
    for k in ("knob", "Nope"):
        with pytest.raises(DeviceProfileError, match="unknown key"):
            p.mapping(k)
    assert p.mapped_keys_without_position() == ()                       # every mapped key is visible in the layout
    assert p.key_for_led(44) is None and p.key_for_led(55) is None         # the documented gap at LED 55 stays unexplained


def test_urx_confirmation_only_changes_through_key_mapping(monkeypatch):
    info = key_mapping.KEYS["R"]
    monkeypatch.setitem(key_mapping.KEYS, "R", key_mapping.KeyInfo("R", info.offset, True, "pretend promotion"))
    assert build_urx_core75_se_profile().mapping("R").physically_confirmed       # follows key_mapping, nothing else
    assert not build_urx_core75_se_profile().mapping("Q").physically_confirmed


def test_urx_profile_is_registered_and_registry_rules():
    assert URX_CORE75_SE_ID in registered_profile_ids() and get_profile(URX_CORE75_SE_ID).led_count == 128
    with pytest.raises(DeviceProfileError, match="unknown device profile"):
        get_profile("nope")
    with pytest.raises(DeviceProfileError, match="already registered"):
        register_profile(build_urx_core75_se_profile())
    with pytest.raises(DeviceProfileError):
        register_profile("x")
    register_profile(profile(), replace=False)
    try:
        assert "test_kb" in registered_profile_ids()
    finally:
        unregister_profile("test_kb")
    assert "test_kb" not in registered_profile_ids()


# ------------------------------------------------------------------ layout and RGB mapping are independent
def test_layout_never_changes_rgb_mapping():
    maps = [km("A", 1), km("B", 2)]
    a = profile(maps)
    b = profile(maps, KeyboardLayout("test_kb", "T", (LayoutKey("B", 0, 0), LayoutKey("A", 9, 9))))
    c = profile(maps, KeyboardLayout("test_kb", "T", (LayoutKey("A", 0, 0), LayoutKey("B", 1, 0))))
    assert a.mappings == b.mappings == c.mappings
    assert [b.offset_for_key(k) for k in "AB"] == [c.offset_for_key(k) for k in "AB"] == [3, 6]


def test_layout_position_cannot_be_used_as_a_mapping():
    p = profile(layout=KeyboardLayout("test_kb", "T", (LayoutKey("A", 0, 0),)))
    with pytest.raises(DeviceProfileError):
        p.offset_for_key("A")


# ------------------------------------------------------------------ engine integration
def test_frame_from_key_colors_and_back():
    p = build_urx_core75_se_profile()
    f = p.frame_from_key_colors({"Esc": (128, 0, 255), "a": (0, 255, 170), "S": (255, 255, 0)})
    assert isinstance(f, Frame) and f.led_count == 128
    assert (f.color(0), f.color(45), f.color(46)) == ((128, 0, 255), (0, 255, 170), (255, 255, 0))
    assert f.changed_leds(Frame.black(128)) == [0, 45, 46]
    back = p.key_colors_from_frame(f)
    assert back["Esc"] == (128, 0, 255) and back["A"] == (0, 255, 170) and back["Q"] == (0, 0, 0) and len(back) == len(p.mappings)
    assert set(p.key_colors_from_frame(f, only_confirmed=True)) == {"Esc", "A", "S"}


def test_frame_from_key_colors_over_a_base_and_confirmed_only():
    p = build_urx_core75_se_profile()
    base = Frame.filled(128, (1, 2, 3))
    f = p.frame_from_key_colors({"A": (9, 9, 9)}, base)
    assert f.color(45) == (9, 9, 9) and f.color(44) == (1, 2, 3) and base.color(45) == (1, 2, 3)
    p.frame_from_key_colors({"Q": (1, 1, 1)})
    with pytest.raises(DeviceProfileError, match="not physically confirmed"):
        p.frame_from_key_colors({"Q": (1, 1, 1)}, require_confirmed=True)


def test_frame_conversion_errors():
    p = build_urx_core75_se_profile()
    with pytest.raises(DeviceProfileError, match="unknown key"):
        p.frame_from_key_colors({"Nope": (1, 1, 1)})
    with pytest.raises(DeviceProfileError, match="key 'A'"):
        p.frame_from_key_colors({"A": (256, 0, 0)})
    with pytest.raises(DeviceProfileError, match="128 LEDs"):
        p.frame_from_key_colors({}, Frame.black(10))
    with pytest.raises(DeviceProfileError, match="128 LEDs"):
        p.key_colors_from_frame(Frame.black(10))
    with pytest.raises(DeviceProfileError):
        p.key_colors_from_frame("not a frame")


def test_frame_conversion_is_atomic_on_error():
    p = build_urx_core75_se_profile()
    base = Frame.black(128)
    with pytest.raises(DeviceProfileError):
        p.frame_from_key_colors({"A": (1, 1, 1), "Nope": (1, 1, 1)}, base)
    assert base == Frame.black(128)


# ------------------------------------------------------------------ scene / device layout compatibility
def test_scene_compatibility_rules():
    p = build_urx_core75_se_profile()
    ok = new_scene("S", 128, scene_id="s1", device_layout=URX_CORE75_SE_ID)
    check_scene_for_profile(ok, p)
    default_scene_check(ok)
    default_scene_check(new_scene("neutral", 8, scene_id="s2"))                     # no device_layout: always fine
    check_scene_for_profile(new_scene("n", 128, scene_id="s3"), p)
    with pytest.raises(DeviceProfileError, match="has 8 LEDs"):
        check_scene_for_profile(new_scene("n", 8, scene_id="s4"), p)
    with pytest.raises(DeviceProfileError, match="targets device layout"):
        check_scene_for_profile(new_scene("n", 128, scene_id="s5", device_layout="other_kb"), p)
    with pytest.raises(DeviceProfileError, match="unknown device profile"):
        default_scene_check(new_scene("n", 128, scene_id="s6", device_layout="other_kb"))
    with pytest.raises(DeviceProfileError, match="has 8 LEDs"):
        default_scene_check(new_scene("n", 8, scene_id="s7", device_layout=URX_CORE75_SE_ID))


def test_scene_key_colors_use_the_engine_compositor():
    from src.models import LayerModel
    p = build_urx_core75_se_profile()
    s = new_scene("S", 128, scene_id="kc", device_layout=URX_CORE75_SE_ID).with_base_color(45, (0, 255, 170))
    s = s.add_layer(LayerModel("tint", "Tint", "static", blend_mode="additive", opacity=1.0, config={"color": "#000040"}, mask=(0, 45)))
    colors = scene_key_colors(s, p)
    assert colors["A"] == (0, 255, 234) and colors["Esc"] == (0, 0, 64) and colors["S"] == (0, 0, 0)
    assert scene_key_colors(s, p, only_confirmed=True).keys() == {"Esc", "A", "S"}
    with pytest.raises(DeviceProfileError):
        scene_key_colors(new_scene("x", 8, scene_id="x1"), p)


def test_storage_scene_check_is_opt_in_and_enforced_on_save_and_load(tmp_path):
    bad = new_scene("Bad", 8, scene_id="bad", device_layout=URX_CORE75_SE_ID)
    plain = SceneStorage(tmp_path / "plain")
    plain.save(bad)                                                                 # default storage: unchanged behaviour
    strict = SceneStorage(tmp_path / "strict", scene_check=default_scene_check)
    with pytest.raises(SceneStorageError, match="rejected"):
        strict.save(bad)
    assert not (tmp_path / "strict" / "bad.scene.json").exists()
    strict.save(new_scene("Good", 128, scene_id="good", device_layout=URX_CORE75_SE_ID))
    assert strict.load("good").device_layout == URX_CORE75_SE_ID
    SceneStorage(tmp_path / "plain2").save(new_scene("U", 128, scene_id="unk", device_layout="other_kb"))
    (tmp_path / "strict" / "unk.scene.json").write_bytes((tmp_path / "plain2" / "unk.scene.json").read_bytes())
    with pytest.raises(SceneStorageError, match="unknown device profile"):
        strict.load("unk")
    assert [s.scene_id for s in strict.list_scenes() if s.error] == ["unk"]         # listed with an error, not hidden


# ------------------------------------------------------------------ independence
def _imports(path):
    out = set()
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            out.add(("." * n.level) + (n.module or "") + "|" + ",".join(a.name for a in n.names))
    return out


def test_engine_does_not_import_devices_or_anything_hardware():
    for f in (ROOT / "src" / "engine").glob("*.py"):
        text = " ".join(_imports(f))
        for bad in ("devices", "key_mapping", "protocol", "hid", "recovery", "controller", "rgb_buffer", "models", "storage"):
            assert bad not in text, (f.name, bad)


def test_models_and_storage_do_not_import_devices():
    for d in ("models", "storage"):
        for f in (ROOT / "src" / d).glob("*.py"):
            assert "devices" not in " ".join(_imports(f)), f.name


def test_devices_import_no_transport_protocol_recovery_or_gui():
    for f in (ROOT / "src" / "devices").glob("*.py"):
        text = " ".join(_imports(f))
        for bad in ("hid_device", "hid_enumerate", "recovery", "controller", "protocol", "rgb_buffer", "live_stage", "dry_run",
                    "PySide6", "gui", "hid|", "import hid"):
            assert bad not in text, (f.name, bad)


def test_importing_devices_loads_no_hardware_module():
    code = ("import sys; sys.path.insert(0, r'%s'); import src.devices, src.engine; "
            "bad=[m for m in sys.modules if m in ('hid','PySide6') or m.startswith(('src.hid_device','src.recovery','src.controller',"
            "'src.rgb_buffer','src.live_stage','src.hid_enumerate','gui'))]; print(bad)" % ROOT)
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "[]", r.stderr + r.stdout


def test_engine_imports_without_devices_loaded():
    code = ("import sys; sys.path.insert(0, r'%s'); import src.engine; print('src.devices' in sys.modules)" % ROOT)
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.stdout.strip() == "False", r.stderr
