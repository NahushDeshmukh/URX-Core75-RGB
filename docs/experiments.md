# Development log

## 2026-12-05: Phase 1 (offline analysis)
- Inspected project: empty skeleton; Python 3.13.5, pytest 8.3.4. No third-party packages used.
- Captures: all 15 listed files present, plus `URX_ESC_RGB_TEST.pcapng` (16 total). All pcapng, link type 249 (USBPcap), none truncated. Hashes verified unchanged before/after analysis.
- Built `analysis/` (pcap parser, reconstructor, diff, runner), 14 tests passing, `docs/phase1_report.md` generated.
- Nothing was sent to the keyboard.

### Summary of results
- 16/16 captures analysed; 123 AA 23 OUT packets in 21 transactions (242 AA 23 packets with IN echoes).
- Structure, size and key offsets: see `protocol.md`, `key_mapping.md`.
- All 14 historical offset/colour claims were supported. Esc at offset 0 supported. R at offset 99 newly found.
- Observation worth noting: each capture is cumulative (earlier keys keep their colour), so HUB resends the whole 384-byte buffer, not just the changed key.

### Unresolved questions
1. HID report descriptors, report IDs and usage pages are not in the captures; the earlier notes (0xFF00/report 5; 0xFF60/report 0; 65-byte reports) are unreconciled with the descriptors (64-byte interrupt endpoints on interface 1).
2. Which Windows HID interface/path corresponds to USB interface 1 (EP 0x03/0x82)? And the role of interface 2.
3. Meaning of AA 10, AA 11, AA 14, AA 15 and whether a write needs them (AA 11 may be a commit/save).
4. Whether the keyboard accepts a single-chunk (partial) AA 23 write, as in the Esc capture, which has no IN echo and no AA 11.
5. Whether 0x55 in echo byte 7 is an ACK; header bytes 6-7 meaning (always 00 in OUT).
6. Persistent (saved to flash) vs temporary effect of a write; interaction with lighting effects and brightness.
7. 59 non-white triplets not touched by any experiment (47 black, 12 orange): unused slots, default colours or other keys?
8. Offsets of every other key (including index 55 between ';' and Enter), and whether non-multiple-of-3 padding exists.
9. Key identity rests on experiment labels; no packet carries key names.
10. Why 0xFE rather than 0xFF for white (HUB convention or device limit?). Is 0xFF accepted?

### Recommended next experiment (offline, still no writes)
Capture one more URX HUB session where only the Esc key is changed with HUB's normal full-keyboard apply, to see whether HUB sends a full 7-chunk buffer plus AA 11 for Esc (confirming Esc at offset 0 under the same conditions as the others and showing whether the single-chunk capture was just cut short). Then Phase 3: read-only HID enumeration (`hidapi` enumerate + report descriptors), no writes.

## 2026-12-05: Phase 3A (read-only HID enumeration)
- Installed `hidapi` 0.15.0. Wrote `src/hid_enumerate.py` (hid.enumerate + query-only CreateFileW access 0 + HidP_Get*Caps) and `src/run_phase3a.py`; 18 tests pass, including an AST guard against any read/write/feature API.
- Keyboard was connected; 7 HID collections found. Result: capture traffic -> MI_01 (0xFF60/0x61, report ID 0, 64 B). Col05 is not the RGB path. Details: `phase3a_report.md`.
- No reports read or written; URX HUB was not touched.
- Open: raw report descriptor, role of Col05, write-sharing with URX HUB, hidapi 65-byte buffer behaviour (all need a write-capable open => Phase 4, with user approval).

