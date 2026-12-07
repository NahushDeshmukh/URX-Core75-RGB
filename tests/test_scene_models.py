"""Scene models: creation, base layer, layers, ordering, validation, JSON form, compositor compatibility, hardware independence."""
import ast
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.engine import BlendMode, Frame, compose
from src.models import (BaseLayerModel, EffectTypeSpec, LayerModel, ModelError, SceneError, SceneModel, check_id, hex_to_rgb,
                        new_scene, register_effect_type, rgb_to_hex, scene_from_dict, scene_to_dict, supported_effect_types,
                        validate_scene)

ROOT = Path(__file__).resolve().parent.parent
RED, GREEN, BLUE, YELLOW, AQUA, BLACK, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (0, 255, 170), (0, 0, 0), (255, 255, 255)


def lay(i="L1", color="#0000FF", **kw):
    return LayerModel(i, f"Layer {i}", "static", config={"color": color}, **kw)


def scene(n=128):
    s = new_scene("My scene", n, scene_id="demo", description="d", device_layout="urx_core75_se", metadata={"author": "me"})
    s = s.with_base_color(45, AQUA).with_base_color(46, YELLOW)
    return s.add_layer(lay("tint", "#0000FF", blend_mode=BlendMode.ADDITIVE, opacity=0.5, mask=(45, 46, 47))) \
            .add_layer(lay("glow", "#FFFFFF", blend_mode=BlendMode.SCREEN, opacity=0.25, enabled=False, palette=("#FF0000", (0, 255, 0)),
                           speed=2.5, direction="reverse"))


# ------------------------------------------------------------------ creation and base layer
def test_scene_creation_defaults():
    s = new_scene("Hello", 128)
    assert s.name == "Hello" and s.led_count == 128 and s.layers == () and s.schema_version == 1 and s.description == ""
    assert s.scene_id.startswith("scene-") and new_scene("x", 4).scene_id != new_scene("x", 4).scene_id
    assert s.created is None and s.modified is None and s.metadata == {} and s.device_layout is None
    with pytest.raises(Exception):
        s.name = "other"                                              # frozen


def test_base_layer_always_exists_and_every_led_has_a_colour():
    s = scene()
    assert isinstance(s.base, BaseLayerModel) and s.base.color(0) == BLACK and s.base.color(45) == AQUA and s.base.color(127) == BLACK
    assert s.base.is_assigned(45) and not s.base.is_assigned(0)
    with pytest.raises(SceneError):
        SceneModel("x", "x", None)                                     # no base -> rejected
    with pytest.raises(TypeError):
        SceneModel("x", "x")                                           # base is a required argument
    f = s.base.to_frame()
    assert f.led_count == 128 and f.color(45) == AQUA and f.color(46) == YELLOW and f.color(3) == BLACK


def test_default_colour_applies_only_to_unassigned_leds():
    b = BaseLayerModel(4, "#101010", {1: RED})
    assert [b.color(i) for i in range(4)] == [(16, 16, 16), RED, (16, 16, 16), (16, 16, 16)]
    b2 = b.with_default((1, 2, 3))
    assert b2.color(1) == RED and b2.color(0) == (1, 2, 3) and b.color(0) == (16, 16, 16)
    assert b.with_color(0, GREEN).is_assigned(0) and not b.with_color(0, GREEN).unassign(0).is_assigned(0)


def test_base_layer_round_trips_through_an_engine_frame():
    f = Frame.from_colors([RED, GREEN, BLACK, BLUE])
    b = BaseLayerModel.from_frame(f)
    assert b.to_frame() == f and [i for i, _ in b.colors] == [0, 1, 3]       # black is the default: not assigned
    assert BaseLayerModel.from_frame(f, (0, 255, 0)).to_frame() == f


