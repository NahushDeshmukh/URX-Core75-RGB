# First-write readiness review (requested as "Phase 5 readiness", 2026-12-05)

> Naming note: `CLAUDE.md` calls the GUI "Phase 5" and the first live write "Phase 4". This document is the readiness review for the **first controlled live write (Phase 4 live step)**. No GUI work is implied.
>
> **Update 2026-12-05: Stage 0 and Stage 1 have since been run (Stage 1 user-reported successful); see `docs/HANDOFF.md`. Header as written then:** **Status: NOTHING HAS BEEN SENT TO THE KEYBOARD. The HID device was not opened. No live script exists.** Phase 4 live writes are still NOT approved. This is a review for the user to read before deciding.
> Evidence labels: **[CONFIRMED]** = reproduced from captures / repo tests; **[USER-OBSERVED]**; **[UNVERIFIED]** = needs hardware.

## 1. What is already verified

### Protocol (from captures) [CONFIRMED]
- **Write group = `AA 10, AA 14 x2, AA 23 x7, AA 11`.** `write_rgb_step()` output is **byte-for-byte identical to all 18 complete HUB write groups** in the 17 non-aborted HUB captures (header, offset, length, padding, buffer). New regression test: `tests/test_captured_write_groups.py` (80 tests now pass; the 78 old ones unchanged).
  - Headers: `AA 23 off_lo off_hi len_lo len_hi 00 00`; chunks (offset, length) = (0,56) (56,56) (112,56) (168,56) (224,56) (280,56) (336,48); bytes after the payload are zero.
  - `AA 10`/`AA 11`: `AA cmd` + 62 zero bytes. `AA 14` requests: offsets 0 (len 56) and 56 (len 8), zero payload.
- **Lock-step**: in the HUB start-up + Esc capture all 790 AA packets strictly alternate OUT, IN, OUT, IN. HUB never has two requests in flight.
- **Replies**: every one of the 126 captured `AA 23` replies (all HUB captures) echoes bytes 0-6 and the whole payload, with byte 7 = `0x55`. Reply latency max 3.66 ms. `0x55` means "device replied", **not** "colour applied".
- **Read path works the same as the write path's read**: HUB start-up (verified read-only in 4 captures: 0 `AA 23`, 0 `AA 15`, all host payloads zero) sends `AA 10, AA 14 x2, AA 22 x7, AA 11`, which is exactly `read_state_step()`.
- **Buffer meaning**: 384 B = 128 R,G,B triplets. **New (2026-12-05, `ONBOARD_A_RED_HUB_READBACK`)**: an onboard edit of A changed only offset 135 `0000FF -> FF0000` in the buffer `AA 22` returns, so that buffer is the live per-key colour table (single before/after pair).
- **Key A = offset 135**: capture-supported (A_RGB_SEQUENCE: three HUB writes changed only 135) **and** now corroborated physically: the user selected A onboard, A showed red, and offset 135 read `FF0000`. See fix F1.
- **Windows HID lengths (Phase 3A, `HidP_GetCaps`)**: MI_01 input/output report byte length 65 = report ID 0x00 + 64 data bytes, no feature report, no report IDs. [CONFIRMED by read-only enumeration]

### Code safety properties [CONFIRMED by tests, fake `hid` module]
Select exactly one MI_01 (0xFF60/0x61) collection, refuse Col05/MI_02; allow-list (AA 15 only with explicit opt-in); re-validation of every packet right before `write`; packet cap 40; strict lock-step; timeout / short write / bad reply stop immediately, no retry; settings-block-changed check before the first `AA 23`; stale-input check; backup saved before the first state-changing write; typed `SEND <digest>` per step; `hid` imported lazily; dry-run and controller never import `hid`.

## 2. What remains unverified
1. **Everything that needs the physical device** (the project has never written): `hid.write` return value (expected 65), that the 64 data bytes reach EP 0x03, reply timing under hidapi, `hid.read` length (expected 64, code also tolerates 65 with leading 0).
2. **Whether `AA 23` alone changes the LED.** All 18 captured writes were followed by `AA 11, AA 10, AA 15 x3, ...` (18/18), so there is **no capture evidence either way** about whether `AA 15` is needed to apply or save. The only physical confirmation (Esc -> `#8000FF`) was a full HUB sequence including `AA 15`.
3. Whether an `AA 23` write is volatile or persistent; whether the onboard edit is (persistence experiment, section 7).
4. Whether Windows lets a second program open MI_01 while HUB runs, and whether HUB overwrites our write (plan: HUB closed).
5. Meaning of `AA 14`'s 64-byte block and of `AA 15` (byte 1 0->1->0). Why HUB re-reads `AA 14` twice.
6. Whether the device accepts arbitrary RGB (HUB captures show `8000FF`, `00FF55`, `55FF00`, `AA00AA`: yes via HUB) and `FF FF FF` (white is stored as `FE FE FE`; not needed for the first test).
7. Behaviour if a write stops half-way (partial buffer) [no evidence; mitigated by the restore path].
8. Key identities other than Esc and A.

