"""Engine foundation: frame, blend modes, layers, compositor. No keyboard, no GUI, no hardware modules."""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

from src.engine import (BaseLayer, BlendMode, Effect, EffectLayer, EngineError, Frame, LayerStack, StaticColor,
                        blend_pixel, compose, quantise_opacity)

ROOT = Path(__file__).resolve().parent.parent
RED, GREEN, BLUE, YELLOW, AQUA, BLACK, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (0, 255, 170), (0, 0, 0), (255, 255, 255)


def base4():
    return BaseLayer(Frame.from_colors([RED, GREEN, BLUE, AQUA]))


def layer(i="L1", color=BLUE, **kw):
    return EffectLayer(i, i, StaticColor(color), **kw)


class Ramp(Effect):                      # a time-dependent test effect: proves t is passed through deterministically
    def render(self, t, led_count):
        v = int(t * 10) % 256
        return Frame.filled(led_count, (v, v, v))


# ------------------------------------------------------------------ Frame
def test_frame_basics_and_validation():
    f = Frame.from_colors([RED, GREEN])
    assert f.led_count == 2 and f.color(1) == GREEN and f.to_bytes() == bytes([255, 0, 0, 0, 255, 0])
    assert Frame.black(3).colors() == [BLACK] * 3 and Frame.filled(2, WHITE).data == b"\xff" * 6
    for bad in (b"", b"\x00\x00", "abc", bytearray(3)):
        with pytest.raises(EngineError):
            Frame(bad)
    for bad in ((256, 0, 0), (-1, 0, 0), (1, 2), (1.0, 2, 3), (True, 0, 0), "abc", None):
        with pytest.raises(EngineError):
            Frame.filled(1, bad)
    with pytest.raises(EngineError):
        f.color(2)
    with pytest.raises(EngineError):
        Frame.filled(0, RED)


def test_frame_is_immutable_and_updates_return_new_frames():
    f = Frame.from_colors([RED, GREEN, BLUE])
    g = f.with_color(1, YELLOW)
    assert f.color(1) == GREEN and g.color(1) == YELLOW and g.color(0) == RED and g.color(2) == BLUE
    assert f.changed_leds(g) == [1]
    h = f.with_colors({0: BLACK, 2: WHITE})
    assert h.colors() == [BLACK, GREEN, WHITE] and f.colors() == [RED, GREEN, BLUE]
    with pytest.raises(Exception):
        f.data = b"x" * 3                                              # frozen dataclass


# ------------------------------------------------------------------ blend modes (exact integer results)
@pytest.mark.parametrize("mode,under,src,q,expected", [
    (BlendMode.REPLACE, (10, 20, 30), (200, 100, 50), 0, (200, 100, 50)),            # opacity ignored
    (BlendMode.REPLACE, (10, 20, 30), (200, 100, 50), 255, (200, 100, 50)),
    (BlendMode.ALPHA, (10, 20, 30), (200, 100, 50), 255, (200, 100, 50)),
    (BlendMode.ALPHA, (10, 20, 30), (200, 100, 50), 0, (10, 20, 30)),
    (BlendMode.ALPHA, (0, 0, 0), (255, 255, 255), 128, (128, 128, 128)),             # (0*127+255*128+127)//255
    (BlendMode.ADDITIVE, (200, 100, 0), (100, 100, 100), 255, (255, 200, 100)),      # clamped at 255
    (BlendMode.ADDITIVE, (200, 100, 0), (100, 100, 100), 0, (200, 100, 0)),
    (BlendMode.MULTIPLY, (255, 128, 0), (128, 128, 128), 255, (128, 64, 0)),
    (BlendMode.MULTIPLY, (255, 255, 255), (12, 34, 56), 255, (12, 34, 56)),          # white is the multiply identity
    (BlendMode.SCREEN, (0, 0, 0), (12, 34, 56), 255, (12, 34, 56)),                  # black is the screen identity
    (BlendMode.SCREEN, (255, 0, 128), (0, 255, 128), 255, (255, 255, 192)),
    (BlendMode.SCREEN, (255, 0, 128), (0, 255, 128), 0, (255, 0, 128)),
])
def test_blend_pixel_exact(mode, under, src, q, expected):
    assert blend_pixel(mode, under, src, q) == expected


def test_blend_results_stay_in_range_for_every_mode_and_corner():
    vals = (0, 1, 127, 128, 254, 255)
    for mode in BlendMode:
        for u in vals:
            for s in vals:
                for q in (0, 1, 128, 254, 255):
                    r = blend_pixel(mode, (u, u, u), (s, s, s), q)
                    assert all(0 <= c <= 255 for c in r) and r[0] == r[1] == r[2]


def test_opacity_quantisation_and_validation():
    assert [quantise_opacity(x) for x in (0, 0.0, 0.5, 1, 1.0)] == [0, 0, 128, 255, 255]
    for bad in (-0.1, 1.1, float("nan"), True, "1", None):
        with pytest.raises(EngineError):
            quantise_opacity(bad)
    with pytest.raises(EngineError):
        layer(opacity=2.0)