@pytest.mark.parametrize("bad", [(256, 0, 0), (-1, 0, 0), (1, 2), "#12345", "#GGGGGG", "112233", None, 7, (True, 0, 0), (1.5, 0, 0)])
def test_invalid_rgb_values_are_rejected(bad):
    with pytest.raises(ModelError):
        BaseLayerModel(4, bad)
    with pytest.raises(ModelError):
        BaseLayerModel(4).with_color(0, bad)
    with pytest.raises(ModelError):
        lay(palette=(bad,))


def test_invalid_led_indices_and_counts_in_the_base():
    for led in (-1, 4, 1.0, True, "1"):
        with pytest.raises(ModelError):
            BaseLayerModel(4, colors={led: RED})
    for n in (0, -3, 4097, 2.0, True):
        with pytest.raises(ModelError):
            BaseLayerModel(n)
    with pytest.raises(ModelError):
        BaseLayerModel(4).color(4)
    with pytest.raises(ModelError, match="twice"):
        BaseLayerModel(4, colors=[(1, RED), (1, GREEN)])


# ------------------------------------------------------------------ layers
def test_multiple_layers_carry_all_requested_fields():
    s = scene()
    t, g = s.get_layer("tint"), s.get_layer("glow")
    assert t.effect_type == "static" and t.blend_mode is BlendMode.ADDITIVE and t.opacity == 0.5 and t.mask == (45, 46, 47) and t.enabled
    assert g.enabled is False and g.palette == (RED, GREEN) and g.speed == 2.5 and g.direction == "reverse" and g.mask is None
    assert t.config == {"color": "#0000FF"} and rgb_to_hex(hex_to_rgb("#00ffaa")) == "#00FFAA"
    assert supported_effect_types() == ["breathing", "colour_cycle", "gradient", "reactive", "static", "wave"]      # registry = engine catalog (Step 2b, 2d)


@pytest.mark.parametrize("kw,needle", [
    (dict(opacity=1.5), "opacity"), (dict(opacity=-0.1), "opacity"), (dict(opacity=True), "opacity"), (dict(opacity="1"), "opacity"),
    (dict(opacity=float("nan")), "opacity"), (dict(blend_mode="darken"), "blend mode"), (dict(blend_mode=None), "blend mode"),
    (dict(enabled="yes"), "enabled"), (dict(enabled=1), "enabled"), (dict(speed=-1), "speed"), (dict(speed=float("inf")), "speed"),
    (dict(speed=True), "speed"), (dict(direction="sideways"), "direction"), (dict(mask=(1, 1)), "duplicate"), (dict(mask=(-1,)), "mask"),
    (dict(mask=("a",)), "mask"), (dict(mask=(1.5,)), "mask"), (dict(mask="12"), "mask")])
def test_invalid_layer_fields_are_rejected_with_clear_messages(kw, needle):
    with pytest.raises(ModelError, match=needle):
        lay(**kw)


def test_effect_type_must_be_registered_and_config_valid():
    with pytest.raises(ModelError, match="unsupported effect type 'sparkle'"):
        LayerModel("a", "A", "sparkle", config={})
    for cfg in ({}, {"color": "red"}, {"color": "#00FF00", "extra": 1}, {"colour": "#00FF00"}, {"color": 5}):
        with pytest.raises(ModelError):
            LayerModel("a", "A", "static", config=cfg)
    with pytest.raises(ModelError):
        LayerModel("a", "A", "static", config={"color": "#00FF00", "x": object()})
    assert LayerModel("a", "A", "static", config={"color": "#00ff00"}).config == {"color": "#00FF00"}    # normalised


