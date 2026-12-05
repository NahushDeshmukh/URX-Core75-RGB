# LayerLight — Product Requirements Document (PRD)

**Name:** LayerLight (confirmed by the user 2026-12-05; earlier working title "OpenRGB Studio" dropped)  
**Project type:** Open-source, desktop RGB lighting platform  
**Initial hardware:** URX Core75 SE  
**Initial platform:** Windows 11  
**Status:** Initial product definition — Version 0.1

---

## 1. Product vision

Build an open-source RGB lighting platform that gives users creative freedom over their keyboard lighting, beyond the limitations imposed by manufacturer software.

Users should be able to configure individual key colours, create custom animated effects, combine multiple lighting layers, and save complete lighting scenes.

The application should eventually support multiple keyboard manufacturers through a modular hardware-driver architecture.

## 2. The problem

Manufacturer RGB applications frequently offer two separate experiences:

- Individual per-key RGB customisation.
- Predefined lighting effects such as rainbow, breathing, reactive lighting and waves.

However, these features are often restricted from working together.

For example, a user may be able to assign a different colour to every key but lose access to the manufacturer's animated effects. Alternatively, selecting an animated effect may restrict the user to a rainbow palette or one solid colour.

This project aims to remove that restriction.

## 3. Core product principles

1. Per-key colours must remain independently configurable.
2. Effects must not destroy the user's base colour configuration.
3. Multiple effects must be independently enabled, disabled and configured.
4. Users must be able to change the order in which effects are blended.
5. Effects must support the entire keyboard or selected keys.
6. Complete lighting scenes must be saveable and reusable.
7. Hardware communication must remain independent of the RGB engine.
8. Hardware writes must be validated and safe.

## 4. Target users

- Mechanical keyboard enthusiasts.
- Users dissatisfied with manufacturer RGB software.
- Users who want advanced per-key customisation.
- Users who want layered and animated lighting effects.
- Open-source contributors interested in supporting additional keyboards.

## 5. Core functional requirements

### 5.1 Keyboard editor

The application must provide a visual representation of the connected keyboard.

Users should be able to:

- Select an individual key.
- Select multiple keys.
- Select rows, groups or regions.
- Assign a colour using a colour picker.
- Enter HEX and RGB values.
- Copy and paste key colours.
- Apply one colour to selected keys.
- Clear or reset selected keys.
- View the current colour of each key.

The visual keyboard layout must be independent of the physical LED index mapping.

### 5.2 Base lighting layer

The base layer represents the user's manually configured per-key colours.

Requirements:

- Each LED can have its own colour.
- The layer can be independently enabled or disabled.
- Changes to effect layers must not erase base-layer data.
- The base layer must be saved as part of the lighting scene.

### 5.3 Effect layers

Users must be able to create multiple independent effect layers.

Each layer should eventually support:

- Name.
- Visibility toggle.
- Effect type.
- Colour palette.
- Affected keys or regions.
- Speed.
- Direction.
- Opacity.
- Blend mode.
- Layer ordering.

Users should be able to add, remove, duplicate, rename and reorder layers.

### 5.4 Initial effect library

The application should progressively support:

- Static colour.
- Breathing.
- Rainbow wave.
- Custom gradient wave.
- Colour cycle.
- Reactive key lighting.
- Ripple effects.
- Custom gradients.

Effects should support user-defined colours rather than being restricted to manufacturer presets.

### 5.5 Layer blending

The rendering engine should combine the base layer and active effects into one final RGB value per LED.

Initial blend modes to investigate and implement:

- Replace.
- Alpha blend.
- Additive.
- Multiply.
- Screen.

The exact visual behaviour of each mode must be documented.

### 5.6 Selective effects

Users should be able to apply effects to:

- The entire keyboard.
- Selected keys.
- Rows.
- Columns.
- Defined key groups.

An effect must not modify the saved base colours merely because it is temporarily active.

### 5.7 Profiles and scenes

Users should be able to:

- Create a lighting scene.
- Save it.
- Load it.
- Duplicate it.
- Rename it.
- Export it.
- Import a shared scene.

A scene must preserve the base layer, effect layers, layer order, palettes, parameters and affected-key selections.

### 5.8 Device management

The application should:

- Detect supported connected keyboards.
- Display device information.
- Identify the active hardware driver.
- Display connection status.
- Avoid sending commands to unsupported devices.
- Allow users to select a supported device.

## 6. Non-functional requirements

### Performance

- The interface should remain responsive during animations.
- Rendering should be separated from GUI event handling.
- Hardware update frequency must respect the device's validated capabilities.
- Unnecessary USB traffic should be avoided.

### Reliability

- A failed device communication must not crash the GUI.
- Hardware errors must be reported clearly.
- Device disconnection must stop further writes.
- The application must not silently overwrite user configurations.

### Safety

- Only validated device protocols may be used.
- Unknown commands must be refused.
- Device-specific write limits must be enforced.
- No firmware modification or flashing is part of the initial scope.
- Animation streaming must not begin until its safety and persistence behaviour have been investigated.

### Portability

The initial application targets Windows 11.

The architecture should avoid unnecessary Windows-specific dependencies in the RGB engine so that future Linux support remains possible.

## 7. Initial release scope

The first usable release should focus on the URX Core75 SE.

It should provide:

1. Device detection and connection.
2. Complete validated LED mapping.
3. Visual per-key RGB editor.
4. Multi-key colour selection.
5. Base lighting layer.
6. Save and load profiles.
7. A preview system.
8. Initial custom effect support, subject to hardware update-rate validation.

Multiple layers must be part of the architecture from the beginning, even if the first implementation supports only a limited number of effect types.

## 8. Future scope

The following are long-term goals, not promises for the first release:

- Additional keyboard manufacturers.
- Community-developed hardware drivers.
- Audio-reactive effects.
- Advanced reactive lighting.
- Keyboard shortcut-based control.
- Automatic profile switching.
- Plugin ecosystem.
- Linux and other desktop platforms.

## 9. Out of scope initially

- Key remapping.
- Macro recording.
- Firmware flashing.
- Firmware modification.
- General keyboard configuration unrelated to RGB.
- Unsupported hardware writes.

## 10. Success criteria

The project will have achieved its first major milestone when a user can:

1. Open the application and connect the URX Core75 SE.
2. Assign custom colours to individual keys.
3. Save a base lighting configuration.
4. Add a custom-colour animated effect.
5. Enable and disable that effect without losing the base configuration.
6. Add another independent effect.
7. Change layer order and blending.
8. Save and reload the complete lighting scene.

The final result must be verified on physical hardware, not just in the software preview.

---

**Product philosophy:** The user owns the lighting experience. The manufacturer should not dictate which colour combinations or effects can coexist.