# ------------------------------------------------------------------ layer representation
def test_base_layer_and_effect_layers_are_separate_immutable_objects():
    st = LayerStack(base4(), (layer("a", BLUE, opacity=0.5, blend_mode=BlendMode.ADDITIVE, mask={0, 1}), layer("b", YELLOW)))
    assert [l.layer_id for l in st.layers] == ["a", "b"] and st.led_count == 4
    a = st.get("a")
    assert a.blend_mode is BlendMode.ADDITIVE and a.mask == frozenset({0, 1}) and a.opacity == 0.5 and a.enabled
    with pytest.raises(Exception):
        a.opacity = 1.0
    with pytest.raises(EngineError):
        LayerStack(base4(), (layer("x"), layer("x")))                  # unique ids
    with pytest.raises(EngineError):
        layer("")
    with pytest.raises(EngineError):
        EffectLayer("z", "z", object())                                # not an Effect
    with pytest.raises(EngineError):
        layer(mask={-1})
    with pytest.raises(EngineError):
        st.get("nope")
    with pytest.raises(EngineError):
        a.changed(layer_id="other")


# ------------------------------------------------------------------ compositor
def test_no_layers_returns_the_base_frame():
    st = LayerStack(base4())
    assert compose(st) == st.base.frame


def test_requirement_3_disabling_an_effect_restores_the_exact_base_appearance():
    st = LayerStack(base4(), (layer("fx", WHITE, blend_mode=BlendMode.REPLACE),))
    on = compose(st)
    assert on != st.base.frame and on.colors() == [WHITE] * 4
    off = st.set_enabled("fx", False)
    assert compose(off) == st.base.frame                               # identical base appearance
    assert off.get("fx").effect == StaticColor(WHITE) and off.get("fx").blend_mode is BlendMode.REPLACE    # settings kept
    assert compose(off.set_enabled("fx", True)) == on                  # and it comes back exactly
    assert not hasattr(st.get("fx"), "visible") and not hasattr(st, "set_visible")      # ONE flag only (decision 2026-12-05)


def test_requirement_4_changing_a_base_colour_keeps_effect_configuration():
    st = LayerStack(base4(), (layer("a", BLUE, opacity=0.25, blend_mode=BlendMode.SCREEN, mask={1, 2}), layer("b", RED)))
    before = st.layers
    st2 = st.with_base_color(0, YELLOW)
    assert st2.layers == before and all(x is y for x, y in zip(st2.layers, before))   # untouched objects
    assert st2.base.frame.color(0) == YELLOW and st.base.frame.color(0) == RED          # original stack unchanged too
    only_a = LayerStack(base4(), (layer("a", BLUE, mask={1, 2}),))
    assert compose(only_a.with_base_color(0, YELLOW)).changed_leds(compose(only_a)) == [0]


def test_requirement_2_effects_never_modify_the_base_layer():
    st = LayerStack(base4(), (layer("a", WHITE, blend_mode=BlendMode.REPLACE),))
    snapshot = st.base.frame.data
    compose(st)
    assert st.base.frame.data == snapshot and st.base.frame.colors() == [RED, GREEN, BLUE, AQUA]


def test_base_layer_always_exists_and_cannot_be_disabled():
    with pytest.raises(TypeError):
        BaseLayer(Frame.filled(2, RED), enabled=False)                 # no flag on the base layer
    with pytest.raises(TypeError):
        LayerStack()                                                   # a stack cannot exist without a base
    assert not hasattr(BaseLayer(Frame.filled(1, RED)), "enabled")
    assert compose(LayerStack(BaseLayer(Frame.filled(2, RED)))).colors() == [RED] * 2


def test_replace_ignores_opacity_and_alpha_is_the_partial_transparency_mode():
    base = BaseLayer(Frame.filled(1, (0, 0, 0)))
    rep = compose(LayerStack(base, (layer("r", WHITE, opacity=0.1, blend_mode=BlendMode.REPLACE),)))
    alp = compose(LayerStack(base, (layer("a", WHITE, opacity=0.1, blend_mode=BlendMode.ALPHA),)))
    assert rep.color(0) == WHITE and alp.color(0) == (26, 26, 26)


def test_mask_limits_which_leds_a_layer_touches():
    st = LayerStack(base4(), (layer("m", WHITE, blend_mode=BlendMode.REPLACE, mask={1, 3}),))
    assert compose(st).colors() == [RED, WHITE, BLUE, WHITE]
    assert compose(LayerStack(base4(), (layer("e", WHITE, blend_mode=BlendMode.REPLACE, mask=set()),))) == base4().frame
    with pytest.raises(EngineError):
        compose(LayerStack(base4(), (layer("big", WHITE, mask={4}),)))