def test_a_new_effect_type_needs_no_change_to_the_scene_format(monkeypatch):
    from src.models import layer_models as LM
    monkeypatch.setattr(LM, "_REGISTRY", dict(LM._REGISTRY))
    seen = []
    def prep(cfg):
        if set(cfg) != {"width", "trigger"}:
            raise ModelError("wave needs width and trigger")
        return cfg
    register_effect_type(EffectTypeSpec("wavey", prep, lambda layer: seen.append(layer) or LM.StaticColor((1, 2, 3))))
    l = LayerModel("w", "Wave", "wavey", palette=("#FF0000", "#0000FF"), speed=3, direction="reverse", config={"width": 4, "trigger": "key"})
    s = new_scene("w", 4, scene_id="w1").add_layer(l)
    again = scene_from_dict(json.loads(json.dumps(scene_to_dict(s))))
    assert again == s and again.get_layer("w").config == {"width": 4, "trigger": "key"}
    assert again.render().color(0) == (1, 2, 3)
    with pytest.raises(ModelError):
        register_effect_type(EffectTypeSpec("wavey", prep, lambda layer: None))        # no silent replacement


def test_ids_are_validated():
    for good in ("a", "A1", "scene-1", "x_y", "a" * 64):
        assert check_id(good) == good
    for bad in ("", " ", "a b", "../x", "a/b", "a\\b", "a.b", "-x", "_x", "a" * 65, "CON", "nul", "com1", "LPT9", None, 5, "é"):
        with pytest.raises(ModelError):
            check_id(bad)
    with pytest.raises(SceneError):
        new_scene("n", 4, scene_id="../evil")
    with pytest.raises(ModelError):
        lay("bad id")


def test_scene_level_validation():
    s = scene()
    with pytest.raises(SceneError, match="duplicate layer ids"):
        s.add_layer(lay("tint"))
    with pytest.raises(SceneError, match="mask has an LED index >= led_count"):
        s.add_layer(lay("m", mask=(128,)))
    with pytest.raises(SceneError, match="mask has an LED index"):
        new_scene("n", 4).add_layer(lay("m", mask=(4,)))
    for bad in ("", "   ", "x" * 101, "a\nb"):
        with pytest.raises(SceneError):
            s.rename(bad)
    for kw in (dict(created="yesterday"), dict(modified="2026-12-05"), dict(device_layout="a b"), dict(description="d" * 2001),
               dict(metadata=[1]), dict(metadata={"x": object()}), dict(metadata={"x": float("nan")}), dict(schema_version=2),
               dict(schema_version=True)):
        with pytest.raises(SceneError):
            new_scene("n", 4, scene_id="s", **kw)
    with pytest.raises(SceneError):
        SceneModel("s", "n", BaseLayerModel(4), layers=("not a layer",))
    with pytest.raises(SceneError, match="unsupported schema version 2"):
        new_scene("n", 4, schema_version=2)
    assert new_scene("n", 4, created="2026-12-05T10:00:00Z").created == "2026-12-05T10:00:00Z"


# ------------------------------------------------------------------ ordering and independence of base vs effects
def test_layer_order_is_exact_and_edits_return_new_scenes():
    s = scene().add_layer(lay("top"), index=0)
    assert [l.layer_id for l in s.layers] == ["top", "tint", "glow"]
    m = s.move_layer("glow", 0)
    assert [l.layer_id for l in m.layers] == ["glow", "top", "tint"] and [l.layer_id for l in s.layers] == ["top", "tint", "glow"]
    r = m.remove_layer("top")
    assert [l.layer_id for l in r.layers] == ["glow", "tint"]
    with pytest.raises(SceneError):
        s.move_layer("top", 9)
    with pytest.raises(SceneError):
        s.remove_layer("nope")
    with pytest.raises(ModelError):
        s.update_layer("tint", layer_id="other")


def test_changing_a_base_colour_never_touches_effect_layers():
    s = scene()
    s2 = s.with_base_color(0, RED)
    assert s2.layers == s.layers and all(a is b for a, b in zip(s2.layers, s.layers))
    assert s2.base.color(0) == RED and s.base.color(0) == BLACK
    assert s.set_enabled("glow", True).get_layer("glow").palette == s.get_layer("glow").palette     # other settings kept
    assert s.update_layer("tint", opacity=0.9).base == s.base
    with pytest.raises(SceneError):
        s.with_base(BaseLayerModel(64))                                # LED-count mismatch