## 2026-12-05: Phase 3B (enumeration + Esc via URX HUB capture)
- New capture `URX_ENUM_AND_ESC_HUB.pcapng` (user: colour #8000FF). 16 earlier hashes unchanged.
- Part A: raw HID report descriptors for all 3 interfaces extracted (`analysis/hid_descriptor.py`); MI_01 matches Phase 3A exactly.
- Part B: Esc update = full 7-chunk AA 23 (384 B, only Esc triplet differs from AA 22 read-back), framed by AA 10/14/11/15 commands. Start-up is read-only.
- Old `URX_ESC_RGB_TEST` was aborted after chunk 1 (cancelled pipes) in all 4 attempts: earlier partial-write inference withdrawn.
- Report: `docs/phase3b_report.md` (`analysis/run_enum_esc.py`); 22 tests pass. No data sent to the keyboard.
- (User later confirmed: Esc changed to #8000FF and stayed purple.) Open (superseded): whether the user saw the physical colour change; which commands are required for the write to take effect/persist; flash vs volatile; meaning of AA 15 flag byte; role of AA 1A-20/34; write sharing with HUB.

## 2026-12-05: Phase 4, offline build and dry-run (no USB write)
- User confirmed the Phase 3B physical test (Esc -> #8000FF, stayed purple) and approved Phase 4 development with a hard stop before the first live write.
- Built `src/protocol.py`, `rgb_buffer.py`, `key_mapping.py`, `hid_device.py`, `controller.py`, `dry_run.py`; 78 tests pass (builders reproduce captured AA 10/11/14/22/23/15 packets byte-for-byte; negative validation; fault injection with a simulated keyboard; guard that dry-run never imports hid).
- Correction found while measuring replies: byte 7 of AA 3C/AA 3D replies is 0x0F, not 0x55 (earlier text said every command). All commands used by the prototype give 0x55 (346/346 pairs).
- hidapi was NOT opened and no device was touched. Approval packet written: `docs/phase4_plan.md`; exact packets: `docs/phase4_dryrun.md`.
- Open: hidapi report-ID behaviour on hardware, HUB/our-write coexistence, AA 15 necessity, flash vs volatile.

## 2026-12-05: Hardware discovery, onboard RGB editing (documentation only)
- **USER-OBSERVED** (no capture, no code, nothing sent): the keyboard edits per-key RGB without URX HUB. Fn+Shift enters editing mode (Caps Lock and Windows keys blink white); clicking a key cycles its colour; Fn+Shift exits. Observed 15-colour cycle: FF0000, FF5500, FFAA00, FFFF00, AAFF00, 00FF00, 00FFAA, 00FFFF, 00AAFF, 0000FF, AA00FF, FF00FF, FF00AA, FEFEFE, 000000 (off).
- Offline cross-check against the 17 captures (read-only, in memory): 13 of the 15 palette values occur in captured 384-byte buffers (FFFF00 and 00FFAA do not); captures also contain non-palette colours (00FF55, 55FF00, 8000FF, AA00AA). Consistent with, but not proof of, the same R,G,B encoding (incl. FEFEFE white, 000000 off). Recorded as HYPOTHESIS.
- Status recorded: Phase 1, 3A, 3B complete; Phase 4 offline implementation + dry-run complete; Phase 4 live writes not approved/executed. The four Phase 4 approval decisions are POSTPONED until the onboard-editing investigation is reviewed.
- Next task: user records passive USBPcap captures of Fn+Shift editing (and a HUB read-only start-up afterwards); Claude analyses. No USB writes.
- Documents changed: `CLAUDE.md`, `docs/HANDOFF.md` (rewritten, history preserved), `docs/hardware.md` (new), `docs/experiments.md`, `docs/phase4_plan.md` (postponed banner), `docs/key_mapping.md` (evidence-level note), `docs/protocol.md` (pointer). Captures and generated reports untouched.

## 2026-12-05: Working habits recorded; capture register created
- User set five standing habits (handoff after milestones; register every capture with SHA-256 + conditions; protocol.md updates with evidence and confidence; explicit approval of exact packets before every write; handoff before changing sessions). Added to `CLAUDE.md` ("Standing habits") and to Claude's memory.
- Created `docs/capture_register.md` with SHA-256 for all captures. The first 17 match earlier recorded hashes.
- Found a new capture `ONBOARD_RGB_EDIT_A.pcapng` (mtime 08:05). Registered and hashed only; conditions unrecorded; not analysed (no analysis requested yet, and conditions needed first).
- No USB writes, no change to captures or generated reports.

## 2026-12-05: Analysis of ONBOARD_RGB_EDIT_A.pcapng (offline, read-only)
- File `captures/ONBOARD_RGB_EDIT_A.pcapng` (10,888 packets, 43.7 s), SHA-256 unchanged, user conditions in `docs/capture_register.md` (HUB closed, key A, press count/timing/colours UNKNOWN, no replug).
- Keyboard = USB device 10 on bus 2 (VID 36B0 / PID 3021). Its only packets: the descriptor requests at t=0 (device 18 B, config 98 B, a SET_CONFIGURATION-class control pair), and 4 HID boot-keyboard reports on EP 0x81 at t=40.58-41.15 s: `0100000000000000`, `0100060000000000`, `0100000000000000`, `0000000000000000` (modifier 0x01 = Left Ctrl, then usage 0x06 while held, then release; standard boot report format). No Shift (0x02/0x20) or A (usage 0x04) reports appear.
- **Zero** packets on EP 0x03 OUT, 0x82 IN, 0x07 OUT, 0x86 IN. **No AA-prefixed data, no host-to-device data at all, no RGB buffer.** The other devices in the capture (device 3, 5 etc., different VID/PID) are unrelated.
- Conclusion [PROTOCOL-CONFIRMED for this capture only]: the onboard edit produced no USB traffic that this capture shows. Consistent with the editing being handled entirely in firmware, but this is not proven: (a) USBPcap only records URBs Windows submits, so an endpoint that Windows never polls shows nothing; (b) the interval of the actual Fn+Shift editing within the 43.7 s cannot be located because no usable keyboard events or conditions exist (Fn+Shift/A are absent from EP 0x81, so they are either handled in firmware or reported elsewhere; unknown); (c) the Ctrl+C-like report near the end is a HID fact only; its cause is unknown (do not assume it was the user stopping the tool).
- This capture therefore cannot say whether onboard edits change the AA 22/AA 23 buffer. The planned second capture (HUB start-up read-back after an onboard edit) remains the way to test that [HYPOTHESIS].
- Palette recorded as user-RECALLED, cycle order UNCONFIRMED (user clarification). No writes; captures untouched.

## 2026-12-05: Analysis of ONBOARD_A_BLUE_9_CLICKS_HUB_READBACK.pcapng (offline, read-only)
- File `captures/ONBOARD_A_BLUE_9_CLICKS_HUB_READBACK.pcapng` (2,516 packets, 60.1 s, 164,848 B), SHA-256 `4a2497e1...0c27`; conditions in `docs/capture_register.md` (user-stated; intermediate colours and palette order not recorded). All 18 earlier hashes unchanged.
- Keyboard = bus 2 device 10 (36B0:3021). Its packets: descriptor/control requests at t=0 (2 control pairs + 18 B device and 98 B config descriptors) and **264 packets on EP 0x81 only** (132 report/completion pairs: boot-keyboard reports, mostly ordinary typing by the user; contents not decoded or interpreted here).
- **Packets on EP 0x03 OUT / 0x82 IN / 0x07 OUT / 0x86 IN: 0. Host-to-device data packets on the vendor interface: 0. AA-prefixed packets anywhere in the file: 0. So: no `AA 22` request, no `AA 23`, no `AA 15`, no other command, no 384-byte buffer.** The only host-to-device packet on the keyboard is the standard control request `00 09 01 00 ...` (SET_CONFIGURATION 1) at t=0, which is part of the capture tool's device setup/enumeration, not HUB. (Only OUT-direction data on the keyboard: that one control request.)
- Method check: the same parser finds EP 0x03 (790) and 0x82 (792) packets for device 10 in `URX_ENUM_AND_ESC_HUB.pcapng`, so the absence here is real for this file, not a parser blind spot.
- Consequences [PROTOCOL-CONFIRMED for this file]: (1) URX HUB start-up traffic is **not present** in this capture, so the HUB-start-up "read-only" claim could not be re-verified here (it still rests on the earlier capture); (2) tasks 5-9 cannot be answered: the A triplet could not be read back, no before/after comparison, no blue (00 00 FF) consistency check, and **no evidence either for or against onboard editing changing the buffer HUB reads**.
- Possible explanations, all UNVERIFIED: HUB was opened but its HID traffic was not captured (e.g. capture stopped/started at the wrong moment, HUB opened before capture started, HUB did not finish connecting, or the capture was bound to a different root hub/device filter); or HUB never opened the vendor interface. The user-stated sequence cannot distinguish these. Do not infer.
- Not decoded on purpose: the typed-key reports on EP 0x81 are unrelated to RGB and are not reconstructed.
- Result: INCONCLUSIVE (no HUB traffic captured). No writes, no HID open, captures untouched.

## 2026-12-05: Controlled pair BASELINE / AFTER_EDIT (offline, read-only)
- Files: `ONBOARD_A_BASELINE_HUB_READBACK.pcapng` (9,292 pkts, 39.0 s, SHA `74f337b5...d7ba`) and `ONBOARD_A_AFTER_EDIT_HUB_READBACK.pcapng` (4,672 pkts, 39.8 s, SHA `36c54dde...59fa`). All 19 earlier hashes unchanged.
- **BASELINE is a valid HUB start-up capture** of keyboard bus 2 dev 10 (36B0:3021), interface 1 (EP 0x03 OUT / 0x82 IN, 1142 AA packets). 571 OUT, 587 IN. OUT command sequence: `AA10 AA12x2 AA14x4 AA1Ax7 AA1Cx7 AA1Ex7 AA20x7 AA10 AA3E AA32x3 AA11 AA10 AA14x2 AA22x7 AA11 AA10 AA3C AA10 AA3C AA34x511 AA3D AA10 AA3D AA11`. Matches the earlier HUB start-up command set.
- **Read-only verified for this capture:** 0 `AA 23`, 0 `AA 15`; every OUT packet has an all-zero payload after the 8-byte header (no host payload at all). The only write-like content is none.
- **AA 22 read-back reconstructed**: 7 requests at offsets 0,56,...,336 (lengths 56x6, 48), each answered (byte 7 = 0x55); 384/384 bytes covered. Colour census: FEFEFE 53, 000000 47, FF5500 13, plus 14 other single/double values (incl. 8000FF, 0000FF x2, FF00FF x2).
- **Key A (offset 135) in BASELINE = `00 00 FF` (#0000FF).** This is the device-reported buffer value at that moment; it matches the user's statement that A started blue (the baseline's own A-colour was not separately recorded, so the match is consistent, not independently confirmed).
- **AFTER_EDIT is INCONCLUSIVE (no HUB traffic):** keyboard has only 8 EP 0x81 reports + descriptor requests; 0 packets on EP 0x03/0x82/0x07/0x86, 0 AA packets; no other device carries it either. Same failure as `ONBOARD_A_BLUE_9_CLICKS_HUB_READBACK`. Its last reports are the same Left-Ctrl + usage 0x06 pattern as capture A (origin unknown).
- **Therefore the byte-by-byte comparison (objective 4-6, 8) cannot be done**: only one AA 22 buffer exists. No changed triplets, no evidence for or against onboard editing changing the buffer HUB reads. Unexplained: A was blue before and after 9 clicks. With a 15-state cycle, 9 clicks would not return to the start colour, so either the cycle is not 15 states, not every click registered, or the order/palette differs from the recalled list. Do not resolve by assumption.
- Observation across 3 HUB-readback attempts: only the BASELINE (HUB opened before edit, no edit) produced HUB traffic; both captures taken after an onboard edit show none. Cause UNKNOWN (possibilities: HUB not reopened/not connected, HUB already open earlier, capture timing, or HUB failing to open the device after onboard editing). Do not infer.
- Result: BASELINE valid and read-only; AFTER_EDIT INCONCLUSIVE; experiment INCONCLUSIVE. No writes, no HID open, captures untouched.

## 2026-12-05: ONBOARD_A_EDIT_HUB_STARTUP_CONTINUOUS (offline, read-only)
- File `ONBOARD_A_EDIT_HUB_STARTUP_CONTINUOUS.pcapng` (11,588 pkts, 94.1 s, SHA `4931e4c5...9edb`). All 20 earlier hashes unchanged. User-stated procedure in the register; click count/final A colour UNKNOWN for this recording.
- **HUB traffic captured: yes.** Keyboard = bus 2 dev 10, VID 36B0 / PID 3021. HUB talks on interface 1: EP 0x03 OUT / 0x82 IN (876 AA packets), first AA packet at t=50.1 s, last at 60.0 s. Before 50 s the keyboard shows only 8 boot-keyboard reports (EP 0x81); no vendor-endpoint traffic during the (user-stated) onboard editing window, consistent with capture A. Later EP 0x81 reports (156, modifier 0x00/0x02) are ordinary typing, not decoded.
- **Read-only verified:** 438 OUT, 602 IN. 0 `AA 23`, 0 `AA 15`; every OUT packet has an all-zero payload after the 8-byte header. No write-like command.
- **Command sequence identical to BASELINE** except the length of the AA 34 run: `AA10 AA12x2 AA14x4 AA1Ax7 AA1Cx7 AA1Ex7 AA20x7 AA10 AA3E AA32x3 AA11 AA10 AA14x2 AA22x7 AA11 AA10 AA3C AA10 AA3C AA34x378 AA3D AA10 AA3D AA11` (baseline AA34x511; earlier capture 315, so the AA 34 repeat count varies by session; reason unknown).
- **AA 22 read-back complete:** 7 requests (offsets 0,56,...,336; 56x6 + 48), all answered with byte 7 = 0x55, 384/384 bytes. (0x55 = device replied, not proof of anything applied.)
- **Key A (offset 135) = `00 00 FF` (#0000FF).** Compared with BASELINE: **all 128 triplets are byte-for-byte identical; 0 changed triplets**, including A.
- **Interpretation (what it does and does not show):** the buffer HUB read after the onboard session equals the buffer read before it. This is consistent with EITHER (a) onboard edits are not stored in / not visible through the buffer AA 22 returns, OR (b) A's final onboard colour was blue (as in the earlier 9-click, blue->blue observation) so there was nothing to differ. Because the final A colour for this recording is UNKNOWN, these cannot be separated. **No evidence that the onboard edit changed the buffer HUB reads;** equally not evidence that it cannot. Experiment is NOT inconclusive on capture quality (complete read-back) but inconclusive on the edit question.
- Not proven: that onboard colour changes are volatile/persistent, or stored elsewhere; physical state of A at HUB start-up.
- Safest next experiment (passive, no writes): repeat the same continuous capture but end A on a clearly non-blue colour (e.g. leave it red) and note it physically before HUB opens (confirm by eye); optionally also change a second key. If AA 22 then still shows A=0000FF, the onboard edit is not reflected in the HUB-read buffer; if A shows the new colour, the edit is visible and the offset/encoding is confirmed passively.

## 2026-12-05: ONBOARD_A_RED_HUB_READBACK (offline, read-only)
- File `ONBOARD_A_RED_HUB_READBACK.pcapng` (8,016 pkts, 51.4 s, SHA `3f2bd2fc...a9e9`). All 21 earlier hashes unchanged. Physical conditions (user-stated): A blue -> 4 clicks (LED went off before red) -> red; HUB opened afterwards. Final A colour red is a user observation made before HUB opened; whether A stayed red after HUB loaded is not documented.
- **HUB traffic captured: yes.** Keyboard bus 2 dev 10, VID 36B0 / PID 3021. Interface 1: EP 0x03 OUT / 0x82 IN, 554 AA packets (277 OUT, 303 IN incl. zero-length), AA window t=32.6-39.8 s.
- **Read-only verified:** 0 `AA 23`, 0 `AA 15`; every OUT packet has an all-zero payload after the header. No write-like command.
- **Startup sequence identical to BASELINE and CONTINUOUS** except the AA 34 repeat count (217 here; 511 / 378 / 315 elsewhere): `AA10 AA12x2 AA14x4 AA1Ax7 AA1Cx7 AA1Ex7 AA20x7 AA10 AA3E AA32x3 AA11 AA10 AA14x2 AA22x7 AA11 AA10 AA3C AA10 AA3C AA34xN AA3D AA10 AA3D AA11`.
- **AA 22 read-back complete:** 7 chunks (0,56,...,336; 56x6 + 48), all answered (byte 7 = 0x55; an acknowledgement only), 384/384 bytes.
- **Key A (offset 135): BASELINE `00 00 FF` -> this capture `FF 00 00`.** Matches the user-observed final colour red.
- **Whole-buffer diff vs BASELINE: exactly one changed triplet, offset 135 (A), `0000FF` -> `FF0000`. The other 127 triplets are byte-identical.**
- **Finding [PROTOCOL-CONFIRMED for this capture + USER-OBSERVED physical state]: the onboard Fn+Shift edit of A is visible in the buffer URX HUB reads via AA 22, as a change of only A's triplet, stored as R,G,B (`FF 00 00`) at the same offset (135) that HUB captures use for A.** Evidence rests on a single before/after pair (baseline was a separate session; no capture of the interval between). Also: the edit left no vendor-endpoint traffic (consistent with earlier onboard captures), so the edit is stored in the device and HUB reads it back.
- Still unknown / not shown: whether the stored value is volatile or persistent (replug not tested); whether AA 22 reads live LED state or a stored table; whether other onboard palette values (incl. FEFEFE, off=000000) encode as recalled; cycle order and length. Notes on the click count: user saw blue -> (off) -> red in 4 clicks, and earlier blue -> blue in 9 clicks. The recalled 15-colour list has 4 states between blue and off, which does not fit 4 clicks; so the recalled order/length is NOT supported. [HYPOTHESIS, unproven] the cycle may be shorter than 15 states. Do not rely on the recalled palette.
- Safest next experiment (passive, no writes): repeat with a different key (e.g. S, whose offset 138 is capture-supported) edited to a colour the user records, HUB read-back after; or one click at a time on A with a HUB read-back each time to map the cycle (user records each colour by eye). Optionally test persistence by replugging, then HUB read-back, with no onboard edit in between.

## 2026-12-05: First-write readiness review (offline; NOTHING sent, HID not opened)
- Reviewed `src/protocol.py`, `rgb_buffer.py`, `hid_device.py`, `controller.py`, `key_mapping.py`, `dry_run.py` against the captures. Deliverable: `docs/phase5_readiness.md`.
- Verified offline: `write_rgb_step()` is byte-for-byte identical to all 18 complete HUB write groups (`AA 10, AA 14 x2, AA 23 x7, AA 11`) in the 17 non-aborted HUB captures; all 126 captured `AA 23` replies echo their request (byte 7 = 0x55); OUT/IN strictly alternate (790 packets, start-up + Esc capture); max reply latency 3.66 ms. New test `tests/test_captured_write_groups.py` (80 tests pass).
- Finding: all 18 captured writes were followed by `AA 11, AA 10, AA 15 x3`, so the captures give NO evidence whether `AA 15` is needed. Still unverified: hidapi write/read mechanics on hardware, `AA 23`-alone effect, volatile vs persistent, HUB coexistence.
- Blocking item found: `key_mapping` refuses A (only Esc is `physically_confirmed`) although A=135 is now corroborated by capture + onboard observation + read-back. Decision left to the user.
- Verdict: READY AFTER SPECIFIC FIXES (F1 decision on A, F2 live script after approval, F3 no-AA15 wording, F4 optional logging). Persistence experiment procedure (passive) written. No writes, captures untouched.

## 2026-12-05: Decisions F1-F4 implemented offline; Stage 0 script prepared (nothing run)
- F1: `key_mapping.py` A -> confirmed, evidence field added (onboard edit + AA 22 read-back at offset 135; not a write by us). One old test used A as its 'unconfirmed' example; changed to S, plus an assertion that A's evidence string is preserved.
- F4: `Mi01Transport.diag` (write return, reply length, elapsed, timeout, outcome per exchange).
- New `src/live_stage0.py` + `tests/test_live_stage0.py` (read-only; allow-list excludes AA 23/AA 15; cap 11). Stage 0 packets are byte-identical to all 4 captured HUB read groups. 90 tests pass.
- Nothing was run against hardware, the HID device was never opened, `hid` is not imported by default, no Stage 1 code exists, captures untouched.

## 2026-12-05: Lifecycle fix in Mi01Transport.open()/close() (offline; nothing run)
- User review found: if `set_nonblocking(0)` failed after `open_path`, the handle was never stored, so `close()` could not release it. Fixed: handle retained immediately after `open_path`; configuration failure closes it and re-raises; `open()` refuses when already open (before any enumerate/device creation); `close()` is idempotent and forgets the handle first. MI_01 selection, 65-byte write buffer / 64-byte wire handling, allow-list and the 11-packet Stage 0 cap unchanged.
- New `tests/test_hid_lifecycle.py` (14 tests, fake `hid` module only). 104 tests pass (also with `-W error`). HID not opened, `hid` not imported, Stage 0 not run.

## 2026-12-05: First Stage 0 hardware attempt hung; investigation and fix (offline)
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

## 2026-12-05: Stage 0 completed on hardware; Stage 1 prepared (offline)
- Stage 0 (user-run, after the drain fix): success. Diagnostics: 11/11 exchanges ok, write_ret 65, reply_len 64, ~1.9 ms each. A = FF0000. Backup `backups/rgb_backup_20261205_090749.json`. [PROTOCOL-CONFIRMED on hardware: hidapi 65-byte buffer / 64-byte wire handling, MI_01 selection, read group.]
- Prepared (not run): `src/live_stage1.py`, `tests/test_live_stage1.py` (30), `docs/phase6_write_review.md`. 160 tests pass. No AA 23 has been sent to the keyboard by this project. Awaiting explicit approval.

## 2026-12-05: Stage 1 review revision 2 (offline)
- Pinned the baseline (raw-file SHA-256) and the approved digests (constants) in `src/live_stage1.py`; the old self-comparison of the write digest was replaced by a comparison with the constant. 15 new regression tests; 175 tests pass. Test fixture = byte-identical copy of the Stage 0 backup. Live mode not run, HID not opened, keyboard untouched.

## 2026-12-05: Stage 2 (two keys, one AA 23) prepared offline
- New `src/live_stage2.py`, `tests/test_live_stage2.py` (36), `docs/phase7_two_key_review.md`. Pins: Stage 0 baseline SHA, expected pre-write buffer SHA `4670469c...`, digests `744db02f` / `f7bd2ace` / `744db02f`. 211 tests pass. Nothing sent, HID never opened. Found `backups/rgb_backup_20261205_092027.json` (09:20), byte-identical to the Stage 0 baseline: evidence that Stage 1 reached its backup step; the Stage 1 result itself is not recorded in the repo.

## 2026-12-05: Stage 1 result recorded (user-reported); offline updates for Stage 2
- Stage 1 (first standalone RGB write: key A #FF0000 -> #00FFAA, one AA 23 transaction, no AA 15) was run by the user and reported SUCCESSFUL: write completed, read-back verification confirmed the new colour, A physically changed from red to aquamarine, and A kept aquamarine after unplugging and reconnecting the keyboard. [USER-REPORTED physical confirmation, not independently observed by Claude; the repo holds no Stage 1 diagnostics file, only the 09:20 pre-write backup rgb_backup_20261205_092027.json].
- Supersedes the earlier 'No AA 23 has been sent' / 'Stage 1 not run' lines in this log (they were true when written and are kept as history).
- Stage 2 inputs confirmed by the user: yellow = #FFFF00; S offset 138 accepted as capture-supported, first physical check by Stage 2; S remains unconfirmed.
- Offline only: docs, A's `KeyInfo.evidence`, one test assertion updated. HID not opened, nothing sent.

## 2026-12-05: Stage 2 result recorded (user-reported)
- Stage 2 (one AA 23 transaction: key S #0000FF -> #FFFF00 while A stayed #00FFAA) was approved and run by the user and reported FULLY SUCCESSFUL. [USER-REPORTED, not independently observed by Claude. Repo corroboration is limited to the pre-write backup backups/rgb_backup_20261205_094054.json (09:40:54), whose 384 bytes hash to the pinned expected buffer 4670469c... with A = 00FFAA and S = 0000FF, i.e. the fresh read passed every gate before the write. There is no Stage 2 diagnostics file or post-write read-back in the repo. Updated 2026-12-05 (later): the user then stated the result is FULLY successful, including (a) the protocol read-back verification reported by the script and (b) PHYSICAL persistence after unplugging and reconnecting the keyboard. Both are USER-REPORTED. Two different kinds of evidence, kept separate: PROTOCOL READ-BACK = the keyboard's own AA 22 reply matched the target buffer (as reported; the output is not in the repo); PHYSICAL OBSERVATION = the user saw the LEDs, and the colours stayed after replug (not observed by Claude).]
- Verified offline: Stage 2 pre-write backup decodes to the pinned expected buffer (SHA-256 4670469c...), settings block equal to Stage 0's, only bytes 135-137 differ from the Stage 0 backup.
- S evidence updated in `src/key_mapping.py` / `docs/key_mapping.md`; flag unchanged (see HANDOFF). Supersedes the 'Stage 2 prepared / not run' lines (kept as history). HID not opened, nothing sent.

## 2026-12-05: Stage 2 recorded as fully successful incl. persistence (user-reported)
- Per the user: protocol read-back verified AND physical persistence after unplug/reconnect. USER-REPORTED. Read-back (device's AA 22 reply) and physical observation (user saw the LEDs) are recorded as separate kinds of evidence. Nothing sent, HID not opened.

## 2026-12-05: S promoted; Step A offline RGB engine
- S `physically_confirmed=True` by the user's decision (user-reported). Docs corrected (ARCHITECTURE 8/11), ROADMAP populated.
- New `src/engine/` + `tests/test_engine_core.py`. Offline only; no hardware, no GUI, nothing sent.

## 2026-12-05: engine decisions applied; offline recovery implemented
- Engine: one `enabled` flag, base layer flagless, Replace ignores opacity (see ARCHITECTURE). `src/recovery.py` + `tests/test_recovery.py` added (offline, fake keyboard only). No live mode, nothing sent, HID never opened.

## 2026-12-05: Step B scene models and JSON storage (offline)
- `src/models/`, `src/storage/`, 109 tests, 403 total pass. Nothing sent, HID never opened, no scene applied to hardware.

## 2026-12-05: Step C device profile (offline)
- `src/devices/`, 77 new tests, 480 total pass. Default scenes folder added. Nothing sent, HID never opened.

## 2026-12-05: Step C review decisions + GUI-readiness audit (offline)
- Per-device buffer translation, `src/app/storage_setup.py`, 9 new tests, 489 total pass. Nothing sent.

## 2026-12-06: GUI Step 1 (software only)
- Layout built from the reference image (81 keys + knob element), `src/app/` application layer, `gui/` PySide6 editor, 110 new tests; 599 total pass in the venv. HID never opened, nothing sent.

## 2026-12-11: H4.0 capture scan + H4.1 per-operation sessions (offline / simulation only)
- H4.0: `analysis/scan_read_groups.py` scanned all 23 captures read-only (hashes identical before and after): the only group shape containing AA 22 is `AA 10, AA 14 x2, AA 22 x7, AA 11` (4 groups, 28 packets); no bare AA 22 read exists. Verdict INCONCLUSIVE for any shorter read; the validated read stays. Recorded in `docs/protocol.md`.
- H4.1: the manager opens one session per authorized operation (budgets 11 / 11 / 33 from the adapter's declared costs) and gates the write on `packets_remaining >= 22` before any AA 23 (NOT_SENT, state SYNCED, fails closed). While implementing, the first workflow run exposed a real gap that the gate caught by failing closed: the recording wrapper did not forward `packets_remaining`; fixed and pinned. Mutation check: disabling the gate fails 13 tests. Full suite 1417 pass. No hardware, no HID, no packets; `hid_device.py`, `Mi01Transport` and its cap, protocol builders, captures, backups, Stage and recovery code untouched; `PHYSICAL_TRANSPORT_APPROVED` and `LIVE_RECOVERY_APPROVED` still False. H4.2 not started.
