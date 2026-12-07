"""Step 2a: per-LED coverage (D1), render context, runtime phase continuity, effect metadata and the four animated effects.
Engine only: no Qt, no scene models, no hardware."""
from __future__ import annotations

import itertools
import math

import pytest

from src.engine import (AnimationSettings, BaseLayer, BlendMode, Breathing, ColourCycle, CoverageEffect, Direction, Effect, EffectLayer,
                        EffectOutput, EngineError, Frame, Gradient, InterpolationMode, LayerStack, ParamSpec, PhaseClock,
                        RenderContext, RenderRuntime, StaticColor, Wave, blend_pixel, compose, composite_pixel, create_effect,
                        effect_info, effect_names, validate_config)
from src.engine.blend import _blended, _mix, quantise_opacity
from src.engine.colour import fract, hex_to_rgb, lerp_rgb, quantise_unit, rainbow, rgb_to_hex, sample_palette

RED, GREEN, BLUE, WHITE, BLACK = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (0, 0, 0)


# ------------------------------------------------------------------ D1: coverage x blend mode x opacity
def reference(mode, u, s, oq, c):
    """Independent restatement of the documented formula (blend.py docstring), written per channel with plain integers."""
    out = []
    for uu, ss in zip(u, s):
        if mode is BlendMode.REPLACE:
            b, w = ss, c
        else:
            b = {BlendMode.ALPHA: ss, BlendMode.ADDITIVE: min(255, uu + ss), BlendMode.MULTIPLY: (uu * ss + 127) // 255,
                 BlendMode.SCREEN: 255 - ((255 - uu) * (255 - ss) + 127) // 255}[mode]
            w = (oq * c + 127) // 255
        out.append((uu * (255 - w) + b * w + 127) // 255)
    return tuple(out)


UNDERS = [(0, 0, 0), (200, 100, 50), (255, 255, 255), (10, 240, 128)]
SOURCES = [(255, 0, 0), (30, 60, 90), (255, 255, 255), (0, 0, 0)]


@pytest.mark.parametrize("mode", list(BlendMode))
@pytest.mark.parametrize("oq", [0, 1, 128, 255])
@pytest.mark.parametrize("c", [0, 1, 64, 128, 254, 255])
def test_composite_pixel_matches_the_documented_formula_for_every_mode_opacity_and_coverage(mode, oq, c):
    for u, s in itertools.product(UNDERS, SOURCES):
        assert composite_pixel(mode, u, s, oq, c) == reference(mode, u, s, oq, c)


@pytest.mark.parametrize("mode", list(BlendMode))
def test_zero_coverage_leaves_the_pixel_untouched_in_every_mode_and_at_every_opacity(mode):
    for oq in (0, 128, 255):
        for u, s in itertools.product(UNDERS, SOURCES):
            assert composite_pixel(mode, u, s, oq, 0) == u


@pytest.mark.parametrize("mode", list(BlendMode))
def test_full_coverage_is_exactly_the_old_blend_pixel(mode):
    for oq in (0, 77, 255):
        for u, s in itertools.product(UNDERS, SOURCES):
            assert composite_pixel(mode, u, s, oq, 255) == blend_pixel(mode, u, s, oq)
            assert composite_pixel(mode, u, s, oq) == blend_pixel(mode, u, s, oq)        # default coverage is full


def test_replace_ignores_the_opacity_slider_but_coverage_still_mixes():
    u, s = (200, 100, 50), (0, 0, 255)
    for oq in (0, 40, 255):
        assert composite_pixel(BlendMode.REPLACE, u, s, oq, 255) == s
        assert composite_pixel(BlendMode.REPLACE, u, s, oq, 0) == u
        assert composite_pixel(BlendMode.REPLACE, u, s, oq, 128) == composite_pixel(BlendMode.REPLACE, u, s, 255, 128)
    assert composite_pixel(BlendMode.REPLACE, u, s, 0, 128) == lerp_rgb(u, s, 128)       # exact interpolation, 50% coverage


def test_half_coverage_is_half_effect_half_underlying_for_alpha():
    assert composite_pixel(BlendMode.ALPHA, BLACK, WHITE, 255, 128) == (128, 128, 128)
    assert composite_pixel(BlendMode.ALPHA, (100, 100, 100), (200, 200, 200), 255, 128) == (150, 150, 150)


def test_opacity_and_coverage_multiply_for_non_replace_modes():
    # 50% opacity x 50% coverage ~ 25% effect, rounding half up in the product (128*128+127)//255 = 64
    assert composite_pixel(BlendMode.ALPHA, BLACK, WHITE, 128, 128) == reference(BlendMode.ALPHA, BLACK, WHITE, 128, 128)
    assert composite_pixel(BlendMode.ALPHA, BLACK, WHITE, 128, 128) == (64, 64, 64)
    # symmetric: swapping opacity and coverage gives the same pixel (they are separate controls with one combined weight)
    for mode in (BlendMode.ALPHA, BlendMode.ADDITIVE, BlendMode.MULTIPLY, BlendMode.SCREEN):
        assert composite_pixel(mode, UNDERS[1], SOURCES[1], 90, 200) == composite_pixel(mode, UNDERS[1], SOURCES[1], 200, 90)


def test_composite_pixel_rejects_bad_quantised_values():
    for bad in (-1, 256, 1.5, True, None):
        with pytest.raises(EngineError):
            composite_pixel(BlendMode.ALPHA, BLACK, WHITE, bad, 255)
        with pytest.raises(EngineError):
            composite_pixel(BlendMode.ALPHA, BLACK, WHITE, 255, bad)


# ------------------------------------------------------------------ compositor with coverage
class Alpha(Effect):
    """Opaque white with a chosen per-LED coverage (an effect written against render_rgba)."""
    def __init__(self, alpha):
        self.alpha = bytes(alpha)

    def render(self, t, led_count):
        return Frame.filled(led_count, WHITE)

    def render_rgba(self, ctx):
        return EffectOutput(Frame.filled(ctx.led_count, WHITE), self.alpha)


def stack(effect, base=BLACK, n=4, **kw):
    return LayerStack(BaseLayer(Frame.filled(n, base)), (EffectLayer("fx", "fx", effect, **kw),))


@pytest.mark.parametrize("mode", list(BlendMode))
def test_compositor_applies_per_led_coverage_in_every_blend_mode(mode):
    alpha = [0, 64, 128, 255]
    base = (40, 80, 120)
    for opacity in (1.0, 0.5):
        got = compose(stack(Alpha(alpha), base, blend_mode=mode, opacity=opacity)).colors()
        oq = quantise_opacity(opacity)
        assert got == [reference(mode, base, WHITE, oq, a) for a in alpha]
        assert got[0] == base                                                     # coverage 0: untouched


def test_effects_without_coverage_behave_exactly_as_before():
    plain = stack(StaticColor(BLUE), RED, opacity=0.5)
    assert compose(plain).colors() == [blend_pixel(BlendMode.ALPHA, RED, BLUE, quantise_opacity(0.5))] * 4


def test_coverage_works_together_with_the_mask():
    got = compose(stack(Alpha([255] * 4), RED, blend_mode=BlendMode.REPLACE, mask={1, 2})).colors()
    assert got == [RED, WHITE, WHITE, RED]
    got = compose(stack(Alpha([255, 0, 128, 255]), RED, blend_mode=BlendMode.REPLACE, mask={1, 2})).colors()
    assert got == [RED, RED, lerp_rgb(RED, WHITE, 128), RED]


def test_coverage_length_and_type_are_checked():
    with pytest.raises(EngineError):
        EffectOutput(Frame.filled(4, RED), b"\x00\x01")
    with pytest.raises(EngineError):
        EffectOutput(Frame.filled(4, RED), [255] * 4)

    class Wrong(Alpha):
        def render_rgba(self, ctx):
            return EffectOutput(Frame.filled(ctx.led_count, WHITE), b"\xff\xff")  # wrong length is caught by EffectOutput itself
    with pytest.raises(EngineError):
        compose(stack(Wrong([255] * 4)))


def test_compose_does_not_mutate_its_inputs():
    st = stack(Alpha([255, 128, 0, 255]), RED)
    before = (st.base.frame.data, st.layers)
    compose(st)
    assert (st.base.frame.data, st.layers) == before


# ------------------------------------------------------------------ colour helpers
def test_colour_helpers():
    assert hex_to_rgb("#0a0B0c") == (10, 11, 12) and rgb_to_hex((10, 11, 12)) == "#0A0B0C"
    for bad in ("0A0B0C", "#12345", "#GGGGGG", None, 5):
        with pytest.raises(EngineError):
            hex_to_rgb(bad)
    assert fract(-0.25) == 0.75 and fract(2.0) == 0.0 and fract(3.5) == 0.5
    assert [quantise_unit(x) for x in (-1, 0, 0.5, 1, 2)] == [0, 0, 128, 255, 255]
    with pytest.raises(EngineError):
        quantise_unit(float("nan"))
    assert lerp_rgb(RED, BLUE, 0) == RED and lerp_rgb(RED, BLUE, 255) == BLUE
    assert lerp_rgb((10, 20, 30), (20, 30, 40), 128) == tuple(_mix(a, b, 128) for a, b in zip((10, 20, 30), (20, 30, 40)))
    with pytest.raises(EngineError):
        lerp_rgb(RED, BLUE, 5, "nonsense")


def test_palette_sampling_cyclic_and_not():
    p = (RED, GREEN, BLUE)
    assert [sample_palette(p, x, False) for x in (0.0, 0.5, 1.0)] == [RED, GREEN, BLUE]
    assert sample_palette(p, -3, False) == RED and sample_palette(p, 9, False) == BLUE            # clamped
    assert [sample_palette(p, x, True) for x in (0.0, 1 / 3, 2 / 3)] == [RED, GREEN, BLUE]
    assert sample_palette(p, 1.0, True) == RED and sample_palette(p, -1 / 3, True) == BLUE         # wraps, both ways
    assert sample_palette(p, 5 / 6, True) == lerp_rgb(BLUE, RED, 128)                              # last blends back to first
    assert sample_palette((RED,), 0.7, True) == RED == sample_palette((RED,), 0.7, False)
    with pytest.raises(EngineError):
        sample_palette((), 0.5, False)


def test_rainbow_anchor_colours():
    assert [rainbow(x) for x in (0, 1 / 6, 1 / 3, 1 / 2, 2 / 3, 5 / 6, 1.0)] == [
        RED, (255, 255, 0), GREEN, (0, 255, 255), BLUE, (255, 0, 255), RED]
    assert rainbow(-1 / 3) == BLUE


# ------------------------------------------------------------------ metadata and validation
def test_every_catalog_effect_has_consistent_metadata_and_valid_defaults():
    assert effect_names() == ["static", "gradient", "wave", "breathing", "colour_cycle", "reactive"]
    for name in effect_names():
        info = effect_info(name)
        assert info.type_name == name and info.display_name and info.description
        assert validate_config(info, {}) == info.defaults()                       # defaults are valid and complete
        eff = create_effect(name)                                                 # default palette + default config build
        assert isinstance(eff, Effect) and eff.kind == name
        assert len(eff.render(0.0, 8).colors()) == 8
        if info.uses_palette:
            assert len(info.default_palette) >= info.min_palette
    with pytest.raises(EngineError):
        effect_info("nope")
    with pytest.raises(EngineError):
        create_effect("nope")


def test_validate_config_refuses_unknown_keys_and_bad_values():
    info = effect_info("wave")
    assert validate_config(info, {"wavelength": 2})["wavelength"] == 2.0
    for bad in ({"wavelength": 0.01}, {"wavelength": 99}, {"wavelength": True}, {"wavelength": float("nan")}, {"wavelength": "1"},
                {"speed": 3}, {"angle": -1}):
        with pytest.raises(EngineError):
            validate_config(info, bad)
    with pytest.raises(EngineError):
        validate_config(info, [("angle", 1)])
    assert validate_config(effect_info("static"), {"color": "#abcdef"}) == {"color": "#ABCDEF"}
    with pytest.raises(EngineError):
        validate_config(effect_info("static"), {"color": "red"})
    assert validate_config(effect_info("breathing"), {"step_palette": True})["step_palette"] is True
    with pytest.raises(EngineError):
        validate_config(effect_info("breathing"), {"step_palette": 1})


def test_param_spec_kinds():
    assert ParamSpec("n", "N", "int", 3, 1, 5).check(2) == 2
    for bad in (2.0, True, 0, 6):
        with pytest.raises(EngineError):
            ParamSpec("n", "N", "int", 3, 1, 5).check(bad)
    c = ParamSpec("m", "M", "choice", "a", choices=("a", "b"))
    assert c.check("b") == "b"
    with pytest.raises(EngineError):
        c.check("z")
    with pytest.raises(EngineError):
        ParamSpec("m", "M", "choice", "a")                                        # choice without choices
    with pytest.raises(EngineError):
        ParamSpec("m", "M", "banana", 1)
    with pytest.raises(EngineError):
        ParamSpec("x", "X", "float", 5.0, 0.0, 1.0)                                # default outside range


def test_palette_requirements():
    with pytest.raises(EngineError):
        create_effect("gradient", [(1, 2, 3)] * 0 + [(300, 0, 0)])
    assert create_effect("colour_cycle", ()).palette == ()                       # empty palette = rainbow, allowed
    assert create_effect("gradient", ()).palette == effect_info("gradient").default_palette
    assert create_effect("gradient", [RED, BLUE]).palette == (RED, BLUE)


# ------------------------------------------------------------------ layer fields
def test_layer_speed_and_direction_validation_and_signed_speed():
    eff = StaticColor(RED)
    layer = EffectLayer("a", "a", eff)
    assert layer.speed == 1.0 and layer.direction is Direction.FORWARD and layer.signed_speed == 1.0
    rev = layer.changed(direction="reverse", speed=2.5)
    assert rev.direction is Direction.REVERSE and rev.signed_speed == -2.5
    assert layer.changed(speed=0).signed_speed == 0
    for bad in (-0.1, 101, float("nan"), float("inf"), True, "1"):
        with pytest.raises(EngineError):
            EffectLayer("a", "a", eff, speed=bad)
    with pytest.raises(EngineError):
        EffectLayer("a", "a", eff, direction="sideways")


# ------------------------------------------------------------------ runtime settings and positions
def test_animation_settings_defaults_and_validation():
    s = AnimationSettings()
    assert (s.base_period_s, s.preview_fps, s.interpolation) == (4.0, 30, InterpolationMode.SRGB_INTEGER)    # D4
    for bad in (dict(base_period_s=0), dict(base_period_s=-1), dict(base_period_s=float("inf")), dict(preview_fps=0),
                dict(preview_fps=241), dict(preview_fps=30.0), dict(interpolation="hsv")):
        with pytest.raises(EngineError if "interpolation" not in bad else ValueError):
            AnimationSettings(**bad)


def test_runtime_position_validation():
    assert RenderRuntime(positions=[(0, 0), None, (1, 1)]).positions == ((0, 0), None, (1, 1))
    for bad in ([(0.5,)], [(2, 0)], [(float("nan"), 0)], ["ab"], [(True, 0)][:0] + [(0, "x")]):
        with pytest.raises(EngineError):
            RenderRuntime(positions=bad)
    with pytest.raises(EngineError):
        compose(stack(StaticColor(RED)), 0.0, RenderRuntime(positions=[(0, 0)]))      # 1 position for 4 LEDs


def test_base_period_is_configurable_and_not_hardcoded_in_effects():
    layer = EffectLayer("w", "w", create_effect("breathing", [RED]), speed=1.0)
    st = LayerStack(BaseLayer(Frame.black(2)), (layer,))
    a = compose(st, 2.0)                                                              # default 4 s: phase 0.5 = trough
    b = compose(st, 1.0, RenderRuntime(AnimationSettings(base_period_s=2.0)))         # 2 s period: t = 1 s is also phase 0.5
    assert a == b == Frame.black(2)


# ------------------------------------------------------------------ phase continuity (runtime state, not scene state)
def one(effect=None, **kw):
    return LayerStack(BaseLayer(Frame.black(4)), (EffectLayer("fx", "fx", effect or create_effect("wave"), **kw),))


def phase(clock):
    return clock.phases["fx"]


def test_phase_advances_by_speed_and_period():
    st, clock = one(speed=2.0), PhaseClock()
    clock.advance(st, 1.0)
    assert phase(clock) == pytest.approx(0.5)                                         # 2.0 * 1 s / 4 s
    clock.advance(st, 1.0)
    assert phase(clock) == pytest.approx(1.0)


def test_changing_speed_keeps_the_current_phase():
    clock = PhaseClock()
    clock.advance(one(speed=1.0), 2.0)
    p = phase(clock)
    st2 = one(speed=3.0)
    clock.advance(st2, 0.0)                                                           # a tick right after the change: no jump
    assert phase(clock) == p
    clock.advance(st2, 1.0)
    assert phase(clock) == pytest.approx(p + 3.0 / 4.0)                               # only the future rate changed


def test_speed_zero_freezes_where_it_is_and_resumes():
    clock = PhaseClock()
    clock.advance(one(speed=1.0), 2.0)
    p = phase(clock)
    clock.advance(one(speed=0.0), 10.0)
    assert phase(clock) == p
    clock.advance(one(speed=1.0), 4.0)
    assert phase(clock) == pytest.approx(p + 1.0)


def test_changing_direction_continues_from_the_current_phase_the_other_way():
    clock = PhaseClock()
    clock.advance(one(), 2.0)
    p = phase(clock)
    clock.advance(one(direction="reverse"), 1.0)
    assert phase(clock) == pytest.approx(p - 0.25)
    clock.advance(one(direction="forward"), 1.0)
    assert phase(clock) == pytest.approx(p)
    assert clock.phases["fx"] == phase(clock)


def test_palette_opacity_blend_mask_and_config_changes_do_not_restart_the_animation():
    clock = PhaseClock()
    st = one()
    clock.advance(st, 3.0)
    p = phase(clock)
    changed = LayerStack(st.base, (st.layers[0].changed(opacity=0.3, blend_mode="additive", mask=frozenset({0, 1}),
                                                        effect=create_effect("wave", [WHITE, RED], {"wavelength": 2.0})),))
    clock.advance(changed, 0.0)
    assert phase(clock) == p
    other_effect = LayerStack(st.base, (st.layers[0].changed(effect=create_effect("breathing", [BLUE])),))
    clock.advance(other_effect, 0.0)                                                  # even swapping the effect type keeps the layer's phase
    assert phase(clock) == p


def test_disabled_layers_follow_the_documented_policy():
    st = one()
    off = LayerStack(st.base, (st.layers[0].changed(enabled=False),))
    run, freeze = PhaseClock(disabled_policy="run"), PhaseClock(disabled_policy="freeze")
    for c in (run, freeze):
        c.advance(st, 2.0)
    p = phase(run)
    for c in (run, freeze):
        c.advance(off, 4.0)
    assert phase(run) == pytest.approx(p + 1.0)                                       # "run": keeps time, stays in sync
    assert phase(freeze) == pytest.approx(p)                                          # "freeze": holds
    for c in (run, freeze):
        c.advance(st, 0.0)
    assert phase(run) == pytest.approx(p + 1.0) and phase(freeze) == pytest.approx(p)  # re-enabling does not restart either
    with pytest.raises(EngineError):
        PhaseClock(disabled_policy="restart")


def test_new_layers_start_at_zero_removed_layers_are_dropped_and_reset_clears():
    clock = PhaseClock()
    a = one()
    clock.advance(a, 2.0)
    both = LayerStack(a.base, a.layers + (EffectLayer("second", "s", create_effect("wave")),))
    clock.advance(both, 0.0)
    assert clock.phases["second"] == 0.0 and phase(clock) > 0
    clock.advance(a, 0.0)
    assert "second" not in clock.phases
    clock.advance(both, 0.0)
    assert clock.phases["second"] == 0.0                                              # undoing a removal starts it at 0 again
    clock.reset()
    assert dict(clock.phases) == {}
    clock.advance(a, 0.0)
    assert phase(clock) == 0.0


def test_phase_clock_rejects_bad_dt_and_exposes_read_only_phases():
    clock = PhaseClock()
    for bad in (-1, float("nan"), float("inf"), "1", True):
        with pytest.raises(EngineError):
            clock.advance(one(), bad)
    clock.advance(one(), 1.0)
    with pytest.raises(TypeError):
        clock.phases["fx"] = 5                                                        # a read-only view
    with pytest.raises(TypeError):
        clock.runtime().phases["fx"] = 5


def test_compose_uses_runtime_phases_and_a_layer_missing_from_them_is_at_zero():
    wave = create_effect("wave", [RED, GREEN, BLUE, WHITE])
    st = one(wave)
    at_phase = lambda p: compose(st, 99.0, RenderRuntime(phases={"fx": p}))            # t is ignored when phases are supplied
    assert at_phase(0.0) == compose(st, 99.0, RenderRuntime(phases={}))
    assert at_phase(0.25) != at_phase(0.0)
    assert at_phase(1.0) == at_phase(0.0)                                              # one full cycle (wavelength 1)


def test_analytic_phase_without_runtime_is_deterministic_and_signed():
    wave = create_effect("wave", [RED, GREEN, BLUE, WHITE])
    fwd, rev = one(wave, speed=1.0), one(wave, speed=1.0, direction="reverse")
    assert compose(fwd, 1.0) == compose(fwd, 1.0)
    assert compose(fwd, 4.0) == compose(fwd, 0.0)                                      # one full 4 s cycle
    assert compose(rev, 1.0) == compose(fwd.__class__(fwd.base, (fwd.layers[0].changed(speed=1.0),)), -1.0)
    assert compose(fwd, 1.0) != compose(rev, 1.0)


# ------------------------------------------------------------------ effects
def row_positions(n=4):
    """LEDs on one horizontal line at x = 0, 1/3, 2/3, 1."""
    return tuple((i / (n - 1), 0.5) for i in range(n))


def ctx(n=4, phase=0.0, positions="row"):
    return RenderContext(0.0, n, phase, row_positions(n) if positions == "row" else positions)


def test_gradient_runs_from_first_to_last_stop_along_the_angle_and_ignores_phase():
    g = create_effect("gradient", [RED, BLUE])
    out = g.render_rgba(ctx())
    cols = out.frame.colors()
    assert cols[0] == RED and cols[-1] == BLUE and out.alpha == b"\xff" * 4
    assert cols[1] == sample_palette((RED, BLUE), 1 / 3, False)
    assert g.render_rgba(ctx(phase=7.3)) == out                                        # static gradient does not move
    top_down = create_effect("gradient", [RED, BLUE], {"angle": 90.0})
    assert len({c for c in top_down.render_rgba(ctx()).frame.colors()}) == 1           # the row is perpendicular to the gradient
    vert = tuple((0.5, y) for y in (0.0, 1 / 3, 2 / 3, 1.0))
    assert top_down.render_rgba(ctx(positions=vert)).frame.color(0) == RED and top_down.render_rgba(ctx(positions=vert)).frame.color(3) == BLUE
    flipped = create_effect("gradient", [RED, BLUE], {"angle": 180.0}).render_rgba(ctx()).frame.colors()
    assert flipped[0] == BLUE and flipped[-1] == RED


def test_spatial_effects_do_not_paint_leds_without_a_position_and_fall_back_to_index_order():
    pos = ((0.0, 0.5), None, (1.0, 0.5), None)
    for name in ("gradient", "wave", "colour_cycle"):
        out = create_effect(name).render_rgba(RenderContext(0.0, 4, 0.0, pos))
        assert list(out.alpha) == [255, 0, 255, 0], name
    fallback = create_effect("gradient", [RED, BLUE]).render_rgba(RenderContext(0.0, 4, 0.0, None))
    assert fallback == create_effect("gradient", [RED, BLUE]).render_rgba(ctx())       # evenly spaced like the row


def test_wave_scrolls_forward_wraps_and_respects_wavelength():
    pal = [RED, GREEN, BLUE, WHITE]
    w = create_effect("wave", pal)
    pos = tuple((x, 0.5) for x in (0.0, 0.25, 0.5, 0.75))
    c0 = w.render_rgba(RenderContext(0.0, 4, 0.0, pos)).frame.colors()
    assert c0 == [RED, GREEN, BLUE, WHITE]                                             # stops at k/4, exactly
    c1 = w.render_rgba(RenderContext(0.0, 4, 0.25, pos)).frame.colors()
    assert c1 == [WHITE, RED, GREEN, BLUE]                                             # moved one LED towards larger x
    assert w.render_rgba(RenderContext(0.0, 4, 1.0, pos)) == w.render_rgba(RenderContext(0.0, 4, 0.0, pos))
    assert w.render_rgba(RenderContext(0.0, 4, -0.25, pos)).frame.colors() == [GREEN, BLUE, WHITE, RED]
    wide = create_effect("wave", pal, {"wavelength": 2.0})
    assert wide.render_rgba(RenderContext(0.0, 4, 0.0, pos)).frame.color(2) == GREEN   # s=0.5, wavelength 2 -> pos 0.25 -> stop 1


def test_wave_through_the_compositor_direction_reverses_the_motion():
    pal = [RED, GREEN, BLUE, WHITE]
    pos = tuple((x, 0.5) for x in (0.0, 0.25, 0.5, 0.75))
    rt = lambda p: RenderRuntime(positions=pos, phases={"fx": p})
    st = one(create_effect("wave", pal))
    assert compose(st, 0, rt(0.25)).colors() == [WHITE, RED, GREEN, BLUE]
    clock = PhaseClock()
    rev = one(create_effect("wave", pal), direction="reverse")
    clock.advance(rev, 1.0)                                                            # 1 s at speed 1 = quarter cycle backwards
    assert compose(rev, 0, clock.runtime(pos)).colors() == [GREEN, BLUE, WHITE, RED]


def test_breathing_peak_trough_and_minimum_level():
    b = create_effect("breathing", [BLUE], {"min_level": 0.2})
    cov = lambda p: set(b.render_rgba(ctx(phase=p)).alpha)
    assert cov(0.0) == {255} and cov(1.0) == {255}                                     # peak
    assert cov(0.5) == {quantise_unit(0.2)} == {51}                                    # trough = min_level
    assert cov(0.25) == {153}                                                          # halfway
    assert b.render_rgba(ctx(phase=0.5)).frame.color(0) == BLUE                        # colour stays full; only coverage fades
    assert set(create_effect("breathing", [BLUE]).render_rgba(ctx(phase=0.5)).alpha) == {0}


def test_breathing_lets_the_base_show_through_instead_of_darkening_it():
    st = LayerStack(BaseLayer(Frame.filled(4, RED)), (EffectLayer("fx", "fx", create_effect("breathing", [BLUE])),))
    assert compose(st, 2.0) == st.base.frame                                           # t=2 s -> phase 0.5 -> trough -> base untouched
    assert compose(st, 0.0) == Frame.filled(4, BLUE)                                   # peak with ALPHA/opacity 1
    mid = compose(st, 1.0).color(0)                                                    # phase 0.25: half coverage
    assert mid == lerp_rgb(RED, BLUE, 128)


def test_breathing_step_palette_advances_the_colour_at_each_trough():
    b = create_effect("breathing", [RED, GREEN, BLUE], {"step_palette": True})
    colour = lambda p: b.render_rgba(ctx(phase=p)).frame.color(0)
    assert [colour(p) for p in (0.0, 0.49, 0.51, 1.0, 1.51, 2.4, 2.51)] == [RED, RED, GREEN, GREEN, BLUE, BLUE, RED]
    fixed = create_effect("breathing", [RED, GREEN, BLUE])
    assert {fixed.render_rgba(ctx(phase=p)).frame.color(0) for p in (0, 0.6, 1.6, 2.6)} == {RED}


def test_colour_cycle_uniform_spread_and_rainbow():
    cyc = create_effect("colour_cycle", [RED, GREEN, BLUE])
    for p in (0.0, 0.2, 0.9):
        assert len(set(cyc.render_rgba(ctx(phase=p)).frame.colors())) == 1             # spread 0: every key alike
    assert cyc.render_rgba(ctx(phase=0.0)).frame.color(0) == RED
    assert cyc.render_rgba(ctx(phase=1 / 3)).frame.color(0) == GREEN
    assert cyc.render_rgba(ctx(phase=1.0)) == cyc.render_rgba(ctx(phase=0.0))
    spread = create_effect("colour_cycle", [], {"spread": 0.75}).render_rgba(ctx())
    assert spread.frame.color(0) == RED and spread.frame.color(1) == rainbow(0.25)     # rainbow, offset by position
    assert len(set(spread.frame.colors())) == 4


@pytest.mark.parametrize("name", ["static", "gradient", "wave", "breathing", "colour_cycle"])
def test_effects_are_deterministic_pure_and_always_return_matching_sizes(name):
    e = create_effect(name)
    for n in (1, 2, 7, 128):
        pos = tuple(((i % 16) / 15, (i // 16) / 8) for i in range(n))
        for p in (0.0, 0.123, 5.5, -2.25):
            a = e.render_rgba(RenderContext(1.0, n, p, pos))
            assert a == e.render_rgba(RenderContext(1.0, n, p, pos))
            assert a.frame.led_count == n and (a.alpha is None or len(a.alpha) == n)
        assert e.render(0.5, n).led_count == n                                         # the plain entry point works as well


def test_engine_effects_leave_base_colours_alone_when_composited_and_disabled_layers_are_free():
    base = Frame.from_colors([(i * 10, 20, 30) for i in range(8)])
    pos = tuple((i / 7, 0.5) for i in range(8))
    st = LayerStack(BaseLayer(base), (EffectLayer("g", "g", create_effect("gradient")), EffectLayer("b", "b", create_effect("breathing"))))
    rt = RenderRuntime(positions=pos)
    assert st.base.frame == base
    off = LayerStack(st.base, tuple(l.changed(enabled=False) for l in st.layers))
    assert compose(off, 3.0, rt) == base
    assert compose(st, 0.0, rt) != base
    again = LayerStack(st.base.with_color(0, (9, 9, 9)), st.layers)                      # base edit keeps both effects configured
    assert again.layers == st.layers


def test_coverage_effect_default_render_gives_the_opaque_colours():
    class Mine(CoverageEffect):
        def render_rgba(self, ctx):
            return EffectOutput(Frame.filled(ctx.led_count, GREEN), b"\x80" * ctx.led_count)
    assert Mine().render(1.0, 3) == Frame.filled(3, GREEN)
    assert RenderContext.simple(2.0, 3).phase == 0.5


def test_performance_of_four_animated_layers_on_128_leds_stays_cheap():
    import time
    pos = tuple(((i % 16) / 15, (i // 16) / 7) for i in range(128))
    layers = tuple(EffectLayer(f"l{i}", "x", create_effect(n), blend_mode=BlendMode.ALPHA, opacity=0.6)
                   for i, n in enumerate(("gradient", "wave", "breathing", "colour_cycle")))
    st = LayerStack(BaseLayer(Frame.black(128)), layers)
    rt = RenderRuntime(positions=pos)
    t0 = time.perf_counter()
    for i in range(60):
        compose(st, i / 30, rt)
    per_frame_ms = (time.perf_counter() - t0) / 60 * 1000
    assert per_frame_ms < 15, per_frame_ms          # generous CI bound; the 30 fps budget is 33 ms (typical result: a few ms)