# ------------------------------------------------------------------ JSON form
def test_dict_round_trip_preserves_everything_and_is_plain_json():
    s = scene()
    d = scene_to_dict(s)
    assert json.loads(json.dumps(d)) == d
    assert scene_from_dict(json.loads(json.dumps(d))) == s
    assert [l["layer_id"] for l in d["layers"]] == ["tint", "glow"]
    assert d["base_layer"]["colors"] == {"45": "#00FFAA", "46": "#FFFF00"} and d["schema_version"] == 1
    blob = json.dumps(d).lower()
    for forbidden in ("packet", "usb", "hid", "0xaa", "vid", "pid", "endpoint", "report"):
        assert forbidden not in blob                                   # no transport details in a scene


def test_minimal_dict_gets_documented_defaults():
    s = scene_from_dict({"schema_version": 1, "scene_id": "m", "name": "M", "base_layer": {"led_count": 2, "default_color": "#000000"},
                         "layers": [{"layer_id": "a", "name": "A", "effect_type": "static", "config": {"color": "#010203"}}]})
    l = s.layers[0]
    assert (l.enabled, l.blend_mode, l.opacity, l.speed, l.direction, l.mask, l.palette) == (True, BlendMode.ALPHA, 1.0, 1.0, "forward", None, ())
    assert s.base.colors == () and s.description == ""


def _good():
    return scene_to_dict(scene())


@pytest.mark.parametrize("mutate,needle", [
    (lambda d: d.pop("scene_id"), "missing required"), (lambda d: d.pop("base_layer"), "missing required"),
    (lambda d: d.pop("layers"), "missing required"), (lambda d: d.__setitem__("extra", 1), "unknown field"),
    (lambda d: d.__setitem__("schema_version", 2), "unsupported schema version"), (lambda d: d.__setitem__("schema_version", "1"), "schema"),
    (lambda d: d.__setitem__("scene_id", "../x"), "scene_id"), (lambda d: d.__setitem__("layers", {}), "layers must be a list"),
    (lambda d: d.__setitem__("layers", [5]), "must be an object"), (lambda d: d["layers"][0].pop("effect_type"), "effect_type"),
    (lambda d: d["layers"][0].__setitem__("effect_type", "rainbow"), "unsupported effect type"),
    (lambda d: d["layers"][0].__setitem__("opacity", 2), "opacity"), (lambda d: d["layers"][0].__setitem__("blend_mode", "x"), "blend mode"),
    (lambda d: d["layers"][0].__setitem__("mask", [999]), "mask"), (lambda d: d["layers"][0].__setitem__("mask", [-1]), "mask"),
    (lambda d: d["layers"][0].__setitem__("surprise", 1), "unknown field"),
    (lambda d: d["layers"][0]["config"].__setitem__("color", "blue"), "config.color"),
    (lambda d: d["layers"].append(copy.deepcopy(d["layers"][0])), "duplicate layer ids"),
    (lambda d: d["base_layer"].__setitem__("led_count", 0), "led_count"), (lambda d: d["base_layer"].__setitem__("default_color", "x"), "default_color"),
    (lambda d: d["base_layer"]["colors"].__setitem__("500", "#000000"), "index"),
    (lambda d: d["base_layer"]["colors"].__setitem__("-1", "#000000"), "not an LED index"),
    (lambda d: d["base_layer"]["colors"].__setitem__("7", "#00000"), "hex string"),
    (lambda d: d["base_layer"].__setitem__("colors", []), "colors must be an object"),
    (lambda d: d["base_layer"].__setitem__("bogus", 1), "unknown field"),
])
def test_malformed_scene_dicts_are_rejected_with_clear_errors(mutate, needle):
    d = _good()
    mutate(d)
    with pytest.raises(SceneError, match=needle):
        scene_from_dict(d)


