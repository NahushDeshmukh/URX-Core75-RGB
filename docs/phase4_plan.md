# Phase 4: first physical experiment, approval packet

> **POSTPONED (2026-12-05):** the user has deferred every decision in this document until the onboard Fn+Shift RGB-editing investigation (`docs/hardware.md`, `docs/HANDOFF.md` section 9) has been reviewed. Phase 4 live USB writes are **not approved and not executed**. Nothing below may be acted on yet.

**Status: NOTHING HAS BEEN SENT TO THE KEYBOARD.** This document is what must be approved before the first write.
Exact bytes of every packet: `docs/phase4_dryrun.md` (regenerate: `python -I src/dry_run.py --key Esc --color 00FF00 --include-commit --verify`).

## 1. Interface that would be opened
- Selected by criteria, never by a stored path: VID 0x36B0, PID 0x3021, `interface_number` 1, usage page 0xFF60, usage 0x61, **exactly one match required**.
- Phase 3A path (instance id changes between sessions): `\\?\HID#VID_36B0&PID_3021&MI_01#8&1ab65436&0&0000#{4d1e55b2-f16f-11cf-88cb-001111000030}`
- Any path containing `Col05` or `MI_02` is refused in code (`select_device`), and the transport also refuses to open anything else. MI_00 and MI_02 are never touched.
- Opened with `hid.device().open_path()`: read/write handle on that one collection. No feature reports, no other report IDs.
- Unknown until tried: whether Windows allows this open while URX HUB is running (a failed open is harmless). **Recommendation: close URX HUB for the test** so two programs are not writing/reading the same interface (HUB keeps its own copy of the lighting state and would overwrite ours on its next Apply). Your call.

## 2. Packet sequence (all from the captured HUB Esc update; 64-byte packets, hidapi buffer = `00` + packet)
Lock-step: send one packet, wait for its reply, validate, then the next. No loops, no retries, cap 40 packets per session.

| Step | Packets | Why |
|---|---|---|
| **1 READ** (required) | AA 10, AA 14 x2, AA 22 x7, AA 11 (11 pkts) | Read the live 384-byte buffer (AA 22) and 64-byte settings block (AA 14) so the write preserves the other 127 LEDs. All host payloads are zero (read-like). The exact group HUB sent at t=38.15 s of the capture. |
| **2 WRITE** (required) | AA 10, AA 14 x2, AA 23 x7, AA 11 (11 pkts) | Same shape as HUB's write group. AA 14 re-reads must equal step 1's read (else stop before any AA 23). AA 23 x7 carries the live buffer with **only bytes 0-2 (Esc) changed**. Observed in capture: this is the first 11 packets of HUB's write sequence. |
| 3 COMMIT (optional, off by default) | AA 10, AA 15 x3, AA 11 (5 pkts) | HUB sent this right after its write. AA 15 re-writes the settings block (byte 1: 0->1, then back to 0). Purpose UNKNOWN. Include only if step 2 alone does not change the colour/persist. |
| 4 VERIFY (optional) | same 11 packets as step 1 | Read-only; compares the device's AA 22 buffer with what was written. |

Deliberately omitted: HUB's trailing AA 10 / AA 3C (header-only, unknown purpose, appear to start another read). AA 12, 1A-20, 32, 34, 3C-3E and AA 15 (unless step 3) are blocked by the allow-list.

**Proposed test:** Esc -> `#00FF00` (green; Esc is currently `#8000FF`, so the change is obvious). Run steps 1+2 (+4 if you want read-back); look at the keyboard; decide on step 3.

## 3. Expected device responses
- One 64-byte reply per packet, 1-4 ms later (captured max 3.66 ms). Timeout 1000 ms.
- Reply bytes 0-6 = request bytes 0-6; byte 7 = `0x55`. AA 10/11 replies: payload all zero. AA 23 (and AA 15) replies echo the request payload exactly. AA 14/AA 22 replies carry data.
- This rule held for all 346 request/reply pairs of these commands in the 16 captures (tests/test_protocol.py).
- Anything else (timeout, short write, wrong length, wrong header/byte 7, missing echo, settings block changed, already-pending reports before the first packet) stops the run immediately.
- Note: 0x55 only means "device replied". Success = you see the Esc LED turn green (and the AA 22 read-back matching, if step 4 is used).

## 4. Restoration
1. After step 1 and **before any state-changing write**, the exact read-back (RGB buffer + settings block) is saved to `backups/rgb_backup_<timestamp>.json`.
2. `run_restore()` writes that buffer back using the same step-2 group, with its own typed confirmation.
3. Known-good fallback not involving this code: set Esc back to `#8000FF` in URX HUB (the state before the test). Not "Reset RGB".
4. If a run stops *during* the AA 23 chunks (after at least one chunk was accepted), the device may hold a partially updated buffer. Nothing is sent automatically (no clean-up writes). Re-sending a complete buffer (restore, or HUB's Apply) fixes it; the old aborted capture shows HUB itself simply restarts a whole sequence.

## 5. Confirmation model
Each step needs the typed text `SEND <digest>`, where the digest is the first 8 hex characters of SHA-256 over the exact bytes of that step (shown with the packets), so approval is bound to the bytes. That is one confirmation per command group (2 for the recommended run, 3 with verify), not 11 per group. If you want a confirmation for every individual packet instead, say so; it is a small change.

## 6. What is verified and what is not
- Verified offline: packet builders reproduce the captured AA 10/11/14/22/23/15 bytes exactly; validation rejects 30+ malformed variants; 78 tests pass, including fault injection (timeout, bad reply, short write, settings changed, stale input, declined confirmation) against a simulated keyboard.
- NOT verified on hardware: hidapi's report-ID handling (expected: 65-byte buffer, `write()` returns 65, wire carries 64). The first packet (AA 10) is the canary: a wrong return value or reply stops the run. If the leading `00` were mishandled the device would see at worst a mostly-zero malformed packet.
- Unknown: whether AA 23 alone (without AA 15) persists the change, whether a write is saved to flash, why the old capture aborted.

## 7. Not built yet (by design)
The live entry script (`open` -> `drain_stale` -> `run_single_key_update` with `typed_confirmation`). It is ~30 lines and will be shown to you before it is run. The dry-run CLI has no live option.