## 3. Review of the existing implementation
| Module | Finding |
|---|---|
| `src/protocol.py` | Agrees with captures (see section 1). Pure, no I/O. Allow-list, layout, padding, step shapes enforced. No change needed. |
| `src/rgb_buffer.py` | Immutable 384 B buffer; `with_color` replaces one triplet; fine. |
| `src/hid_device.py` | Correct for the verified descriptor: `00` + 64 B write buffer, `read(65, 1000 ms)`, tolerates 64 or 65 byte reply, per-session cap 40 (a full run uses 33). Open uses `open_path` on the single matching collection. Open concerns listed in section 5. No change required for correctness. |
| `src/controller.py` | Flow is sound: read -> backup -> modify one triplet -> write -> optional verify; refuses if the colour is unchanged; aborts before the first `AA 23` if the two `AA 14` replies differ from the read. Note: the **post-write verify is a separate `AA 22` group** (not the `AA 23` replies), good. |
| `src/key_mapping.py` | **Blocks A**: `lookup("A")` raises because only Esc is `physically_confirmed`. See F1. |
| `src/dry_run.py` | Prints packets only; no live option; base buffer is an offline fixture. Unchanged. |
| live entry script | **Does not exist** (by design, until approval). It must be shown to the user before it is run. |

### Fixes needed before the first live write ("READY AFTER SPECIFIC FIXES")
- **F1 (decision + 1-line code change, needs your approval):** `key_mapping.KEYS["A"]` is `physically_confirmed=False`, so the controller refuses A. Evidence now exists that A = offset 135 (capture + your onboard observation + read-back). Either (a) approve promoting A with that evidence recorded in `docs/key_mapping.md`, or (b) run the first write on Esc (already confirmed, currently `#8000FF` in the baseline buffer). Not changed yet.
- **F2 (new code, written only after approval, shown first):** a small live entry script with the staged flow in section 4, no retries, no loops, no option to send arbitrary packets, no AA 15 unless a separate later approval. Must not be run by Claude without your typed confirmations.
- **F3 (document, no code):** record in the approval that `AA 23` without `AA 15` is an experiment, not a known-good sequence (section 2.2), and that a non-changing LED means STOP, not "add AA 15 automatically".
- **F4 (small hardening, optional, offline):** have the live script print the hidapi-reported `write()` return and reply length for the log; already logged by `Mi01Transport.log`, so only the printing is missing.

## 4. Exact proposed first-write sequence (two separately approved stages)

Interface: VID 36B0 / PID 3021 / `interface_number` 1 / usage page 0xFF60 / usage 0x61, exactly one match, path chosen at runtime. EP 0x03 OUT, EP 0x82 IN. HUB closed. Keyboard otherwise idle. Lock-step, 1000 ms timeout, no retries.

**Stage 0: read-only first contact (11 packets).** Send `read_state_step()`: `AA 10`, `AA 14` (0,56), `AA 14` (56,8), `AA 22` x7 (offsets 0..336), `AA 11`. These are OUT packets but carry all-zero payloads and are exactly what HUB sends at start-up (read-only verified). Purpose: prove hidapi mechanics (write returns 65, replies 64 bytes, byte 7 = 0x55) and take the first live backup. Then **stop** and compare: A should read what the keyboard shows (last known red `FF0000`, unless you changed it).

**Stage 1: single-triplet write (11 packets + 11 verify), only after reviewing Stage 0.**
1. Re-read (Stage 0 buffer is used; a fresh read group is `AA 10, AA 14 x2, AA 22 x7, AA 11` again if the script starts a new session). Save the full 384 B + 64 B settings to `backups/rgb_backup_<time>.json` **before** any `AA 23`.
2. Choose the test colour: **`#00FFAA`** (aquamarine) unless A already has it. Reason: not in any palette colour currently in the baseline buffer census and clearly different from red/blue; the script must refuse a colour already present on the target key (existing check) and I will warn if the colour appears on any other key.
3. Modify only offset 135-137 (A). All other 381 bytes are the live-read bytes.
4. Write group (shape identical to the 18 captured groups):

