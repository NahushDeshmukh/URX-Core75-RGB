# GUI Step 2 plan: effects editor and animation preview (software only)

Status: **PLAN ONLY, awaiting the user's approval. Nothing below is implemented.** No hardware access, no HID, no USB, no protocol or
transport change, `captures/` and `backups/` untouched. Written 2026-12-07 after reading `src/engine/`, `src/models/`, `src/app/` and `gui/`.

## 1. What already exists (kept, not rewritten)
- Engine: immutable `Frame`, `BaseLayer`, `EffectLayer(enabled, opacity, blend_mode, mask)`, `LayerStack` (add/remove/move/update/set_enabled),
  `compose(stack, t)`, 5 blend modes, only `StaticColor`. `Effect.render(t, led_count)` is pure.
- Models: `LayerModel` already stores `palette`, `speed`, `direction`, `mask`, `opacity`, `blend_mode`, `config`; the effect-type registry
  (`EffectTypeSpec(prepare, build)`) already lets a new type plug in without a scene-format change. Scene JSON is strict, schema version 1.
- Session: every edit is one `commit()` (undo/redo of whole immutable scenes). `with_base()` carries layers over untouched, so base colours and
  effects are already independent (acceptance 1, 5 hold today).
- GUI: `LayerPanel` (enable, reorder, blend, opacity, "Add static"), `KeyboardWidget`, `PreviewController` (has `time = 0.0`, never advanced).
- Measured today: `compose` for 128 LEDs = 0.32 ms (1 layer), 1.29 ms (4 layers). A 30 fps preview is affordable without optimisation.

## 2. Engine and model extensions required (the only real gaps)
| # | Gap | Extension | Why |
|---|---|---|---|
| E1 | Effects return a `Frame` only, so every pixel is opaque. Breathing at its trough, a gradient over a few keys and above all reactive keys would paint black over the base colours. | **Per-LED coverage (alpha).** New `Effect.render_rgba(t, led_count, ctx)` returning `(Frame, alpha bytes or None)`; default delegates to `render`, so `StaticColor` and all existing tests are unchanged. Compositor uses `opacity_q * alpha / 255` per LED. | Keeps "effects never destroy base colours" true for animated effects. |
| E2 | Effects only get `led_count`, so a spatial effect (gradient, wave) cannot know where an LED is. | **`RenderContext`**: optional `positions` (per LED `(x, y)` normalised 0..1, or `None`), optional `events` (see reactive). Passed through `compose(stack, t, ctx=None)`. Without positions, spatial effects fall back to LED index order (deterministic). | Engine stays Qt/device-free: it receives plain numbers, never a layout or profile. |
| E3 | Changing speed in a live preview makes the phase jump (phase = speed x t). | Compositor hands each effect a **phase in cycles** = `speed * direction_sign * t + phase_offset`; `phase_offset` is a *runtime* value held by the preview controller (rebased on a speed or direction change so the phase is continuous). Never saved. | Smooth slider feedback; saved scenes stay pure functions of `t`. |
| E4 | `EffectTypeSpec` has no GUI metadata. | Add `display_name`, `description`, `defaults` and a declarative `params` list (`ParamSpec`: key, label, kind = number/int/choice/bool/colour, range, step, help) and per-type `uses_palette/speed/direction/positions` flags. The properties panel is **generated** from this, so a new effect needs no new GUI code. | One place to add effects. |
| E5 | No palette helpers. | `src/engine/colour.py` (integer lerp, HSV to RGB, cyclic and non-cyclic palette sampling) and `src/models/palettes.py` (named presets as data). | Shared by all effects, deterministic. |
| E6 | REPLACE currently ignores opacity; how does it treat per-LED coverage? | **Decision D1 below.** | Touches your 2026-12-05 Replace decision, so it needs your say-so. |

Scene format: **stays schema version 1.** New effect types and new `config` keys are additive; old scenes load unchanged; a scene using a new
type opened in an older build fails with the existing clear "unsupported effect type" error. Coverage/phase/positions/events are runtime only
and never saved. `MIGRATIONS` stays empty.

## 3. Initial effects (my proposal; all deterministic functions of `t`, defaults are design choices, not hardware facts)
| Type | Behaviour | Uses | `config` (examples) |
|---|---|---|---|
| `static` (exists) | one colour | colour | `color` |
| `gradient` | static colour gradient along an angle, palette stops evenly spaced | palette, positions | `angle` 0..359, `repeat` |
| `wave` | the gradient scrolling cyclically (palette wraps) | palette, speed, direction, positions | `angle`, `wavelength` |
| `breathing` | smooth cosine fade of palette colour; fades **coverage** (not toward black) so the base shows through at the trough | palette, speed | `min_level`, `step_palette` (advance colour each breath) |
| `colour_cycle` | whole layer cycles through the palette (empty palette = HSV rainbow); `spread` 0 = all keys together, >0 = per-key phase offset | palette, speed, direction | `spread` |
| `reactive` | key lights on a **simulated** press and fades out; transparent elsewhere | palette, events | `fade_seconds`, `color` |

`reactive` is the one risky item: a real key press is not input the engine has. Offline it is feasible only as a **simulation**: the GUI feeds press
events (click a key in the preview, optionally the physical key while the window is focused) via `RenderContext.events`; the saved scene stores only
the fade settings, never events. Nothing about reading real key presses from the keyboard is known or approved, so this is labelled
"preview simulation" and is built **last** (sub-step 2d), droppable without affecting the rest.

Speed means "multiples of the effect's natural rate" (1.0 = one cycle per 4 s, a design default). `speed = 0` freezes the effect at phase 0 (+ offset).
Direction reverses phase.

## 4. Layers, effect creation and editing (session + GUI)
New `EditorSession` methods, each exactly one undo step (undo/redo of "effect configuration changes" then comes free from `commit()`):
`add_effect_layer(type)`, `duplicate_layer`, `rename_layer`, `set_layer_config(layer_id, **config)`, `set_layer_palette`, `set_layer_speed`,
`set_layer_direction`, `set_layer_mask_from_selection`, `clear_layer_mask`, plus the existing enable/remove/move/blend/opacity.
Replaces `add_static_layer`'s hard-coded type (kept as a thin wrapper so existing tests stay valid).

- **Drag editing:** sliders show a *transient* scene (not in history) while dragging and commit once on release, so one drag = one undo step and the preview is live.
- **Masks:** "Set from selection" / "All keys" / highlight the mask on the keyboard. Only mapped keys can be in a mask (an LED index comes only from the RGB mapping); the layer shows "N keys".
- **Palettes:** preset menu + editable colour chips (add, remove, reorder, click to edit with the existing picker). Preset names and colours are cosmetic design data.
- **Base colours:** the existing picker keeps editing only the base layer; effect colours are edited in the new properties panel, so the two cannot be confused.
- **Layer panel:** "Add static" becomes "Add effect" (menu from the registry); list shows effect name, enabled checkbox (re-enable restores every setting, nothing is rebuilt), blend, opacity (still disabled for Replace and Base).

## 5. Animation preview (Qt-free logic, thin GUI shell)
- `src/app/animation.py`: `AnimationClock` (play, pause, reset, preview time scale 0.25x to 4x, `advance(dt)`; dt capped so a stalled GUI does not jump). Pure Python, tested without Qt.
- `PreviewController` gains the clock, the cached per-LED positions (built once per layout/profile from mapped keys' layout centres, never used to derive offsets), the runtime phase offsets, and simulated press events.
- GUI: toolbar transport (Play/Pause, Reset, speed, preview-speed vs **layer** speed kept distinct and labelled). One `QTimer` (about 30 fps, owned by `MainWindow`).
- **Not recreating the GUI per frame:** a tick only calls `preview.key_colors()` and `KeyboardWidget.refresh_colors()` which repaints only keys whose colour changed (dirty rects). It never calls `MainWindow._refresh()` (that rebuilds the layer list). Structural refresh stays tied to session changes.
- **Idle when idle:** the timer runs only while playing **and** at least one enabled layer is animated; paused or all-static = zero ticks.
- **Clean shutdown:** the timer is stopped in `closeEvent` (when the close is accepted), on window destroy, and in tests; the existing unsaved-changes prompt is unaffected.
- Preview shows only keys with an RGB mapping (16 of 81), as in Step 1. See D2.

## 6. Acceptance criteria to test (one test each, plus unit tests)
1 base colours per key; 2 add gradient, base unchanged in "Base only" and composite shows through where coverage < 1; 3 add a second effect while playing; 4 disable either independently; 5 change a base colour with effects configured (effects equal before/after); 6 re-enable restores identical settings and frame; 7 save/load round-trip with all effect settings (including palette, speed, direction, mask, blend, opacity, config); 8 undo/redo of add, config, palette, speed, direction, mask, reorder, remove; 9 everything with `hid` blocked and no device (existing clean-process test extended).
Further: determinism (same `t` gives the same bytes), phase continuity across a speed change, coverage math, Replace/coverage rule, effects never mutate inputs, old scenes still load, engine does not import models/devices/app/gui, no HID import in a clean process, timer stops on close and when paused, per-frame cost (benchmark target < 3 ms for 4 layers; optimise only if exceeded). Existing 599 tests must stay green.

## 7. Sub-steps (each ends green, each can be reviewed)
- **2a Engine:** E1, E2, E3, E5, `gradient`, `wave`, `breathing`, `colour_cycle` as engine effects + tests.
- **2b Models/session/app:** E4 registry metadata, effect types registered, palettes, session methods, `AnimationClock`, preview extensions + tests.
- **2c GUI:** properties panel, layer panel changes, transport bar, timer, dirty-rect repaint + widget tests + screenshots.
- **2d Reactive (simulation only)**, optional, after 2c review.
Docs: ARCHITECTURE section on effects/coverage; HANDOFF and ROADMAP lines at the end of each sub-step.

## 8. Decisions needed from the user
- **D1 (Replace and coverage):** keep "Replace ignores the opacity *slider*" but let per-LED coverage still mix (coverage 0 = untouched, 255 = replaced, between = mixed). Recommended: yes. The alternative (Replace = binary coverage) makes breathing/reactive look abrupt in Replace mode.
- **D2 (preview of unmapped keys):** (a) mapped keys only, honest (recommended default, nothing invented); (b) additionally a clearly marked "simulated" preview on the other 65 keys using their layout positions only (no LED index, never sent anywhere). (b) shows a real wave across the board but it is a visualisation of the layout, not of hardware.
- **D3 (reactive):** build as simulation-only in 2d (recommended, last), or defer entirely.
- **D4 (defaults):** 30 fps preview, base period 4 s at speed 1.0, interpolation in plain sRGB integers. Acceptable?

## 9. Explicitly not part of this milestone
Any keyboard communication, live animation writes, update-rate or flash-wear research, recovery, Stage 3, key-press capture from hardware, new key mappings or coordinates, protocol/transport changes. Nothing here claims how the keyboard will render these frames: hardware colour accuracy, `FE` vs `FF` white, safe update rate and persistence behaviour remain unknown.
