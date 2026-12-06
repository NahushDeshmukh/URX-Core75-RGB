"""Step 2b: scene models, effect registry, editor session and animated preview working together with the Step 2a engine.
Qt-free and offline: no HID, no packets, no timer."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src.app import (AnimationClock, BASE_LAYER, EditorError, EditorSession, PreviewController, default_scene_storage, led_positions)
from src.devices import URX_CORE75_SE_ID, get_profile
from src.engine import AnimationSettings, BlendMode, Direction, EngineError, Frame, RenderRuntime, compose, effect_info, effect_names
from src.models import (LayerModel, ModelError, SCHEMA_VERSION, SceneError, effect_info_for, new_effect_layer, new_scene, scene_from_dict,
                        scene_to_dict, supported_effect_types, validate_scene)

ROOT = Path(__file__).resolve().parent.parent
P = get_profile(URX_CORE75_SE_ID)
RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)
ANIMATED = ["gradient", "wave", "breathing", "colour_cycle"]
KEYS = ["Esc", "Q", "W", "A", "S", "D"]


def session(tmp_path):
    return EditorSession(P, default_scene_storage(tmp_path))


def scene128(**kw):
    return new_scene("S", 128, scene_id="s1", device_layout=URX_CORE75_SE_ID, **kw)


def phase(preview, layer_id="layer-1"):
    return preview.phase_clock.phases[layer_id]


def wave_session(tmp_path):
    s = session(tmp_path)
    lid = s.add_effect_layer("wave", use_selection=False)
    return s, lid


# ================================================================== scene models: all properties preserved
def full_layer(effect_type, **kw):
    base = dict(layer_id="fx", name="My effect", enabled=False, blend_mode=BlendMode.ADDITIVE, opacity=0.35,
                palette=(RED, GREEN, BLUE), speed=2.5, direction="reverse", mask=(45, 46, 99))
    base.update(kw)
    cfg = {"gradient": {"angle": 45.0}, "wave": {"angle": 90.0, "wavelength": 2.5}, "breathing": {"min_level": 0.25, "step_palette": True},
           "colour_cycle": {"spread": 1.5, "angle": 180.0}}[effect_type]
    return LayerModel(effect_type=effect_type, config=cfg, **base)


@pytest.mark.parametrize("effect_type", ANIMATED)
def test_every_layer_property_survives_json_round_trip(effect_type):
    layer = full_layer(effect_type)
    s = scene128().add_layer(layer)
    again = scene_from_dict(json.loads(json.dumps(scene_to_dict(s))))
    back = again.get_layer("fx")
    assert again == s and back == layer
    assert (back.effect_type, back.enabled, back.blend_mode, back.opacity, back.palette, back.speed, back.direction, back.mask) == \
        (effect_type, False, BlendMode.ADDITIVE, 0.35, (RED, GREEN, BLUE), 2.5, "reverse", (45, 46, 99))
    assert back.config == layer.config
    validate_scene(again)


@pytest.mark.parametrize("effect_type", ANIMATED)
def test_every_layer_property_survives_storage_save_and_load(effect_type, tmp_path):
    st = default_scene_storage(tmp_path)
    s = scene128().add_layer(full_layer(effect_type, enabled=True)).add_layer(full_layer("breathing", layer_id="b", palette=(BLUE,)))
    st.save(s)
    loaded = st.load("s1")
    assert loaded.layers == s.layers and loaded.base == s.base


@pytest.mark.parametrize("effect_type", ANIMATED)
def test_speed_direction_and_the_rest_reach_the_engine_layer_unchanged(effect_type):
    layer = full_layer(effect_type, enabled=True)
    e = layer.to_engine(128)
    assert e.speed == 2.5 and e.direction is Direction.REVERSE and e.signed_speed == -2.5          # not defaulted
    assert (e.layer_id, e.name, e.enabled, e.blend_mode, e.opacity) == ("fx", "My effect", True, BlendMode.ADDITIVE, 0.35)
    assert e.mask == frozenset({45, 46, 99})
    assert e.effect.kind == effect_type
    for k, v in layer.config.items():
        assert getattr(e.effect, k) == v                                                          # the effect got the stored settings
    if effect_info(effect_type).uses_palette:
        assert e.effect.palette == (RED, GREEN, BLUE)


def test_speed_and_direction_change_the_rendered_animation_for_the_same_scene():
    def render(speed, direction):
        l = new_effect_layer("wave", "fx", palette=(RED, GREEN, BLUE, WHITE), speed=speed, direction=direction)
        return scene128().add_layer(l).render(1.0)
    assert render(1.0, "forward") != render(2.0, "forward")
    assert render(1.0, "forward") != render(1.0, "reverse")
    assert render(0.0, "forward") == render(0.0, "reverse") == scene128().add_layer(
        new_effect_layer("wave", "fx", palette=(RED, GREEN, BLUE, WHITE), speed=0.0)).render(0.0)       # speed 0: frozen at phase 0
    assert render(1.0, "forward") == scene128().add_layer(
        new_effect_layer("wave", "fx", palette=(RED, GREEN, BLUE, WHITE), speed=1.0)).render(1.0)


# ================================================================== compatibility with existing (schema v1) scenes
V1_STATIC_SCENE = {
    "schema_version": 1, "scene_id": "old-1", "name": "Old static scene", "description": "", "created": None, "modified": None,
    "device_layout": "urx_core75_se", "metadata": {},
    "base_layer": {"led_count": 128, "default_color": "#000000", "colors": {"0": "#FF0000", "45": "#00FFAA", "46": "#FFFF00"}},
    "layers": [{"layer_id": "tint", "name": "Tint", "effect_type": "static", "enabled": True, "blend_mode": "additive", "opacity": 0.5,
                "palette": [], "speed": 1.0, "direction": "forward", "mask": [45, 46], "config": {"color": "#000040"}}]}


def test_existing_static_scene_still_loads_renders_and_reserialises_identically():
    raw = json.loads(json.dumps(V1_STATIC_SCENE))
    s = scene_from_dict(raw)
    assert SCHEMA_VERSION == 1 and s.schema_version == 1
    f = s.render(0.0)
    assert f.color(0) == RED                                                       # untouched base
    assert scene_to_dict(s) == raw                                                 # byte-for-byte the same JSON back
    # exact pixel values from the unchanged v1 arithmetic: ADDITIVE blue 0x40 at 50% on (0,255,170) and (255,255,0)
    q = 128
    mix = lambda u, b: (u * (255 - q) + b * q + 127) // 255
    assert f.color(45) == (mix(0, 0), mix(255, 255), mix(170, min(255, 170 + 64)))
    assert f.color(46) == (mix(255, 255), mix(255, 255), mix(0, 64))
    assert f.color(1) == (0, 0, 0)


def test_static_scene_gets_the_same_frame_as_the_pure_engine_would_without_animation_inputs(tmp_path):
    s = scene_from_dict(json.loads(json.dumps(V1_STATIC_SCENE)))
    pv = PreviewController(P)
    assert pv.frame(s) == s.render(0.0) == pv.frame_at(s, 123.0)                   # static: independent of time and positions
    assert not pv.has_animation(s)


def test_nothing_unknown_is_silently_discarded():
    d = json.loads(json.dumps(V1_STATIC_SCENE))
    d["layers"][0]["bonus"] = 1
    with pytest.raises(SceneError, match="unknown field"):
        scene_from_dict(d)
    d = json.loads(json.dumps(V1_STATIC_SCENE))
    d["layers"][0]["effect_type"] = "sparkle"
    with pytest.raises(SceneError, match="unsupported effect type"):
        scene_from_dict(d)
    d = json.loads(json.dumps(V1_STATIC_SCENE))
    d["layers"][0]["config"]["extra"] = 5
    with pytest.raises(SceneError):
        scene_from_dict(d)
    d = json.loads(json.dumps(V1_STATIC_SCENE))
    d["runtime"] = {"phase": 0.3}
    with pytest.raises(SceneError, match="unknown field"):
        scene_from_dict(d)
    wave = scene_to_dict(scene128().add_layer(new_effect_layer("wave", "fx")))
    wave["layers"][0]["config"]["bogus"] = 1
    with pytest.raises(SceneError, match="unknown setting"):
        scene_from_dict(wave)


def test_new_effect_scenes_stay_on_schema_version_one_and_hold_no_runtime_state():
    s = scene128().add_layer(new_effect_layer("wave", "w", speed=2.0)).add_layer(new_effect_layer("breathing", "b"))
    d = scene_to_dict(s)
    assert d["schema_version"] == 1
    text = json.dumps(d).lower()
    for word in ("phase", "clock", "timer", "elapsed", "runtime", "fps", "time_scale"):
        assert word not in text, word
    assert set(d["layers"][0]) == {"layer_id", "name", "effect_type", "enabled", "blend_mode", "opacity", "palette", "speed", "direction",
                                   "mask", "config"}                                        # same layer fields as before Step 2


# ================================================================== registry as the single source of truth
def test_registry_lists_the_engine_catalog_and_exposes_metadata():
    assert supported_effect_types() == sorted(effect_names())
    for name in effect_names():
        assert effect_info_for(name) is effect_info(name)
    with pytest.raises(ModelError):
        effect_info_for("sparkle")


@pytest.mark.parametrize("kw,needle", [
    (dict(effect_type="wave", config={"wavelength": 0.0}), "wavelength"), (dict(effect_type="wave", config={"wavelength": 99}), "wavelength"),
    (dict(effect_type="wave", config={"wavelength": "2"}), "wavelength"), (dict(effect_type="wave", config={"wavelength": True}), "wavelength"),
    (dict(effect_type="wave", config={"angle": 361}), "angle"), (dict(effect_type="wave", config={"speed": 2}), "unknown setting"),
    (dict(effect_type="gradient", config={"angle": float("nan")}), "JSON"), (dict(effect_type="breathing", config={"min_level": 1.5}), "min_level"),
    (dict(effect_type="breathing", config={"step_palette": "yes"}), "step_palette"), (dict(effect_type="colour_cycle", config={"spread": -1}), "spread"),
    (dict(effect_type="wave", palette=()), "at least 1 palette"), (dict(effect_type="gradient", palette=()), "at least 1 palette"),
    (dict(effect_type="breathing", palette=()), "at least 1 palette"), (dict(effect_type="wave", palette=("#12345",)), "palette"),
    (dict(effect_type="wave", palette=((256, 0, 0),)), "palette"), (dict(effect_type="wave", speed=-1), "speed"),
    (dict(effect_type="wave", speed=101), "speed"), (dict(effect_type="wave", direction="up"), "direction"),
    (dict(effect_type="static", config={}), "static effect config"), (dict(effect_type="static", config={"color": "red"}), "color"),
])
def test_registry_validation_rejects_bad_layers_with_clear_messages(kw, needle):
    args = dict(layer_id="fx", name="x", effect_type="wave", palette=(RED, BLUE), config={})
    args.update(kw)
    with pytest.raises(ModelError, match=needle):
        LayerModel(**args)


def test_config_is_completed_normalised_and_validated_by_the_metadata():
    l = LayerModel("fx", "x", "wave", palette=(RED, BLUE), config={"wavelength": 2})
    assert l.config == {"angle": 0.0, "wavelength": 2.0}                              # defaults filled, ints normalised
    assert LayerModel("fx", "x", "colour_cycle").config == {"spread": 0.0, "angle": 0.0} and LayerModel("fx", "x", "colour_cycle").palette == ()
    assert LayerModel("fx", "x", "static", palette=(RED,), config={"color": "#abcdef"}).palette == (RED,)      # kept, even if unused


@pytest.mark.parametrize("effect_type", sorted(effect_names()))
def test_new_effect_layer_uses_the_registry_defaults_and_builds(effect_type):
    info = effect_info(effect_type)
    layer = new_effect_layer(effect_type, "fx")
    assert layer.config == info.defaults() and layer.palette == info.default_palette and layer.name == info.display_name
    assert len(scene128().add_layer(layer).render(0.5).colors()) == 128
    over = new_effect_layer(effect_type, "fx", "Mine", palette=(BLUE, RED), speed=3)
    assert over.name == "Mine" and over.speed == 3 and over.palette == (BLUE, RED)


def test_with_effect_type_keeps_layer_settings_and_carries_valid_shared_config():
    wave = LayerModel("fx", "Gradient wave", "wave", False, "additive", 0.4, (RED, BLUE), 3.0, "reverse", (45, 46),
                      {"angle": 90.0, "wavelength": 2.0})
    g = wave.with_effect_type("gradient")
    assert (g.effect_type, g.config, g.palette, g.name) == ("gradient", {"angle": 90.0}, (RED, BLUE), "Colour gradient")   # angle carried
    assert (g.layer_id, g.enabled, g.blend_mode, g.opacity, g.speed, g.direction, g.mask) == ("fx", False, BlendMode.ADDITIVE, 0.4, 3.0, "reverse", (45, 46))
    b = wave.with_effect_type("breathing")
    assert b.config == {"min_level": 0.0, "step_palette": False} and b.palette == (RED, BLUE)
    s = wave.with_effect_type("static")
    assert s.config == {"color": "#FFFFFF"} and s.palette == (RED, BLUE)
    renamed = LayerModel("fx", "My wave", "wave", palette=(RED,)).with_effect_type("breathing")
    assert renamed.name == "My wave"                                                   # custom names are kept
    cyc = LayerModel("fx", "x", "colour_cycle").with_effect_type("wave")
    assert cyc.palette == effect_info("wave").default_palette                         # empty palette cannot drive a wave: its default is used
    with pytest.raises(ModelError):
        wave.with_effect_type("sparkle")


def test_is_animated():
    assert new_effect_layer("wave", "a").is_animated
    assert not new_effect_layer("wave", "a", enabled=False).is_animated
    assert not new_effect_layer("wave", "a", speed=0).is_animated
    assert not new_effect_layer("gradient", "a").is_animated and not new_effect_layer("static", "a").is_animated
    assert new_effect_layer("breathing", "a").is_animated and new_effect_layer("colour_cycle", "a").is_animated


# ================================================================== editor session: every edit is one undo step
def history(s):
    return len(s._undo)


def content(s):
    from dataclasses import replace
    return replace(s.scene, created=None, modified=None)


def setup_layers(s):
    s.set_selection(["Esc", "Q", "W"])
    a = s.add_effect_layer("wave")
    b = s.add_effect_layer("breathing", use_selection=False)
    return a, b


OPS = {
    "rename": lambda s, a: s.rename_layer(a, "Renamed"),
    "effect_type": lambda s, a: s.set_layer_effect_type(a, "gradient"),
    "palette": lambda s, a: s.set_layer_palette(a, [BLUE, GREEN]),
    "speed": lambda s, a: s.set_layer_speed(a, 2.5),
    "direction": lambda s, a: s.set_layer_direction(a, "reverse"),
    "param": lambda s, a: s.set_layer_param(a, "wavelength", 3.0),
    "config_many": lambda s, a: s.set_layer_config(a, {"wavelength": 3.0, "angle": 90.0}),
    "mask": lambda s, a: s.set_layer_mask(a, ["A", "S"]),
    "mask_selection": lambda s, a: (s.set_selection(["D", "F"]), s.set_layer_mask_from_selection(a)),
    "clear_mask": lambda s, a: s.clear_layer_mask(a),
    "blend": lambda s, a: s.set_layer_blend_mode(a, "multiply"),
    "opacity": lambda s, a: s.set_layer_opacity(a, 0.4),
    "disable": lambda s, a: s.set_layer_enabled(a, False),
    "reorder": lambda s, a: s.move_layer(a, +1),
    "duplicate": lambda s, a: s.duplicate_layer(a),
    "remove": lambda s, a: s.remove_layer(a),
}


@pytest.mark.parametrize("name", sorted(OPS))
def test_every_effect_edit_is_exactly_one_undo_and_redo_step(tmp_path, name):
    s = session(tmp_path)
    a, _ = setup_layers(s)
    before, h = content(s), history(s)
    OPS[name](s, a)
    assert history(s) == h + 1, name                                                   # one entry, not zero, not two
    after = content(s)
    assert after != before
    assert s.undo() and content(s) == before and history(s) == h                      # exact restore
    assert s.redo() and content(s) == after


def test_add_effect_layer_is_one_undo_step_masked_by_selection_and_selected(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A", "S", "Q"])
    h = history(s)
    lid = s.add_effect_layer("gradient")
    layer = s.scene.get_layer(lid)
    assert history(s) == h + 1 and s.selected_layer == lid and s.undo_label == "Add effect layer"
    assert layer.mask == tuple(sorted(P.led_for_key(k) for k in ("A", "S", "Q"))) and layer.palette == effect_info("gradient").default_palette
    s.undo()
    assert s.scene.layers == () and s.selected_layer == BASE_LAYER                    # selection falls back safely
    s.redo()
    assert s.scene.get_layer(lid) == layer
    second = s.add_effect_layer("wave", use_selection=False)
    assert s.scene.get_layer(second).mask is None


@pytest.mark.parametrize("op,needle", [
    (lambda s, a: s.set_layer_speed(a, -1), "speed"), (lambda s, a: s.set_layer_speed(a, "fast"), "speed"),
    (lambda s, a: s.set_layer_direction(a, "up"), "direction"), (lambda s, a: s.set_layer_param(a, "nonsense", 1), "unknown setting"),
    (lambda s, a: s.set_layer_param(a, "wavelength", 50), "wavelength"), (lambda s, a: s.set_layer_param(a, "angle", "left"), "angle"),
    (lambda s, a: s.set_layer_config(a, {"wavelength": 2.0, "angle": 999}), "angle"), (lambda s, a: s.set_layer_palette(a, []), "palette"),
    (lambda s, a: s.set_layer_palette(a, ["red"]), "palette"), (lambda s, a: s.set_layer_palette(a, 5), ""),
    (lambda s, a: s.set_layer_effect_type(a, "sparkle"), "unsupported effect type"), (lambda s, a: s.set_layer_mask(a, []), "empty mask"),
    (lambda s, a: s.set_layer_mask(a, ["Esc", "Tab"]), "no RGB mapping"), (lambda s, a: s.set_layer_mask(a, ["nope"]), ""),
    (lambda s, a: s.set_layer_opacity(a, 2), "opacity"), (lambda s, a: s.set_layer_blend_mode(a, "darken"), ""),
    (lambda s, a: s.rename_layer(a, ""), "name"), (lambda s, a: s.set_layer_speed("ghost", 1.0), "no layer"),
    (lambda s, a: s.add_effect_layer("sparkle"), "unsupported effect type"),
    (lambda s, a: s.add_effect_layer("wave", palette=()), "palette"), (lambda s, a: s.add_effect_layer("wave", bogus=1), ""),
])
def test_invalid_effect_edits_raise_editor_error_and_change_nothing(tmp_path, op, needle):
    s = session(tmp_path)
    a, _ = setup_layers(s)
    s.set_selection([])
    before, h, sel = content(s), history(s), s.selected_layer
    with pytest.raises((EditorError, ValueError), match=needle or None):
        op(s, a)
    assert content(s) == before and history(s) == h and s.selected_layer == sel and not s._redo


def test_edits_that_change_nothing_create_no_history(tmp_path):
    s = session(tmp_path)
    a, _ = setup_layers(s)
    s.set_layer_speed(a, 3.0)
    h = history(s)
    s.set_layer_speed(a, 3.0)
    s.set_layer_param(a, "angle", 0.0)
    s.set_layer_direction(a, "forward")
    s.set_layer_config(a, {})
    assert history(s) == h


def test_set_layer_param_and_config_only_touch_the_named_settings(tmp_path):
    s, a = wave_session(tmp_path)
    s.set_layer_palette(a, [RED, BLUE])
    s.set_layer_config(a, {"wavelength": 4.0})
    l = s.scene.get_layer(a)
    assert l.config == {"angle": 0.0, "wavelength": 4.0} and l.palette == (RED, BLUE)
    s.set_layer_param(a, "angle", 45)
    assert s.scene.get_layer(a).config == {"angle": 45.0, "wavelength": 4.0} and s.undo_label == "Change angle"


def test_change_effect_type_keeps_the_rest_of_the_layer(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A", "S"])
    a = s.add_effect_layer("wave", speed=2.0, direction="reverse", blend_mode="screen", opacity=0.7)
    s.set_layer_param(a, "angle", 30.0)
    s.set_layer_effect_type(a, "gradient")
    l = s.scene.get_layer(a)
    assert l.effect_type == "gradient" and l.config == {"angle": 30.0} and l.name == "Colour gradient"
    assert (l.speed, l.direction, l.blend_mode, l.opacity, l.mask) == (2.0, "reverse", BlendMode.SCREEN, 0.7, (P.led_for_key("A"), P.led_for_key("S")))
    assert s.scene.get_layer(a).layer_id == a
    s.undo()
    assert s.scene.get_layer(a).effect_type == "wave"


def test_masks_use_only_mapped_keys_and_read_back_as_keys(tmp_path):
    s, a = wave_session(tmp_path)
    s.set_layer_mask(a, ["S", "A", "a"])                                               # duplicates / case are normalised
    assert s.scene.get_layer(a).mask == (45, 46) and s.layer_mask_keys(a) == ("A", "S")
    s.set_selection(["Q", "Tab", "Esc"])                                               # Tab has no mapping: ignored for the mask
    s.set_layer_mask_from_selection(a)
    assert set(s.layer_mask_keys(a)) == {"Q", "Esc"}
    s.set_selection(["Tab"])
    with pytest.raises(EditorError, match="select at least one"):
        s.set_layer_mask_from_selection(a)
    s.clear_layer_mask(a)
    assert s.layer_mask_keys(a) is None and s.scene.get_layer(a).mask is None


def test_duplicate_layer_copies_everything_next_to_the_original_with_a_new_id(tmp_path):
    s = session(tmp_path)
    a, b = setup_layers(s)
    s.set_layer_speed(a, 1.5)
    c = s.duplicate_layer(a)
    ids = [l.layer_id for l in s.scene.layers]
    assert ids == [a, c, b] and s.selected_layer == c and c != a
    from dataclasses import replace
    assert replace(s.scene.get_layer(c), layer_id=a, name=s.scene.get_layer(a).name) == s.scene.get_layer(a)
    assert s.scene.get_layer(c).name.endswith(" copy")


def test_layer_ordering_changes_the_composite_and_is_undoable(tmp_path):
    s = session(tmp_path)
    a = s.add_effect_layer("static", use_selection=False, palette=(), config={"color": "#FF0000"}, blend_mode="replace")
    b = s.add_effect_layer("static", use_selection=False, palette=(), config={"color": "#0000FF"}, blend_mode="replace")
    pv = PreviewController(P)
    assert pv.key_colors(s.scene)["A"] == BLUE
    s.move_layer(a, +1)
    assert [l.layer_id for l in s.scene.layers] == [b, a] and pv.key_colors(s.scene)["A"] == RED
    s.undo()
    assert pv.key_colors(s.scene)["A"] == BLUE


def test_base_colour_edits_do_not_touch_or_rebuild_effect_layers(tmp_path):
    s = session(tmp_path)
    a, b = setup_layers(s)
    layers = s.scene.layers
    s.set_selection(["A"])
    s.apply_color(GREEN)
    assert s.scene.layers is layers or all(x is y for x, y in zip(s.scene.layers, layers))      # the very same layer objects
    assert s.scene.base.color(P.led_for_key("A")) == GREEN
    s.undo()
    assert s.scene.layers == layers


# ================================================================== acceptance criteria (application level, no Qt)
def test_acceptance_flow_without_a_keyboard(tmp_path):
    s = session(tmp_path)
    pv = PreviewController(P)
    # 1. individual base colours
    s.set_selection(["A"]); s.apply_color((0, 255, 170))
    s.set_selection(["S"]); s.apply_color((255, 255, 0))
    base_only = dict(PreviewController(P, mode="base").key_colors(s.scene))
    assert base_only["A"] == (0, 255, 170) and base_only["S"] == (255, 255, 0)
    # 2. animated gradient without destroying them
    s.clear_selection()
    g = s.add_effect_layer("gradient", blend_mode="alpha", opacity=0.5)
    assert s.scene.base.color(P.led_for_key("A")) == (0, 255, 170) and s.scene.base.color(P.led_for_key("S")) == (255, 255, 0)
    assert PreviewController(P, mode="base").key_colors(s.scene) == base_only
    # 3. a second effect while the first runs
    pv.tick(s.scene, 0.1); pv.tick(s.scene, 0.1)
    w = s.add_effect_layer("wave", opacity=0.5)
    pv.tick(s.scene, 0.1)
    assert phase(pv, g) > phase(pv, w) > 0
    both = pv.key_colors(s.scene)
    # 4. each effect independently
    s.set_layer_enabled(g, False)
    only_wave = pv.key_colors(s.scene)
    s.set_layer_enabled(g, True); s.set_layer_enabled(w, False)
    only_grad = pv.key_colors(s.scene)
    assert len({tuple(sorted(both.items())), tuple(sorted(only_wave.items())), tuple(sorted(only_grad.items()))}) == 3
    # 5. base colour change while effects stay configured
    layers = s.scene.layers
    s.set_selection(["D"]); s.apply_color(BLUE)
    assert s.scene.layers == layers
    # 6. re-enable without rebuilding
    s.set_layer_enabled(w, True)
    assert s.scene.get_layer(w) == layers[1].changed(enabled=True)
    # 7. save and load the entire scene
    s.rename("Full scene"); saved = s.save()
    s2 = session(tmp_path); s2.load_scene(saved.scene_id)
    assert s2.scene.layers == s.scene.layers and s2.scene.base == s.scene.base
    assert PreviewController(P).frame_at(s2.scene, 1.7) == PreviewController(P).frame_at(s.scene, 1.7)
    # 8. undo/redo of effect configuration
    s.set_layer_speed(g, 4.0); s.set_layer_palette(w, [BLUE, RED])
    now = content(s)
    s.undo(); s.undo()
    assert s.scene.get_layer(g).speed == 1.0 and s.scene.get_layer(w).palette != (BLUE, RED)
    s.redo(); s.redo()
    assert content(s) == now


# ================================================================== runtime phase: continuity and separation from the scene
def test_phase_survives_every_non_timing_edit_and_speed_direction_only_change_the_rate(tmp_path):
    s, a = wave_session(tmp_path)
    pv = PreviewController(P)
    for _ in range(10):
        pv.tick(s.scene, 0.1)                                                          # 1 s at speed 1 -> 0.25 cycle
    p0 = phase(pv, a)
    assert p0 == pytest.approx(0.25)
    edits = [lambda: s.set_layer_palette(a, [BLUE, GREEN]), lambda: s.set_layer_opacity(a, 0.3), lambda: s.set_layer_blend_mode(a, "screen"),
             lambda: s.set_layer_mask(a, ["A", "S"]), lambda: s.set_layer_param(a, "wavelength", 3.0), lambda: s.rename_layer(a, "x"),
             lambda: s.set_layer_effect_type(a, "colour_cycle"), lambda: s.clear_layer_mask(a), lambda: s.set_layer_enabled(a, False),
             lambda: s.set_layer_enabled(a, True), lambda: s.move_layer(a, +1)]
    for edit in edits:
        edit()
        pv.tick(s.scene, 0.0)
        assert phase(pv, a) == p0                                                      # not restarted, not jumped
        assert pv.key_colors(s.scene) is not None
    s.set_layer_speed(a, 2.0)
    assert phase(pv, a) == p0
    pv.tick(s.scene, 0.2)                                                              # 0.2 s * 2 / 4 s = 0.1 cycle
    assert phase(pv, a) == pytest.approx(p0 + 0.1)
    p1 = phase(pv, a)
    s.set_layer_direction(a, "reverse")
    assert phase(pv, a) == p1
    pv.tick(s.scene, 0.2)
    assert phase(pv, a) == pytest.approx(p1 - 0.1)


def test_undo_and_redo_do_not_restart_the_animation(tmp_path):
    s, a = wave_session(tmp_path)
    pv = PreviewController(P)
    pv.tick(s.scene, 0.2); pv.tick(s.scene, 0.2)
    s.set_layer_speed(a, 3.0); s.set_layer_param(a, "wavelength", 2.0)
    p = phase(pv, a)
    s.undo(); s.undo(); s.redo()
    pv.tick(s.scene, 0.0)
    assert phase(pv, a) == p


def test_disabled_layer_timing_policy(tmp_path):
    for policy, expect_advance in (("run", True), ("freeze", False)):
        s, a = wave_session(tmp_path)
        pv = PreviewController(P, disabled_policy=policy)
        pv.tick(s.scene, 0.2)
        p = phase(pv, a)
        s.set_layer_enabled(a, False)
        pv.tick(s.scene, 0.2); pv.tick(s.scene, 0.2)
        assert (phase(pv, a) > p) is expect_advance
        q = phase(pv, a)
        s.set_layer_enabled(a, True)
        pv.tick(s.scene, 0.0)
        assert phase(pv, a) == q > 0                                                  # re-enabling never restarts


def test_new_and_loaded_scenes_start_at_phase_zero_ordinary_edits_do_not(tmp_path):
    s, a = wave_session(tmp_path)
    pv = PreviewController(P)
    pv.attach(s)
    pv.tick(s.scene, 0.2)
    assert phase(pv, a) > 0 and pv.time > 0
    s.set_layer_speed(a, 2.0); s.undo(); s.redo()
    assert phase(pv, a) > 0                                                            # edits, undo and redo keep it
    s.rename("Named"); saved = s.save()
    assert phase(pv, a) > 0                                                            # saving keeps it
    s.new_scene()
    assert dict(pv.phase_clock.phases) == {} and pv.time == 0.0
    s.load_scene(saved.scene_id)
    assert dict(pv.phase_clock.phases) == {}                                           # loaded: documented start at phase 0
    assert pv.frame(s.scene) == pv.frame_at(s.scene, 0.0)                              # and it renders as time 0
    pv.tick(s.scene, 0.4)
    assert phase(pv, a) == pytest.approx(0.25 * 2.0 / 4.0)                         # capped step 0.25 s, speed 2
    s.load_scene(saved.scene_id)                                                       # even the same layer id restarts on load
    assert dict(pv.phase_clock.phases) == {}


def test_saved_scene_json_never_contains_the_runtime_state(tmp_path):
    s, a = wave_session(tmp_path)
    pv = PreviewController(P)
    for _ in range(5):
        pv.tick(s.scene, 0.2)
    s.rename("Plain scene")
    saved = s.save()
    text = s.storage.path_for(saved.scene_id).read_text(encoding="utf-8")
    for word in ("phase", "clock", "elapsed", "runtime", "time_scale", "fps"):
        assert word not in text.lower(), word
    d = json.loads(text)
    assert set(d) <= {"schema_version", "scene_id", "name", "description", "created", "modified", "device_layout", "metadata", "base_layer", "layers"}
    reloaded = session(tmp_path); reloaded.load_scene(saved.scene_id)
    assert reloaded.scene.layers == s.scene.layers


# ================================================================== animated preview
def test_preview_renders_animated_scenes_at_different_times_deterministically(tmp_path):
    s = session(tmp_path)
    for t in ("wave", "breathing", "colour_cycle", "gradient"):
        s.add_effect_layer(t, use_selection=False, opacity=0.8)
    pv = PreviewController(P)
    f0, f1 = pv.frame_at(s.scene, 0.0), pv.frame_at(s.scene, 1.0)
    assert f0 != f1 and pv.frame_at(s.scene, 1.0) == f1
    assert pv.key_colors_at(s.scene, 1.0) == P.key_colors_from_frame(f1)
    pv2 = PreviewController(P)
    assert pv2.frame_at(s.scene, 1.0) == f1                                            # independent of the live clock
    pv.tick(s.scene, 0.2)
    assert pv.frame_at(s.scene, 1.0) == f1                                             # the live clock does not influence frame_at


def test_each_animated_effect_changes_over_time_and_wave_repeats_after_one_period(tmp_path):
    for name in ANIMATED:
        s = session(tmp_path)
        s.add_effect_layer(name, use_selection=False, speed=1.0)
        pv = PreviewController(P)
        moves = name != "gradient"
        assert (pv.frame_at(s.scene, 0.0) != pv.frame_at(s.scene, 1.0)) is moves, name
        if name in ("wave", "colour_cycle", "breathing"):
            a, b = pv.frame_at(s.scene, 0.5), pv.frame_at(s.scene, 4.5)               # one base period apart
            assert [abs(x - y) for x, y in zip(a.data, b.data)] <= [1] * len(a.data), name


def test_live_preview_matches_the_analytic_render_when_nothing_is_edited(tmp_path):
    s = session(tmp_path)
    s.add_effect_layer("wave", use_selection=False, speed=1.5)
    s.add_effect_layer("breathing", use_selection=False, speed=0.75, opacity=0.6)
    pv = PreviewController(P)
    for _ in range(20):
        pv.tick(s.scene, 0.05)                                                         # 1 s of animation
    live, analytic = pv.frame(s.scene), pv.frame_at(s.scene, 1.0)
    assert all(abs(x - y) <= 1 for x, y in zip(live.data, analytic.data))
    assert pv.time == pytest.approx(1.0)


def test_tick_pause_play_reset_speed_and_stall_protection(tmp_path):
    s, a = wave_session(tmp_path)
    pv = PreviewController(P)
    assert pv.playing and pv.tick(s.scene, 0.1) is True
    pv.pause()
    p = phase(pv, a)
    assert pv.tick(s.scene, 1.0) is False and phase(pv, a) == p and pv.time == pytest.approx(0.1)
    pv.play()
    pv.time_scale = 2.0
    pv.tick(s.scene, 0.1)
    assert phase(pv, a) == pytest.approx(p + 0.2 / 4.0)                                # preview speed doubles the elapsed time
    q = phase(pv, a)
    pv.time_scale = 1.0
    pv.tick(s.scene, 60.0)                                                             # a stalled GUI: capped to max_step_s
    assert phase(pv, a) == pytest.approx(q + 0.25 / 4.0)
    pv.reset()
    assert dict(pv.phase_clock.phases) == {} and pv.time == 0.0 and pv.playing and pv.time_scale == 1.0
    assert pv.toggle() is False and pv.toggle() is True


def test_tick_reports_whether_a_repaint_is_needed(tmp_path):
    s = session(tmp_path)
    pv = PreviewController(P)
    assert pv.tick(s.scene, 0.1) is False                                              # no layers
    s.add_effect_layer("gradient", use_selection=False)
    assert pv.tick(s.scene, 0.1) is False and not pv.has_animation(s.scene)            # static gradient: nothing moves
    w = s.add_effect_layer("wave", use_selection=False)
    assert pv.tick(s.scene, 0.1) is True and pv.has_animation(s.scene)
    s.set_layer_speed(w, 0)
    assert pv.tick(s.scene, 0.1) is False                                              # speed 0: frozen
    s.set_layer_speed(w, 1.0); s.set_layer_enabled(w, False)
    assert pv.tick(s.scene, 0.1) is False
    s.set_layer_enabled(w, True)
    pv.mode = "base"
    assert pv.tick(s.scene, 0.1) is False                                              # base-only view shows no animation
    with pytest.raises(ValueError):
        pv.mode = "nonsense"


def test_base_only_mode_shows_the_base_independently_of_effects(tmp_path):
    s = session(tmp_path)
    s.set_selection(["A"]); s.apply_color((1, 2, 3))
    s.add_effect_layer("colour_cycle", use_selection=False, blend_mode="replace")
    pv = PreviewController(P, mode="base")
    assert pv.key_colors(s.scene)["A"] == (1, 2, 3) == pv.key_colors_at(s.scene, 3.3)["A"]
    pv.mode = "composite"
    assert pv.key_colors(s.scene)["A"] != (1, 2, 3)


def test_only_mapped_keys_get_a_colour_and_unmapped_keys_stay_distinct(tmp_path):
    s = session(tmp_path)
    s.add_effect_layer("wave", use_selection=False, blend_mode="replace")
    colours = PreviewController(P).key_colors_at(s.scene, 0.5)
    mapped = {m.key_id for m in P.mappings}
    assert set(colours) == mapped and len(mapped) == 16
    assert not any(k.key_id in colours for k in P.layout.keys if k.key_id not in mapped)       # unmapped keys: no generated colour at all
    assert len({colours[k] for k in mapped}) > 4                                               # the wave really spans the mapped keys
    leds = {m.led_index for m in P.mappings}
    frame = PreviewController(P).frame_at(s.scene, 0.5)
    for led in range(P.led_count):
        if led not in leds:
            assert frame.color(led) == (0, 0, 0)                                              # unmapped LEDs were not painted by the spatial wave


def test_led_positions_come_only_from_mapped_keys_and_never_decide_the_mapping():
    pos = led_positions(P)
    assert len(pos) == P.led_count == 128
    mapped = {m.led_index: m for m in P.mappings}
    assert {i for i, p in enumerate(pos) if p is not None} == set(mapped)
    for i, m in mapped.items():
        x, y = pos[i]
        assert 0 <= x <= 1 and 0 <= y <= 1
        assert P.led_for_key(m.key_id) == m.led_index == m.buffer_offset // 3            # the mapping, not the position, owns the LED
    assert pos[P.led_for_key("Esc")][0] < pos[P.led_for_key("Q")][0] < pos[P.led_for_key("Enter")][0]
    assert pos[P.led_for_key("Q")][1] < pos[P.led_for_key("A")][1]                         # Q's row is above A's row (y points down)


def test_animation_settings_are_configurable_on_the_preview(tmp_path):
    s, a = wave_session(tmp_path)
    fast = PreviewController(P, settings=AnimationSettings(base_period_s=2.0))
    slow = PreviewController(P)
    fast.tick(s.scene, 0.2); slow.tick(s.scene, 0.2)
    assert phase(fast, a) == pytest.approx(2 * phase(slow, a))


def test_animation_clock_validation_and_behaviour():
    c = AnimationClock()
    assert c.playing and c.time_scale == 1.0 and c.step(0.1) == pytest.approx(0.1)
    c.time_scale = 4
    assert c.step(0.1) == pytest.approx(0.4) and c.step(10) == pytest.approx(0.25 * 4)
    c.pause()
    assert c.step(0.1) == 0.0
    for bad in (0, 0.01, 17, float("nan"), "1", None):
        with pytest.raises(ValueError):
            c.time_scale = bad
    for bad in (-1, float("inf"), float("nan"), "x", None):
        with pytest.raises(ValueError):
            c.step(bad)
    with pytest.raises(ValueError):
        AnimationClock(max_step_s=0)


# ================================================================== hardware / GUI independence
LAYER_DIRS = ("src/engine", "src/models", "src/storage", "src/app", "src/devices")
FORBIDDEN_PREFIXES = ("hid", "PySide6", "src.hid_device", "src.rgb_buffer", "src.controller", "src.recovery", "src.live_stage", "gui",
                      "analysis", "src.hid_enumerate", "src.run_phase3a", "src.dry_run")


def _imports(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.module or ""


def test_application_models_and_engine_sources_import_no_hardware_or_gui_module():
    for d in LAYER_DIRS:
        for py in (ROOT / d).glob("*.py"):
            for name in _imports(py):
                assert not any(name == f or name.startswith(f + ".") for f in FORBIDDEN_PREFIXES), (py.name, name)


def test_whole_animated_workflow_runs_with_hid_and_qt_blocked(tmp_path):
    code = f"""
import sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name in ('hid', 'PySide6') or name.startswith(('PySide6.', 'src.hid_device', 'src.recovery', 'src.controller', 'src.live_stage', 'gui')):
            raise ImportError('blocked: ' + name)
sys.meta_path.insert(0, Block())
sys.path.insert(0, '.')
from src.app import EditorSession, PreviewController, default_scene_storage
from src.devices import get_profile, URX_CORE75_SE_ID
P = get_profile(URX_CORE75_SE_ID)
s = EditorSession(P, default_scene_storage(r'{tmp_path}'))
pv = PreviewController(P); pv.attach(s)
for t in ('gradient', 'wave', 'breathing', 'colour_cycle'):
    s.add_effect_layer(t, use_selection=False)
for _ in range(5): pv.tick(s.scene, 0.05)
assert len(pv.key_colors(s.scene)) == 16
s.rename('x'); s.save()
bad = [m for m in sys.modules if m in ('hid', 'PySide6') or m.startswith(('src.hid_device', 'src.recovery', 'src.controller', 'src.live_stage', 'gui'))]
assert not bad, bad
print('ok')
"""
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr


def test_engine_still_imports_neither_models_nor_app_nor_devices():
    for py in (ROOT / "src" / "engine").glob("*.py"):
        for name in _imports(py):
            assert not name.startswith(("src.models", "src.app", "src.devices", "src.storage")), (py.name, name)