| # | Packet | Header (hex) | Notes |
|---|---|---|---|
| 1 | `AA 10` | `aa 10 00 00 00 00 00 00` + zeros | begin |
| 2 | `AA 14` | `aa 14 00 00 38 00 00 00` + zeros | settings re-read, chunk 0 (56) |
| 3 | `AA 14` | `aa 14 38 00 08 00 00 00` + zeros | chunk 1 (8); both replies must equal Stage-0's `AA 14` or STOP before any AA 23 |
| 4-10 | `AA 23` x7 | offsets 0, 56, 112, 168, 224, 280, 336 = `aa 23 00 00 38 00 00 00`, `aa 23 38 00 38 00 00 00`, `aa 23 70 00 38 00 00 00`, `aa 23 a8 00 38 00 00 00`, `aa 23 e0 00 38 00 00 00`, `aa 23 18 01 38 00 00 00`, `aa 23 50 01 30 00 00 00` | payload = live-read buffer with only bytes 135-137 (A) = `00 FF AA`; offset 135 lies in the third chunk (offset 112, bytes 112-167); the other six chunks are byte-identical to the read-back |
| 11 | `AA 11` | `aa 11 00 00 00 00 00 00` + zeros | end |

The exact bytes are printed by the live script and confirmed by digest before sending (the dry-run prints the same shape from an offline fixture).

5. Each reply: bytes 0-6 equal the request, byte 7 = `0x55`, `AA 10/11` payload zero, `AA 23` payload echoed. Anything else: stop.
6. **Verify**: second read group; reconstructed buffer must equal the intended one exactly (only A changed). Then **you** confirm A's LED visually.

**Not sent:** `AA 15`, `AA 3C`, any trailing `AA 10`, `AA 12/1A-20/32/34/3E`. If A does not change (or reverts), the run ends; whether to add `AA 15` is a new, separately approved decision.

## 5. HID transport risks
| Risk | Status / mitigation |
|---|---|
| 65 vs 64 byte buffer | Windows caps say 65 incl. report ID; code writes `00`+64 and expects `write()` == 65. **Unverified on hardware**; Stage 0 tests it with read-only packets first. A wrong return value stops the run. |
| Report ID | Interface has no report IDs (ID 0). `read(65)` may return 64 bytes (ID stripped) or 65; both handled. Any other length/first byte stops. |
| Wrong collection | Selected by VID/PID/interface 1/0xFF60/0x61, exactly one, path must contain `MI_01`; Col05/MI_02 refused. |
| HUB running | Windows may allow two opens; HUB could then read/overwrite. **Plan: close HUB and check it is not in the tray.** The stale-input check aborts if reports are already pending. |
| Timeouts / short reads | One exchange = one write + one read (1000 ms, ~270x the 3.66 ms max). Timeout, empty, short or malformed reply stops immediately. No retry, no auto clean-up. |
| Partial `AA 23` | If a stop occurs after some chunks, the device may hold a partly updated buffer; recover with the separately confirmed restore (section 6). |
| Unsolicited reports | None seen in captures (strict lock-step); if any arrive, the run stops. |
| Windows driver / permissions | No driver changes are made. Opening a vendor HID collection normally needs no admin rights [UNVERIFIED]. A failed open is harmless. |

## 6. Backup and recovery
1. Stage 0/1 reads the full state and writes `backups/rgb_backup_<timestamp>.json` (384 B RGB + 64 B settings, hex) **before** the first `AA 23`. The folder is created by the live run; refuses to overwrite.
2. Recovery A: `run_restore()` writes the backed-up buffer with the same write group, own typed confirmation.
3. Recovery B (no code of ours): set A back in **URX HUB** or by the onboard Fn+Shift editing (user-observed; A is cycled with clicks). Never use "Reset RGB".
4. Before the run, note A's current colour by eye and keep a copy of the baseline capture buffer (`ONBOARD_A_BASELINE_HUB_READBACK.pcapng`, A `0000FF`; latest known A is `FF0000`).
5. If the keyboard behaves oddly at any point: stop, unplug/replug, open HUB, and check the colours. Nothing in this procedure touches firmware, settings (`AA 15`) or other interfaces.