def test_scene_from_dict_rejects_non_objects():
    for bad in (None, [], "x", 5):
        with pytest.raises(SceneError):
            scene_from_dict(bad)


def test_validate_scene_catches_objects_forged_around_the_constructors():
    s = scene()
    validate_scene(s)
    forged = copy.deepcopy(s)
    object.__setattr__(forged.layers[0], "opacity", 9.0)
    with pytest.raises(SceneError):
        validate_scene(forged)
    forged2 = copy.deepcopy(s)
    object.__setattr__(forged2.layers[0], "config", {"color": object()})
    with pytest.raises(SceneError):
        validate_scene(forged2)
    with pytest.raises(SceneError):
        validate_scene("not a scene")


# ------------------------------------------------------------------ connection to the compositor
def test_loaded_scene_feeds_the_compositor_with_the_same_order_and_result():
    s = scene()
    again = scene_from_dict(json.loads(json.dumps(scene_to_dict(s))))
    st_a, st_b = s.to_stack(), again.to_stack()
    assert [l.layer_id for l in st_a.layers] == [l.layer_id for l in st_b.layers] == ["tint", "glow"]
    assert compose(st_a) == compose(st_b) == s.render() == again.render()
    out = s.render()
    assert out.led_count == 128 and out.color(0) == BLACK
    assert out.color(45) == (0, 255, 213) or out.color(45) != AQUA            # tint (additive blue 50%) is applied on LED 45
    assert s.set_enabled("tint", False).render().color(45) == AQUA            # glow is disabled too -> pure base
    swapped = s.move_layer("tint", 1).set_enabled("glow", True)
    assert compose(swapped.to_stack()) != compose(s.set_enabled("glow", True).to_stack())     # order changes the result


def test_engine_layer_conversion_uses_all_settings():
    s = scene()
    e = s.to_stack().layers[0]
    assert (e.layer_id, e.name, e.enabled, e.opacity, e.blend_mode, e.mask) == ("tint", "Layer tint", True, 0.5, BlendMode.ADDITIVE, frozenset({45, 46, 47}))
    assert s.to_stack().layers[1].enabled is False


def test_effects_never_modify_the_scene_base():
    s = scene()
    before = s.base.to_frame()
    s.render()
    assert s.base.to_frame() == before and s.base == scene().base


# ------------------------------------------------------------------ hardware independence
FORBIDDEN = ("src.protocol", "src.hid_device", "src.rgb_buffer", "src.controller", "src.recovery", "src.key_mapping", "src.live_stage",
             "hid", "PySide6", "gui", "analysis")


def _imports(py: Path):
    out = []
    for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            out.append(("." * node.level) + (node.module or ""))
    return out


@pytest.mark.parametrize("pkg", ["models", "storage"])
def test_models_and_storage_import_no_hardware_gui_or_recovery_module(pkg):
    for py in (ROOT / "src" / pkg).glob("*.py"):
        for n in _imports(py):
            assert not any(n == f or n.startswith(f + ".") for f in FORBIDDEN), (py.name, n)
            assert not n.startswith(("..protocol", "..hid", "..recovery", "..controller", "..rgb_buffer", "..key_mapping", "..live_stage")), (py.name, n)


def test_the_engine_does_not_import_models_or_storage():
    for py in (ROOT / "src" / "engine").glob("*.py"):
        for n in _imports(py):
            assert "models" not in n and "storage" not in n, (py.name, n)


def test_importing_models_and_storage_loads_no_hardware_module_at_runtime():
    code = ("import sys; sys.path.insert(0, '.'); import src.models, src.storage;"
            "bad = [m for m in sys.modules if m in ('hid', 'PySide6') or m.startswith(('src.protocol', 'src.hid_device', 'src.rgb_buffer', "
            "'src.controller', 'src.recovery', 'src.key_mapping', 'src.live_stage', 'gui', 'analysis'))]; assert not bad, bad; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr
