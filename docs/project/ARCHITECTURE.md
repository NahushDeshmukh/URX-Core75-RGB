# LayerLight — Technical Architecture Document

**Project:** Open-source layered RGB lighting platform  
**Architecture version:** 0.1  
**Initial device:** URX Core75 SE  
**Initial operating system:** Windows 11  
**Implementation status:** Architecture proposal — not yet implemented

---

## 1. Architectural philosophy

The application must separate three responsibilities:

1. Understanding what lighting the user wants.
2. Calculating the final RGB values.
3. Communicating those values to the physical keyboard.

These responsibilities must not be tightly coupled.

The RGB engine must not contain URX-specific protocol code. Similarly, the URX hardware driver must not contain GUI or animation logic.

This separation is essential for supporting additional keyboards later.

## 2. High-level architecture

The application will consist of the following modules:

### A. Desktop GUI

Responsibilities:

- Keyboard visualisation.
- Per-key colour selection.
- Layer management.
- Effect configuration.
- Profile management.
- Device selection.
- Connection and error status.

Proposed technology: Python + PySide6.

### B. Application and scene manager

Responsibilities:

- Manage the currently selected scene.
- Manage base lighting data.
- Manage effect layers.
- Manage profiles.
- Handle user actions.
- Coordinate the GUI and rendering engine.

### C. RGB rendering engine

Responsibilities:

- Calculate effect frames.
- Generate gradients and animations.
- Apply key selection masks.
- Composite multiple layers.
- Produce the final RGB buffer.

The engine should work without a physical keyboard connected.

This allows effects to be developed and tested using a software preview.

### D. Device abstraction layer

Responsibilities:

- Provide a common interface for supported hardware.
- Detect devices.
- Connect and disconnect.
- Read RGB state where supported.
- Send validated RGB frames.
- Report hardware capabilities.
- Enforce device-specific safety constraints.

### E. Hardware drivers

Each supported keyboard will have its own driver.

Initial driver:

- URX Core75 SE.

Future drivers:

- Additional HID-based keyboards.
- Vendor-specific USB devices.
- Optional OpenRGB integration where appropriate.

## 3. Proposed architecture flow

User interaction:

GUI → Scene Manager → RGB Engine → Device Abstraction → Hardware Driver → Keyboard

Preview interaction:

GUI → Scene Manager → RGB Engine → Software Preview

The preview must not require hardware communication.

## 4. Scene data model

A lighting scene represents the complete user configuration.

Conceptual structure:

- Scene metadata.
- Keyboard layout reference.
- Base lighting layer.
- Effect layers.
- Layer ordering.
- Rendering configuration.

The scene must not contain USB packet details or device-specific transport information.

### Base layer

Stores the manually assigned colour for each logical LED.

Conceptual example:

- A: Aquamarine.
- S: Yellow.
- D: Red.
- F: Orange.
- Remaining keys: individually configurable.

The actual LED mapping is supplied by the selected device profile.

### Effect layer

Each effect layer should contain:

- Unique identifier.
- Display name.
- Enabled state.
- Effect type.
- Colour palette.
- Selected keys or regions.
- Animation parameters.
- Opacity.
- Blend mode.
- Ordering information.

Effect parameters must be extensible so that new effects can be introduced without changing the scene format unnecessarily.

## 5. Rendering pipeline

The rendering engine should operate on logical LED colours.

Proposed processing sequence:

1. Load the base lighting layer.
2. Evaluate each enabled effect.
3. Generate the effect's colour output.
4. Apply the effect's selected-key mask.
5. Apply opacity and blending.
6. Composite the layers in the configured order.
7. Clamp and validate final RGB values.
8. Convert logical LED colours into the device's expected LED order.
9. Pass the final frame to the device driver.

The engine should generate an RGB frame independently of the hardware transport.

### Initial blending modes

**Replace:** The effect replaces the underlying colour.

**Alpha:** The effect blends with the underlying colour using opacity.

**Additive:** The effect adds colour intensity to the underlying result, subject to channel limits.

**Multiply:** The effect multiplies the underlying and effect colours.

**Screen:** The effect applies a screen-style colour blend.

All blending operations should be deterministic and covered by unit tests.

## 6. Animation architecture

Effects should be calculated by a frame-based rendering system.

The architecture should separate:

- Effect time and animation state.
- Frame generation.
- Layer composition.
- Hardware transmission.

The renderer must not assume that every keyboard supports the same frame rate.

The device abstraction should expose capabilities such as:

- Supported colour depth.
- LED count.
- Maximum validated update rate.
- Whether full-frame updates are supported.
- Whether state can be read back.
- Whether writes may affect persistent memory.

The update rate should be configurable within validated hardware limits.

No continuous animation streaming should be enabled for the URX until repeated-write behaviour, persistence behaviour and safe update rates have been experimentally established.

## 7. Hardware driver interface

The initial common device interface should conceptually support:

- enumerate_devices()
- connect()
- disconnect()
- get_device_info()
- get_capabilities()
- read_led_state()
- write_led_frame()
- get_led_layout()

These are architectural interface proposals, not existing implemented functions.

Individual drivers may implement only the capabilities supported by their hardware.

For example, a keyboard may support RGB writes but not RGB read-back.

The application must not assume that all drivers provide identical functionality.

## 8. URX Core75 SE driver

The initial hardware driver will use the research already completed.

Known hardware information:

- VID: 36B0
- PID: 3021
- RGB interface: MI_01
- Usage page: FF60
- Usage: 0061
- RGB buffer: 384 bytes
- RGB triplets: 128
- Colour channel order: RGB
- RGB write command: AA 23
- RGB read command: AA 22

Confirmed observations:

- The standalone application can open the RGB HID interface.
- The application can read the complete RGB buffer.
- A complete AA 23 transaction can change a key's colour.
- **Protocol read-back** (the keyboard's own AA 22 reply matches the written buffer): Stage 0 read is PROTOCOL-CONFIRMED (repo evidence `backups/stage0_diag_20261205_090749.txt`); the Stage 1 and Stage 2 read-back results are USER-REPORTED (script output not stored in the repo).
- **Physical confirmation** (the user saw the LEDs) is USER-REPORTED, not independently observed by the assistant: Esc (Phase 3B, URX HUB write), A (Stage 1, red to aquamarine) and S (Stage 2, blue to yellow). A and S also kept their colours after unplugging and reconnecting the keyboard.
- Read-back and physical confirmation are different evidence and must not be conflated.
- The tested write transaction did not require AA 15.

Important limitations:

- The complete mapping for all physical keys is not yet validated.
- Safe continuous animation update rates are unknown.
- The persistence mechanism is not fully understood.
- The behaviour of repeated AA 23 transactions requires further testing.

The driver must preserve the existing command allow-list and safety checks until further protocol research justifies any changes.

## 9. Device profiles and LED mapping

A keyboard layout and an RGB buffer index are different concepts.

The architecture must distinguish:

- Physical key identity.
- Logical LED identity.
- Device buffer index.
- RGB channel ordering.

A device profile should describe the relationship between these values.

This will allow the same RGB engine to work with keyboards having different physical layouts and LED arrangements.

## 10. Profile storage

Use JSON initially.

A scene file should contain:

- Schema version.
- Scene name.
- Creation metadata.
- Base colours.
- Effect layers.
- Layer ordering.
- Blend settings.
- Effect parameters.
- Device layout identifier.

Device communication settings should be maintained separately from user-created lighting scenes.

The application should support schema versioning so that future releases can migrate older profiles.

## 11. Proposed project structure

LayerLight/

- src/
  - app/
    - main.py
    - scene_manager.py
    - profile_manager.py
  - gui/
    - main_window.py
    - keyboard_view.py
    - layer_panel.py
    - effect_editor.py
    - colour_picker.py
  - engine/
    - rgb_frame.py
    - renderer.py
    - compositor.py
    - animation_clock.py
  - effects/
    - base_effect.py
    - static.py
    - gradient.py
    - breathing.py
    - wave.py
    - reactive.py
  - devices/
    - device_interface.py
    - device_manager.py
    - urx_core75_se/
      - driver.py
      - protocol.py
      - mapping.py
  - models/
    - scene.py
    - layer.py
    - device.py
  - storage/
    - profile_storage.py
- profiles/
- tests/
  - engine/
  - effects/
  - devices/
  - integration/
- docs/  (ACTUAL paths in this repository; the existing documentation is not moved)
  - project/PRD.md
  - project/ARCHITECTURE.md
  - project/ROADMAP.md
  - protocol.md (protocol notes), key_mapping.md, hardware.md, HANDOFF.md, experiments.md, phase*_report/review files
  - DEVICE_SUPPORT.md (proposed, does not exist yet)

**Actual repository status (updated 2026-12-05).** The tree above is a proposal. Existing, validated and unmoved: flat `src/` protocol files (`protocol.py`, `rgb_buffer.py`, `key_mapping.py`, `hid_device.py`, `controller.py`, `live_stage0-2.py`, ...), top-level `analysis/`, top-level `gui/` (the PySide6 GUI lives there, not in `src/gui/`; **GUI Step 1 implemented 2026-12-06**: `main_window.py`, `keyboard_widget.py`, `color_picker.py`, `layer_panel.py`, `scene_panel.py`, `scene_toolbar.py`, `key_info.py`, `geometry.py` (Qt-free), `theme.py`, `dialogs.py`, `app.py`), and flat `tests/`. Step A added `src/engine/` (`frame.py`, `blend.py`, `effects.py`, `layer.py`, `compositor.py`), tests in `tests/test_engine_core.py` (**Step A engine core: completed**). `src/recovery.py` (offline recovery, tests in `tests/test_recovery.py`) belongs to the hardware/device-management side, not the engine; **live recovery is not yet approved and has never run on the keyboard; hardware animation is not yet approved**. Step B added `src/models/` (`layer_models.py`, `scene.py`) and `src/storage/` (`scene_storage.py`, `migrations.py`), tests in `tests/test_scene_models.py` and `tests/test_scene_storage.py`. Step C added `src/devices/` (device profile, separate visual layout, registry, scene compatibility; `tests/test_devices.py`). `src/app/` is the Qt-free application layer: `editor.py` (EditorSession: selection, undo/redo, save/load), `scene_ops.py` (multi-key edits), `color_input.py`, `preview.py`, `storage_setup.py`; the GUI only displays this state. The device layout gained optional `source` and non-key `elements` (the knob). The other proposed package (`src/effects`) does not exist yet; the engine's own effect base lives in `src/engine/effects.py` for now.

This is a proposed structure. Existing validated URX protocol modules should be reviewed and reused rather than rewritten unnecessarily.

## 12. Testing strategy

### Unit tests

- Colour calculations.
- Gradient generation.
- Animation timing.
- Layer composition.
- Blend modes.
- Key selection masks.
- Scene serialization.
- LED mapping.

### Integration tests

- GUI to scene manager.
- Scene manager to renderer.
- Renderer to device abstraction.
- Device driver to simulated HID interface.

### Hardware tests

- Read-only connection tests.
- RGB state read-back.
- Single-key writes.
- Multiple-key writes.
- Preservation of unchanged LEDs.
- Reconnection persistence.
- Controlled animation update-rate experiments.

All hardware writes must follow the project's explicit approval and safety procedures.

## 13. Development sequence

### Milestone 1 — Foundation

- Preserve existing URX research.
- Finalise the complete device mapping.
- Define scene and layer models.
- Define the hardware abstraction interface.

### Milestone 2 — Visual editor

- Build the main window.
- Draw the keyboard layout.
- Support per-key colour selection.
- Implement multi-key selection.
- Implement profile save and load.

### Milestone 3 — RGB engine

- Build RGB frame generation.
- Implement the base layer.
- Implement static effects.
- Implement blending.
- Build a software preview.

### Milestone 4 — Animation

- Implement the frame-based animation system.
- Add custom gradient effects.
- Add breathing and wave effects.
- Test performance without hardware.

### Milestone 5 — Hardware integration

- Integrate the URX driver.
- Test controlled frame transmission.
- Establish safe update limits.
- Validate animation behaviour physically.

### Milestone 6 — Layered scenes

- Implement multiple independent effect layers.
- Add visibility and ordering controls.
- Add selected-key masks.
- Add blending configuration.
- Validate complete scenes on hardware.

### Milestone 7 — Extensibility

- Finalise driver documentation.
- Add optional OpenRGB integration if justified.
- Define the community device-contribution process.
- Investigate additional keyboards.

## 14. Architecture rules

1. The RGB engine must not import hardware-specific modules.
2. Device drivers must not contain GUI logic.
3. Effects must not directly send USB commands.
4. Scene files must not store device-specific USB packets.
5. Hardware capabilities must be queried rather than assumed.
6. Software preview must work without a connected keyboard.
7. Every device write must pass through the device abstraction.
8. Hardware write safety limits must be enforced by the driver.
9. Existing protocol research and captures must be preserved.
10. New hardware support must not break existing validated devices.

---

**Long-term architectural objective:** Build a reusable RGB rendering platform where lighting scenes and effects can be developed independently of the keyboard, with device-specific drivers translating the final RGB output into hardware commands.

## Engine decisions (user-approved 2026-12-05)
- **Replace** ignores opacity and fully replaces the underlying colour; **Alpha** is the partial-transparency mode. The future GUI must disable the opacity control when Replace is selected.
- The engine does not import `rgb_buffer.py` or any protocol/hardware module. A future device adapter converts the engine `Frame` into the URX-specific 384-byte buffer.
- One rendering flag, `EffectLayer.enabled` (the GUI eye icon toggles it). The base layer always exists, has no flag and cannot be disabled. A separate editor-visibility field can be added later if needed.
- `effects.py` stays inside `src/engine/` until the number and complexity of effects justify a separate package.
- Opacity is a float 0..1, quantised once to 0..255 with round-half-up.

## Recovery (device layer; offline implementation in progress)
Recovery restores a verified previous RGB state. It lives with the hardware/device layer (`src/recovery.py`), never in the compositor, and must work even if the GUI or engine crashes (neither is imported). It reuses the validated `AA 22` read and `AA 23` write group, the existing allow-list and transport safeguards. See CLAUDE.md "Recovery and failsafe". Status: **offline only; live recovery not approved.**

## Effects, coverage and runtime phase (GUI Step 2a, user-approved 2026-12-07; software only)
- **Three separate controls**: *blend mode* (how an effect colour combines with the colour below), *layer opacity* (one slider per layer, 0..255) and *per-LED coverage* (chosen by the effect per LED, 0..255; effects without coverage use 255).
- **Exact per-LED order** (`src/engine/blend.py`, `composite_pixel`, used by `compose`), after the layer mask admits the LED: (1) `B = blended(mode, under, effect)` (Replace: `B = effect`); (2) weight `w = coverage` for Replace (the opacity slider is ignored), `w = (opacity_q * coverage + 127) // 255` for every other mode; (3) `result = (under*(255-w) + B*w + 127) // 255` per channel. Coverage 0 leaves the pixel untouched in every mode; coverage 255 equals the pre-coverage behaviour exactly.
- **Effect interface**: `Effect.render(t, led_count)` (opaque, unchanged) and `Effect.render_rgba(ctx) -> EffectOutput(frame, coverage)`; `RenderContext` carries phase (cycles), per-LED positions (normalised 0..1, `None` = unknown), simulated events and `AnimationSettings`. Effects are pure and never store time.
- **Runtime state is never saved**: `RenderRuntime` (positions, phases, events) and `PhaseClock` (one float per layer id) live outside the scene. Phase policy: phase integrates `direction_sign * speed * dt / base_period`; changing speed, palette, opacity, blend, mask or effect parameters never resets it; changing direction continues from the current phase the other way; speed 0 freezes; disabled layers keep running by default (policy `run`, so re-enabling is in sync and not a restart; `freeze` holds instead); new layers start at 0; removed layers are forgotten; `reset()` zeroes all.
- **Configurable defaults** (`AnimationSettings`): base period 4 s, preview 30 fps, integer sRGB interpolation. No effect hard-codes them.
- **Metadata**: each effect class has an `EffectInfo` (display name, which layer controls apply) and `ParamSpec`s; `validate_config` is the one validator. Built-ins: static, gradient, wave, breathing, colour_cycle (`src/engine/catalog.py`).
- Spatial effects use positions only as numbers handed to the engine; a position is never used to find an LED or an offset, and an LED without a position is not painted.