## 7. Persistence experiment (passive: no code, no writes by us)
Question: does an onboard RGB edit survive unplugging and replugging the keyboard?
1. HUB closed. Start USBPcap/Wireshark on the root hub **before** step 4 so re-enumeration is recorded too.
2. Using Fn+Shift, set A to a colour that differs from what the previous read-back showed (e.g. leave A red `FF0000`), exit editing, and **confirm by eye and note the colour**.
3. (Optional control) note the colour of one untouched key, e.g. Esc.
4. Unplug the USB cable, wait ~10 s, replug. Keep Wireshark running.
5. Without touching any key, look at the keyboard: write down what A (and Esc) show right after replug.
6. Open URX HUB with the capture running, wait for the keyboard view to load, do not change anything, keep capturing ~10 s, stop.
7. Name it `ONBOARD_A_PERSISTENCE_REPLUG_HUB_READBACK.pcapng` and tell me: A's colour before unplug, after replug, whether HUB was closed throughout, whether the cable (not just HUB) was unplugged.
8. I analyse: A's triplet in the `AA 22` read-back vs the pre-unplug value and vs the earlier baseline; expect either **persisted** (A still the edited colour) or **reverted/reset** (A = something else); other triplet changes reported.
Optional follow-up only if useful: repeat after a power-off of the PC USB port. Interpretation limits: it tells about the onboard edit, **not** about `AA 23` writes (that needs a later approved write test).

## 8. Final checklist: must be approved before the first live write
- [ ] You have reviewed this document and the exact packets (`python -I src/dry_run.py --key Esc --color 00FFAA --verify` prints the shape; the live packets use the live buffer).
- [ ] **Decision F1:** A promoted to `physically_confirmed` with the recorded evidence, or the first test uses Esc.
- [ ] Test colour approved (proposed `#00FFAA`) and key approved (A offset 135).
- [ ] Stage 0 (11 read-like packets, all-zero payloads) approved as a separate step; I report before Stage 1.
- [ ] Stage 1 approved separately: 11 write packets + 11 verify packets, no `AA 15`.
- [ ] Decision F3: if A does not change, we stop; adding `AA 15` is a new request.
- [ ] URX HUB fully closed (also from the tray) and no other app using the keyboard's RGB.
- [ ] The live entry script has been written, **shown to you**, and approved (F2); it has no retries/loops/arbitrary-packet option.
- [ ] You will type the `SEND <digest>` confirmation for every step and watch the keyboard.
- [ ] Backup folder understood (`backups/`), recovery A/B understood.
- [ ] You confirm the physical result yourself; I will not claim success otherwise.

## 9. Verdict
**READY AFTER SPECIFIC FIXES** (F1 decision, F2 script, F3 wording; F4 optional). The packet sequence and validators agree with every relevant capture, and the code is conservative. The remaining risks are hardware-only unknowns (hidapi mechanics; whether `AA 23` without `AA 15` is enough), which the staged plan and stop rules are designed to expose safely.

## 10. User decisions (2026-12-05) and Stage 0 preparation
Decisions: **F1** A promoted to confirmed, evidence source preserved (onboard edit + matching AA 22 read-back at offset 135; `KeyInfo.evidence`, `docs/key_mapping.md`). **F2** the live script may be *prepared for review*; it must not be executed and the HID device must not be opened. **F3** `AA 15` stays excluded from the first test; if `AA 23` alone does not give the expected result: stop and report, never auto-send `AA 15`. **F4** logging of HID write return values, reply lengths, timeouts and packet-level diagnostics is required.
**Authorised now: preparation and review of Stage 0 only.** Stage 1 is NOT authorised and **no Stage 1 script has been written**.

### Prepared (offline only; not run against hardware; HID never opened)
- `src/live_stage0.py`: Stage 0 read-only first contact. Default = dry (prints the 11 packets, imports no `hid`). `--live` needs two typed confirmations (`HUB CLOSED`, then `SEND 744db02f`), opens only MI_01, sends the 11 read packets in lock-step, reconstructs the 384 B buffer + 64 B settings block, saves `backups/rgb_backup_<time>.json` and `backups/stage0_diag_<time>.txt`, prints the full buffer and every known key's colour, and always closes the device (`finally`).
- Structural guarantees (tests: `tests/test_live_stage0.py`): the transport is built with allow-list `{AA 10, AA 11, AA 14, AA 22}`, so `AA 23`, `AA 15` and anything else are refused *before* `hid.write`; packet cap 11; one request -> one reply; no retry; the first anomaly (timeout, short write, malformed/unexpected reply, pending stale input) stops the run, and an incomplete read writes **no** backup; the module has no write-packet builders.
- F4 diagnostics: `Mi01Transport.diag` records per exchange: sequence number, command, buffer length, `hid.write` return value, reply length, elapsed ms, timeout, outcome (including failures). Printed in the run output and saved with the backup.
- Exact Stage 0 packets (64 B each, hidapi buffer = `00` + packet; payload bytes 8-63 all zero; digest `744db02f`). **Byte-identical to all 4 read groups found in the captures (HUB start-ups):**

| # | Header (hex) | Meaning |
|---|---|---|
| 1 | `aa 10 00 00 00 00 00 00` | begin |
| 2 | `aa 14 00 00 38 00 00 00` | read settings, chunk 0 (56 B) |
| 3 | `aa 14 38 00 08 00 00 00` | read settings, chunk 1 (8 B) |
| 4-10 | `aa 22 00 00 38 00 00 00`, `aa 22 38 00 38 00 00 00`, `aa 22 70 00 38 00 00 00`, `aa 22 a8 00 38 00 00 00`, `aa 22 e0 00 38 00 00 00`, `aa 22 18 01 38 00 00 00`, `aa 22 50 01 30 00 00 00` | read the RGB buffer, 7 chunks |
| 11 | `aa 11 00 00 00 00 00 00` | end |

- Honest caveat: these are OUT packets on the wire (a read request is host-to-device); they are the same all-zero-payload packets HUB sends at every start-up, and the session cap is 11.

### Stage 1 safeguards (design only, to be shown as a complete script before Stage 1 approval)
- **Only A can be written:** the Stage 1 script will take no key argument; it calls the controller with the constant `"A"`. The controller refuses non-confirmed keys (`lookup`), `build_modified` computes the new buffer and **aborts unless exactly one LED (index 45, bytes 135-137) differs** from the live read and every other byte is identical, and the transport re-validates every packet. Tests will assert the AA 23 payload differs from the read-back in bytes 135-137 only.
- **No automatic retry / extra command:** the transport allow-list for Stage 1 will be `{AA 10, AA 11, AA 14, AA 22, AA 23}` (no AA 15), cap 33 packets (read 11 + write 11 + verify 11), lock-step, first anomaly stops, no `except`-and-resend anywhere, no loop over steps, typed `SEND <digest>` per step.
- Backup is saved before the first `AA 23`; recovery as in section 6.
- Not yet shown/approved. Nothing of this exists as executable Stage 1 code.

### Status
Tests: 90 pass (78 original, 2 capture-group tests, 10 Stage 0 tests; one old test updated because it used A as the example of an unconfirmed key). Verdict stays **READY AFTER SPECIFIC FIXES -> F1 done, F4 done, F3 accepted, F2 Stage 0 prepared**. Remaining before Stage 1: the complete Stage 1 script for review and the user's separate explicit approval. Stage 0 itself still needs the user to say "run it".

### Update: transport lifecycle fix (user review, 2026-12-05)
`Mi01Transport.open()` now retains the handle right after `open_path` succeeds, closes it and re-raises if `set_nonblocking(0)` (or anything after the open) fails, and refuses to open a second device while one is open. `close()` is idempotent and clears the handle before closing. Covered by `tests/test_hid_lifecycle.py` (14 tests, fake hid only). Selection rules, report-ID/65-byte handling, allow-list and the 11-packet limit are unchanged. 104 tests pass. **Stage 0 is still pending the user's explicit approval; it has not been run.**


### Stage 0 hang: root cause and fix (2026-12-05)
**Observed (user, first hardware attempt):** MI_01 opened, VID/PID/interface/usage printed, then nothing: `sending 01/11` never appeared, Ctrl+C did nothing, terminal closed by the user. `backups/` does not exist, so no backup was written. Because the first progress line is printed *before* the first `exchange()`, **no packet was written to the keyboard in that attempt**; the hang was in the read-only stale-input check.