def test_requirement_5_order_is_deterministic_and_matters():
    a = layer("a", RED, blend_mode=BlendMode.REPLACE)
    b = layer("b", BLUE, opacity=0.5, blend_mode=BlendMode.ALPHA)
    base = BaseLayer(Frame.filled(1, BLACK))
    ab = compose(LayerStack(base, (a, b)))                             # blue 50% over red
    ba = compose(LayerStack(base, (b, a)))                             # red replaces everything
    assert ab.colors() == [(127, 0, 128)] and ba.colors() == [RED] and ab != ba
    assert compose(LayerStack(base, (a, b))) == ab                     # repeatable
    moved = LayerStack(base, (a, b)).move_layer("b", 0)
    assert [l.layer_id for l in moved.layers] == ["b", "a"] and compose(moved) == ba


def test_blend_modes_through_the_compositor():
    base = BaseLayer(Frame.filled(1, (200, 100, 0)))
    def go(mode, c=(100, 100, 100), o=1.0):
        return compose(LayerStack(base, (layer("x", c, blend_mode=mode, opacity=o),))).color(0)
    assert go(BlendMode.REPLACE, o=0.0) == (100, 100, 100)
    assert go(BlendMode.ALPHA, o=0.0) == (200, 100, 0)
    assert go(BlendMode.ADDITIVE) == (255, 200, 100)
    assert go(BlendMode.MULTIPLY) == (78, 39, 0)
    assert go(BlendMode.SCREEN) == (222, 161, 100)


def test_multiple_layers_stack_and_edit_operations_return_new_stacks():
    st = LayerStack(base4())
    st1 = st.add_layer(layer("a")).add_layer(layer("b")).add_layer(layer("c"), index=0)
    assert [l.layer_id for l in st1.layers] == ["c", "a", "b"] and st.layers == ()
    st2 = st1.remove_layer("a").update_layer("b", opacity=0.3, name="Bee")
    assert [l.layer_id for l in st2.layers] == ["c", "b"] and st2.get("b").opacity == 0.3 and st2.get("b").name == "Bee"
    assert st1.get("b").opacity == 1.0                                 # old stack unchanged
    with pytest.raises(EngineError):
        st2.move_layer("c", 5)
    with pytest.raises(EngineError):
        st2.remove_layer("zzz")
    with pytest.raises(EngineError):
        st2.with_base(BaseLayer(Frame.filled(9, RED)))                 # LED-count mismatch


def test_requirement_6_effects_are_time_dependent_but_deterministic_without_hardware():
    st = LayerStack(BaseLayer(Frame.filled(2, BLACK)), (EffectLayer("r", "ramp", Ramp(), blend_mode=BlendMode.REPLACE),))
    assert compose(st, 0.0).colors() == [(0, 0, 0)] * 2 and compose(st, 1.0).colors() == [(10, 10, 10)] * 2
    assert compose(st, 2.5) == compose(st, 2.5)


def test_effect_returning_wrong_size_is_rejected():
    class Bad(Effect):
        def render(self, t, led_count):
            return Frame.filled(led_count + 1, RED)
    with pytest.raises(EngineError):
        compose(LayerStack(base4(), (EffectLayer("bad", "bad", Bad()),)))


def test_compose_does_not_mutate_its_inputs():
    st = LayerStack(base4(), (layer("a", WHITE, blend_mode=BlendMode.REPLACE, mask={0}),))
    layers, base = st.layers, st.base
    compose(st)
    assert st.layers == layers and st.base == base


def test_works_with_the_urx_led_count_without_importing_anything_urx():
    n = 128
    st = LayerStack(BaseLayer(Frame.filled(n, BLACK).with_color(45, AQUA).with_color(46, YELLOW)),
                    (layer("breath", WHITE, opacity=0.5, blend_mode=BlendMode.ADDITIVE, mask={45}),))
    out = compose(st)
    assert out.led_count == n and out.color(46) == YELLOW and out.color(45) == (128, 255, 213) and out.color(0) == BLACK


# ------------------------------------------------------------------ requirement 7/8: independence from hardware code
FORBIDDEN = ("src.protocol", "src.hid_device", "src.rgb_buffer", "src.controller", "src.key_mapping", "src.live_stage", "hid",
             "src.recovery", "PySide6", "analysis", "gui")


def test_engine_source_imports_no_hardware_or_gui_module():
    for py in (ROOT / "src" / "engine").glob("*.py"):
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [("." * node.level) + (node.module or "")] if isinstance(node, ast.ImportFrom) else []
            for n in names:
                assert not n.startswith(".."), f"{py.name} imports outside the engine package: {n}"
                assert not any(n == f or n.startswith(f + ".") or n.startswith(f) and f.startswith("src.") for f in FORBIDDEN), (py.name, n)


def test_importing_the_engine_loads_no_hardware_module_at_runtime():
    code = ("import sys; sys.path.insert(0, '.'); import src.engine;"
            "bad = [m for m in sys.modules if m in ('hid', 'PySide6') or m.startswith(('src.protocol', 'src.hid_device', "
            "'src.rgb_buffer', 'src.controller', 'src.key_mapping', 'src.live_stage', 'src.recovery', 'gui', 'analysis'))];"
            "assert not bad, bad; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr
