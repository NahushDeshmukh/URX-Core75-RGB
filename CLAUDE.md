# URX Core75 SE: custom RGB controller

## START HERE (new session)
Read `docs/HANDOFF.md` first (current state, verified facts, unknowns, pending user decisions), then `docs/phase4_plan.md` and `docs/protocol.md` as needed. The user should not have to re-explain context. Nothing has been sent to the keyboard by this project's code. **Phase 4 live USB writes are not approved or executed, and the four Phase 4 approval decisions are POSTPONED** until the user has reviewed the onboard Fn+Shift RGB-editing investigation. Do not write the live entry script or ask those questions yet.

**Current status:** Phase 1 complete; Phase 3A complete; Phase 3B complete; Phase 4 offline implementation + dry-run complete; **live Stage 0 (read-only) and Stage 1 (key A write) done on hardware (Stage 1 user-reported successful, AA 23 alone worked and persisted across replug)**; Stage 2 (S -> #FFFF00, A kept, one AA 23) was run by the user and reported successful (user-reported). Any further live write needs a new, separately reviewed script and explicit approval. Details: `docs/HANDOFF.md`.

Standalone Windows app to set per-key RGB on the URX Core75 SE without URX HUB.
**Scope: RGB only.** No key remapping, macros or firmware changes unless the user explicitly asks later.

## Product Vision and Architecture
The product is named **LayerLight** (decided 2026-12-05). The long-term objective of this project is to build an open-source, layered RGB lighting platform that provides greater creative freedom than manufacturer RGB software.

Before implementing new features, read:
- `docs/project/PRD.md`: product requirements and expected user experience.
- `docs/project/ARCHITECTURE.md`: technical architecture and engineering principles.

These documents define the intended product direction. (`docs/project/ROADMAP.md` exists but is currently empty.)

Important development rules:
1. The initial supported hardware is the URX Core75 SE.
2. The RGB engine must remain independent of hardware-specific drivers.
3. Per-key base colours must remain independent of animated effect layers.
4. Multiple effects must be independently configurable and composited by the software.
5. The software preview must work without a connected keyboard.
6. Preserve validated protocol research, captures, backups and existing Stage 0-2 implementations.
7. Do not modify or replace validated hardware communication code without explicit review.
8. Do not execute hardware writes without explicit user approval.
9. Do not assume continuous RGB updates are safe until experimentally validated.
10. Architecture and repository audits must not involve hardware writes.

When a new feature is proposed, evaluate it against the PRD and architecture before implementing it.

Precedence: the Safety rules below and the evidence rules (confirmed vs user-reported vs hypothesis) still apply to everything above. The PRD/architecture are direction, not evidence: statements in them about hardware are not protocol facts unless `docs/protocol.md` records them. The architecture's proposed folder layout is a proposal; the existing flat `src/` protocol layer is validated code and is not to be moved or rewritten without explicit review (rule 7).

## Recovery and failsafe
The keyboard's safety and recoverability take priority over new lighting effects. Recovery is a prerequisite for the first
experimental hardware animation (not for building the GUI/preview, which never touches the keyboard).
- Purpose: restore the **RGB buffer** to the original Stage 0 baseline `backups/rgb_backup_20261205_090749.json` (raw-file SHA-256 `2da2b3de...575f`, **immutable**). It is NOT a factory reset, firmware operation or memory erase; no undocumented commands.
- Code: `src/recovery.py` (**offline implementation only; live recovery is NOT approved, NOT exposed, never run on the keyboard**). Recovery write digest pinned `11407522`; read/verify `744db02f`. Allow-list {AA 10, 11, 14, 22, 23}, cap 33, no AA 15, no retry, no loops, never automatic.
- Rules: fresh read first; refuse if the 64-byte settings block differs from the baseline; show every differing LED; user types the exact differing-LED count AND `SEND <digest>`; fresh pre-recovery backup before the first write; after the write a fresh read must equal the baseline byte for byte (acknowledgements prove nothing); on any failure stop and say the device may be in a partial state.
- Keep four things separate: original baseline, latest pre-write backup, current keyboard state (always a fresh read), last known applied state (append-only ledger `backups/recovery_ledger_NNNN_*.json`, new files only).
- Recovery must not import `src.engine` or `gui`, and the engine must not import recovery (tested).
- Manual fallbacks that need no code: URX HUB, onboard Fn+Shift editing (15-colour palette only).

## Hardware (identify by descriptor, never by address)
- USB VID 36B0, PID 3021, bcdDevice 0104. The USB device address changes between sessions (seen: 7, 9).
- Verified from captures (config descriptor): interface 0 = boot keyboard (EP 0x81 IN); interface 1 = HID, EP 0x82 IN + EP 0x03 OUT, 64 B; interface 2 = HID, EP 0x86 IN + EP 0x07 OUT, 64 B.
- Phase 3A (live, read-only): the captured RGB traffic maps to **MI_01** (usage page 0xFF60, usage 0x61, report ID 0, 64 data bytes; hidapi buffers need a leading 0x00 -> 65 bytes). **MI_02&Col05** (0xFF00, report ID 5) is a different interface and NOT the RGB path; never write to it. Select the path by VID/PID + interface_number 1 + usage page 0xFF60, never by path string or USB address.
- Phase 3B (raw descriptor captured): MI_01 = 34-byte vendor descriptor, 64 B in/out, no report ID, no feature report. A normal Esc update in HUB is a full 7-chunk AA 23 write wrapped in AA 10/AA 14/AA 11/AA 15 commands (see `docs/protocol.md`). `URX_ESC_RGB_TEST.pcapng` is an aborted capture; ignore it as evidence of partial writes.
- Phase 4 (offline build done, NO live write yet): `src/protocol.py` (pure builders/validators), `src/rgb_buffer.py`, `src/key_mapping.py` (`physically_confirmed`: Esc, A, S; other keys are refused), `src/hid_device.py` (guarded MI_01 transport, `hid` imported lazily), `src/controller.py` (read-modify-write steps, typed `SEND <digest>` confirmation per step, backup, restore), `src/dry_run.py` (prints packets; has no live option). Approval packet: `docs/phase4_plan.md`. The live entry script does not exist yet; write it only after the user approves the plan, and show it first.
- Onboard RGB editing (**USER-OBSERVED only, no capture yet; protocol unknown**): Fn+Shift enters editing mode (Caps Lock and Windows keys blink white), clicking a key cycles its colour through 15 states (FF0000, FF5500, FFAA00, FFFF00, AAFF00, 00FF00, 00FFAA, 00FFFF, 00AAFF, 0000FF, AA00FF, FF00FF, FF00AA, FEFEFE, 000000=off), Fn+Shift exits. Details and open questions: `docs/hardware.md`. Never present any of this as protocol-confirmed.
- Verified key offsets: Esc 0 (capture-confirmed and physically confirmed by the user), A 135 and S 138 (physically confirmed by the user through Stage 1/2, USER-REPORTED), R 99 (capture-supported only, new finding), others in `docs/key_mapping.md`.
- Phase 3A tooling: `src/hid_enumerate.py` is read-only by design (guarded by a test); keep it that way. Run: `python -I -c "import sys; sys.path.insert(0,'.'); from src.run_phase3a import main; main()"`.

## Safety rules (strict)
1. Never send arbitrary HID commands, and never send guessed or unverified packets (including any AA 23 packet).
2. No firmware flashing or modification. Never write to both HID interfaces indiscriminately.
3. Never change Windows driver settings or disable security features.
4. No continuous USB write loops. Never use Reset RGB in automated testing.
5. Never modify or overwrite files in `captures/`. They are the source of truth. Open them `rb` only.
6. Everything up to and including Phase 3 is offline / read-only. Live writes happen only through the reviewed, pinned Stage scripts and **only after the user's explicit per-stage approval** (Stage 1 and Stage 2 were approved and done; **nothing further is approved**). Ask the user before ANY USB write (reads via hidapi are also OUT packets), and only after the protocol is validated. Stop after a failed or unexpected update.
7. Do not claim a physical keyboard test succeeded unless the user confirms it.

## Working rules
- Small, reviewable steps. Explain important technical decisions. Present a plan before large changes.
- Do not invent protocol details. Never force results to match earlier notes: historical offsets are hypotheses until the captures support them, and an earlier finding may be wrong.
- Keep confirmed facts and hypotheses separate in `docs/protocol.md`. Update it whenever a fact changes.
- Keep a development log in `docs/experiments.md`.
- Don't assume files exist: check the directory and report missing ones.
- Protocol layer (`src/`) stays separate from the GUI (`gui/`). Avoid unnecessary dependencies (Phase 1 is stdlib + pytest).
- Write automated tests for packet parsing and RGB reconstruction. Run: `python -m pytest -q`.
- Run analysis: `python -I -c "import sys; sys.path.insert(0,'.'); from analysis.run_phase1 import main; main()"` (writes only `docs/phase1_report.md`).
- User knows basic C/Java and is learning: explain non-obvious things briefly.

## Standing habits (set by the user, 2026-12-05; follow without being asked)
1. **After every major milestone** update `docs/HANDOFF.md` (and the dev log `docs/experiments.md`) and tell the user what changed.
2. **After every new capture**: preserve the original (never modify), and add a row to `docs/capture_register.md` with filename, SHA-256 and the experimental conditions *as stated by the user* (HUB open/closed, key presses in order, what was seen). If conditions were not given, record UNRECORDED and ask; do not guess. Check for new files in `captures/` at the start of each session.
3. **After every protocol discovery** update `docs/protocol.md` with the evidence (file, packet numbers or test) and a confidence level (PROTOCOL-CONFIRMED / USER-OBSERVED / HYPOTHESIS).
4. **Before every hardware write**: get explicit user approval of the exact packet sequence (show the packets, why each is sent, expected replies, restore plan, interface). Prior approval of one write never covers another.
5. **Before the user changes sessions** (or when asked, or when context is nearly full): produce an updated `docs/HANDOFF.md`, show the user the changes and a per-file summary.

## Phases
1. Capture analysis (offline), **done, see `docs/phase1_report.md`**
2. Protocol spec (`docs/protocol.md`, `docs/key_mapping.md`)
3. Read-only HID enumeration (no writes), **3A done, see `docs/phase3a_report.md`**
4. Safe write prototype: one key first, explicit user confirmation per write. **Offline build + dry-run done; Stage 0 read and Stage 1 write (A) and Stage 2 write (S) done on hardware (both user-reported)**
4b. (next, offline) Passive capture + analysis of the onboard Fn+Shift RGB editing; user records, Claude analyses
5. PySide6 GUI (only after the protocol layer is validated)
6. Windows executable (no Python install needed)

## Layout
`captures/` originals (never modify; hashes and conditions in `docs/capture_register.md`) · `analysis/` pcap parser, reconstructor, diff, descriptor decoder, runners · `docs/` · `src/` protocol layer (Phase 3A/4) · `gui/` (later) · `backups/` (created by a live run) · `tests/`