**Root cause [CONFIRMED from the installed package's own source, not assumed]:**
- Installed: `hidapi 0.15.0` (cython-hidapi, `hid.cp313-win_amd64.pyd`, Python 3.13, Windows). The compiled module's embedded docstring for `read` says `timeout_ms ... (default: no timeout)`.
- cython-hidapi tag 0.15.0 `hid.pyx`, `device.read()`: `if timeout_ms > 0: ... hid_read_timeout(c_hid, cbuff, n, timeout_ms)` **else** `hid_read(c_hid, cbuff, n)`, both inside `with nogil`. So `read(65, 0)` is **not** a zero-wait poll: 0 selects `hid_read()`.
- hidapi 0.15.0 `windows/hid.c`: `hid_read(dev, ...) { return hid_read_timeout(dev, data, length, (dev->blocking) ? -1 : 0); }` and `hid_read_timeout` does `WaitForSingleObject(ev, milliseconds >= 0 ? milliseconds : INFINITE)`.
- `Mi01Transport.open()` calls `set_nonblocking(0)`, i.e. **blocking** mode. So `drain_stale()` -> `_read(0)` -> `read(65, 0)` -> `hid_read` -> `INFINITE` wait on an idle keyboard that has no pending input report. That call is inside `nogil` C code, so Python cannot run the Ctrl+C handler until it returns, which is why Ctrl+C was ignored.
- Our own fake device returned `[]` for `read(n, 0)`, so 90+ tests could not see this. The fake did not model the real semantics (a test-design flaw, now corrected).
- Other calls were checked: `exchange()` uses `read(65, 1000)` (positive, bounded) and `hid_write` waits at most `write_timeout_ms` = 1000 ms (hid.c line 225/1127). Nothing else in `src/` reads with a non-positive timeout (grep).
- Not verified on hardware: the exact moment of the hang (that is inferred from the missing progress line plus the above source evidence; consistent, not observed directly).

**Fix (no change to the 11-packet sequence, report-ID handling, MI_01 selection, allow-list):**
- `drain_stale()` rewritten: every read uses a positive timeout (`DRAIN_POLL_MS = 10`), at most `DRAIN_MAX_REPORTS = 16` pending reports (17th aborts), a wall-clock `DRAIN_DEADLINE_S = 0.5` checked before every read. Records `drain_info` (poll, reads, pending, elapsed, outcome). Requires an open transport.
- `_read()` refuses any non-positive or non-int timeout *before* touching hid; `Mi01Transport(timeout_ms=...)` must be a positive int. The blocking call is now unreachable by construction.
- `exchange()` records read exceptions in the diagnostics (`READ FAILED`).
- `live_stage0.py`: prints `[diag] stale-input check START/END` (with outcome, pending, reads, elapsed ms) around the check, also when it fails; progress lines flushed; `main()` handles Ctrl+C (`return 130`) and any error with `finally: close()` (a failing close cannot mask the outcome); prints `Opening MI_01 ...` before the open. `main(..., hid_module=None)` takes a fake only for tests.
- **Termination guarantee:** at most 17 reads x 10 ms bounded waits (<= ~170 ms of waiting) plus a 0.5 s wall-clock deadline between reads; a single read can never exceed 10 ms because the timeout is positive; no read with timeout <= 0 is possible. A positive-timeout call also returns to Python, so Ctrl+C is delivered within <= 1000 ms even during an exchange.
- Tests: strict fake (`tests/test_controller.py::FakeDevice.read` now raises if `timeout_ms <= 0` with nothing pending) and `tests/test_drain_stale.py` (26 tests: none/one/multiple/endless/slow-deadline/timeout/exception/KeyboardInterrupt, zero/negative timeout refusal, diagnostics order, `main()` closure on error, Ctrl+C in drain and write, failing close, MI_01-only). **130 tests pass** (also with `-W error`).
- Residual unknowns for the next hardware attempt: whether the keyboard has queued input reports at open (then Stage 0 stops with 'already pending' by design); behaviour of the 1000 ms exchange read under hidapi.

### Update: Stage 0 result and Stage 1 preparation
Stage 0 succeeded on hardware (see `docs/phase6_write_review.md` header and `backups/stage0_diag_20261205_090749.txt`): the previously UNVERIFIED hidapi items (write returns 65, read returns 64, MI_01 open, lock-step reads, timeouts) are now confirmed for the read group. Still unverified: any write, `AA 23` alone, persistence. Stage 1 is prepared for review in `docs/phase6_write_review.md`; not run.
