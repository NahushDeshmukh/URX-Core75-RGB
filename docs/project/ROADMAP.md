# LayerLight roadmap

Source: `PRD.md` and `ARCHITECTURE.md` (section 13 milestones), reordered by what can be done today. Nothing below is implemented
unless the Status column says so. Hardware gate = every step that sends data to the keyboard needs the user's explicit approval of the
exact packets first (CLAUDE.md safety rules); read-only work and offline work need none.

| # | Milestone | Depends on | Hardware gate | Status |
|---|---|---|---|---|
| 0 | Protocol research and validated writes (Phase 1-4, Stage 0-2) | none | done with approvals | Done (Stage 1/2 results are user-reported) |
| 1 | **Foundation, offline**: RGB engine (frame, base layer, effect layers, compositor, blend modes), scene/layer models, JSON scene storage with schema version, device-profile concept (physical key / logical LED / buffer index) | 0 | none (offline) | **Step A engine core completed** (`src/engine/`). **Step B scene models + JSON storage implemented offline** (`src/models/`, `src/storage/`; save/load/list/rename/delete, atomic save, schema version + migration hook; pending the user's review); **Step C device profile implemented offline** (`src/devices/`: separate key identity / LED index / buffer offset / visual layout / evidence; Esc, A, S confirmed, other mapped keys capture-supported, visual layout still empty; **approved**; per-device buffer translation; app default storage with device check; GUI blocked only on the user's keyboard layout reference) |
| 1b | **Recovery / failsafe** (prerequisite for the first experimental hardware animation, not for building the GUI): restore the original baseline RGB buffer with verified read-back | 0 | none for the offline implementation; **live recovery needs separate explicit approval** | **Offline implementation in progress** (`src/recovery.py`, tests, dry-run only). **Live recovery NOT approved; never run on the keyboard** |
| 2 | **Mapping validation (Stage 3)**: confirm which key every buffer offset drives, in reviewed batch writes; full LED mapping; restore tooling | 0 | **Yes, each write batch separately approved** (plus a reviewed restore path first) | Not started; plan not yet written. Only Esc, A, S are confirmed; other keys are capture-supported only |
| 3 | **Preview-only GUI** (**GUI Step 1 implemented offline 2026-12-06, pending the user's review**: keyboard view from the reference-image-derived layout, selection, colour picker, undo/redo, scenes, layer panel; no hardware): main window, keyboard view, per-key and multi-key colour selection, HEX/RGB input, layer panel, profile save/load, software preview from the engine | 1 (engine, models, storage); layout data file independent of the LED mapping (PRD 5.1) | none (no device) | GUI Step 1 approved 2026-12-07. **GUI Step 2 (effects editor + animation preview) planned in `GUI_STEP2_PLAN.md`, approved 2026-12-07. **Step 2a (engine: coverage, phase, positions, metadata, 4 effects) committed `9a13a7d`. **Step 2b (models, registry, session, animated preview; schema v1 unchanged) done. **Step 2c (animated preview, effect panel, palette editor, transient drag edits) approved and committed `f0cf923`. **Step 2d (simulated key presses: reactive flash with decay and trail) done, uncommitted, awaiting review** |
| 4 | **Static scene on hardware**: device abstraction + URX driver wrapping the existing validated transport; apply one final frame; read-back; backup/restore in the app | 1, 2 (full mapping), 3 | **Yes**: driver keeps the existing command allow-list; AA 15 stays excluded; each live path reviewed and approved | Not started |
| 5 | **Animation research, then animation** (after 1b live recovery is approved and verified): controlled experiments on repeated AA 23 writes, safe update rate, persistence/flash-wear behaviour; only then frame-based animation streaming; first real animated effects (breathing, wave, gradient) | 1, 4 | **Yes**: no continuous write loop until a reviewed experiment validates it (CLAUDE.md rule 4, PRD safety). **Requires verified live recovery first.** | Not started. **Hardware animation NOT approved.** Unknown: safe update rate, whether writes touch persistent memory |
| 6 | **Layered scenes on hardware**: multiple independent effect layers, ordering, selected-key masks, blend configuration, full scenes validated on the physical keyboard | 3, 5 | **Yes** (same gate as 5) | Compositor and layer model exist offline; hardware validation not started |
| 7 | **Extensibility**: driver documentation, contribution process, optional OpenRGB integration if justified, additional keyboards | 4 | per new device | Not started; PRD lists these as long-term, not promises |

## Dependencies in one line
Engine (1) -> GUI preview (3) -> hardware static apply (4) -> animation research (5) -> layered scenes on hardware (6).
Mapping validation (2) runs in parallel with (1) and (3) and must finish before (4), because the editor needs the full LED mapping.

## First-release success criteria (PRD section 10, must be verified on physical hardware, not only in the preview)
1. Connect the URX Core75 SE. 2. Assign colours to individual keys. 3. Save a base configuration. 4. Add a custom-colour animated effect.
5. Toggle that effect without losing the base. 6. Add a second independent effect. 7. Change layer order and blending. 8. Save and reload the whole scene.

## Open decisions (need the user)
- PySide6: approval to add it to `requirements.txt` and install it (milestone 3).
- Stage 3 shape: keys per batch, fixed pinned scripts vs a data-driven reviewed batch tool, and a reviewed restore script before the first batch.
- (Decided 2026-12-05: Replace ignores opacity; one `enabled` flag; engine independent of `rgb_buffer.py`; effects stay in `src/engine/`; opacity 0..1 rounded half up.)
- Live recovery: separate approval of the reviewed `src/recovery.py` before any hardware use; a reviewed read-only Stage 0 re-run is proposed to capture the post-Stage-2 state.
- Persistence: whether AA 23 data is flash or RAM-with-power is unknown (USB replug may not cut power).
- Where the proposed `src/app` and `src/devices` packages go relative to the existing flat `src/` (no existing file is moved). `src/models` and `src/storage` now exist (Step B).
- Step B: default scenes folder location (the storage class takes any folder; none is chosen yet), and whether scenes should reference the device layout/profile by id (field exists, optional).

## Out of scope (PRD section 9)
Key remapping, macros, firmware flashing or modification, non-RGB keyboard configuration, writes to unsupported hardware.
