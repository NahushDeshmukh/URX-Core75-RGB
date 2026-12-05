# Phase 6: first controlled RGB write, review packet (Stage 1)

> **Outcome (added 2026-12-05): this Stage 1 was later approved and run by the user and reported SUCCESSFUL (user-reported; see `docs/HANDOFF.md`).** Original header follows as history. **Status when written: PREPARED FOR REVIEW. NOT EXECUTED. NOT APPROVED.** The HID device was not opened and no USB command was sent while preparing this. Stage 1 may be run only after the user's separate, explicit approval.
> Stage 0 (read-only) completed on the real keyboard (user-reported 2026-12-05, corroborated by `backups/stage0_diag_20261205_090749.txt`): 11/11 packets, `hid.write` returned 65 and `hid.read` returned 64 bytes for every exchange, all replies valid, 1.86-1.93 ms each, device closed. That confirms the 65-byte hidapi buffer / 64-byte wire handling and the MI_01 selection **on hardware** [PROTOCOL-CONFIRMED by Stage 0 diagnostics].

Script: `src/live_stage1.py` (tests: `tests/test_live_stage1.py`, 45 tests). Stage 0 files are unchanged. **175 tests pass** (130 before + 45 for Stage 1).

> **Revision 2 (after your review):** (1) the baseline is pinned by the SHA-256 of its raw file bytes; (2) the approved digests are fixed constants checked during plan construction, before any device is opened; (3) 15 regression tests added; a byte-identical copy of the Stage 0 backup is stored as the test fixture `tests/fixtures/stage0_backup_20261205_090749.json`. Nothing else changed. Still not run, not approved.

## 1. Objective (fixed in code, no options)
Change **only key A** (LED 45, buffer bytes **135, 136, 137**) from `FF 00 00` to **`00 FF AA`** (#00FFAA). There is no `--key` or `--color` option; `argparse` rejects them. Approved baseline: `backups/rgb_backup_20261205_090749.json` (SHA-256 `2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f`), taken by Stage 0; its A triplet is `FF 00 00` (also checked by the loader).

## 2. Commands the script can send (complete list)
`AA 10` (begin), `AA 11` (end), `AA 14` (read settings block, zero payload), `AA 22` (read RGB buffer, zero payload), `AA 23` (write RGB buffer, 7 chunks). Enforced by the transport allow-list `{0x10, 0x11, 0x14, 0x22, 0x23}` **before** anything reaches `hid.write`. **`AA 15` is not importable in the module and is refused by the transport; any other command (AA 12, 1A-20, 32, 34, 3C-3E, ...) is refused.** Packet cap 33 (11 read + 11 write + 11 verify). One request -> one reply, 1000 ms timeout, no retry, no loop, no recovery write. Only interface MI_01 (VID 36B0 / PID 3021 / interface 1 / 0xFF60 / 0x61, exactly one match, never Col05/MI_02).

## 3. Exact packet sequence and digests
Every packet is 64 bytes on the wire; hidapi buffer = `00` + packet (as proven by Stage 0). Digest = first 8 hex of SHA-256 over the concatenated packets of a step (the value you type).

| Step | What | Packets | Digest you type |
|---|---|---|---|
| 1.1 READ (fresh) | AA 10, AA 14 x2, AA 22 x7, AA 11 | 11 | `SEND 744db02f` |
| 1.3 WRITE | AA 10, AA 14 x2, AA 23 x7, AA 11 | 11 | `SEND 7deefd99` |
| 1.4 VERIFY | identical to 1.1 | 11 | `SEND 744db02f` |

(The first typed answer, before any device is opened, is `HUB CLOSED`.) The READ group is byte-identical to the Stage 0 group that worked on hardware and to all 4 captured HUB start-up read groups. The WRITE group has the shape of all 18 captured HUB write groups and is audited at run time.

### 3.1 READ / VERIFY group (all payload bytes 8-63 are zero)
```
01  aa 10 00 00 00 00 00 00  + 56 zero bytes
02  aa 14 00 00 38 00 00 00  + 56 zero bytes
03  aa 14 38 00 08 00 00 00  + 56 zero bytes
04  aa 22 00 00 38 00 00 00  + 56 zero bytes
05  aa 22 38 00 38 00 00 00  + 56 zero bytes
06  aa 22 70 00 38 00 00 00  + 56 zero bytes
07  aa 22 a8 00 38 00 00 00  + 56 zero bytes
08  aa 22 e0 00 38 00 00 00  + 56 zero bytes
09  aa 22 18 01 38 00 00 00  + 56 zero bytes
10  aa 22 50 01 30 00 00 00  + 56 zero bytes
11  aa 11 00 00 00 00 00 00  + 56 zero bytes
```

### 3.2 WRITE group (digest `7deefd99`, built from the approved baseline; `sha256` of all 11 packets = `7deefd9985408daed97cf052675e30ab8d5437e2f9f9535470f80c6b745407ae`)
```
01  AA 10 begin
    aa 10 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
02  AA 14 settings re-read, chunk 0 (56 B)
    aa 14 00 00 38 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
03  AA 14 settings re-read, chunk 1 (8 B)
    aa 14 38 00 08 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
04  AA 23 chunk 1/7, offset 0
    aa 23 00 00 38 00 00 00 80 00 ff fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe
05  AA 23 chunk 2/7, offset 56
    aa 23 38 00 38 00 00 00 fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe 55 ff 00 ff 00 ff 00 ff 55 aa ff 00 fe fe fe fe fe fe fe fe fe fe
06  AA 23 chunk 3/7, offset 112 (CONTAINS A: bytes 135-137)
    aa 23 70 00 38 00 00 00 fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe 00 ff aa 00 00 ff ff 00 00 ff aa 00 00 ff ff aa 00 ff ff 00 aa ff 55 00 ff 00 ff 00 aa ff fe fe fe
07  AA 23 chunk 4/7, offset 168
    aa 23 a8 00 38 00 00 00 aa 00 aa fe fe fe ff 55 00 ff 55 00 ff 55 00 ff 55 00 ff 55 00 ff 55 00 fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe
08  AA 23 chunk 5/7, offset 224
    aa 23 e0 00 38 00 00 00 fe ff 55 00 ff 55 00 ff 55 00 ff 55 00 ff 55 00 ff 55 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
09  AA 23 chunk 6/7, offset 280
    aa 23 18 01 38 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
10  AA 23 chunk 7/7, offset 336 (48 B)
    aa 23 50 01 30 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
11  AA 11 end
    aa 11 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
```
The write digest is a function of the live buffer. The script **requires the fresh read to equal the approved baseline byte for byte** (section 5), so this digest is exactly what will be sent, or nothing is written. If anything on the keyboard changed since Stage 0, the script aborts and a new baseline/digest needs a new approval.

## 4. Before / after
```
Before / after (the only difference):
  A  offset 135 (LED 45): #FF0000 -> #00FFAA
  bytes changed: 3 (135, 136, 137)   bytes identical: 381
  AA 23 chunks (offset, length): 
    (  0,56) bytes 0-55: identical to baseline
    ( 56,56) bytes 56-111: identical to baseline
    (112,56) bytes 112-167: CONTAINS the A change
    (168,56) bytes 168-223: identical to baseline
    (224,56) bytes 224-279: identical to baseline
    (280,56) bytes 280-335: identical to baseline
    (336,48) bytes 336-383: identical to baseline
```
Chunk 3 (offset 112), the only AA 23 packet that differs from a re-write of the unchanged baseline:
```
before: aa 23 70 00 38 00 00 00 fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe ff 00 00 00 00 ff ff 00 00 ff aa 00 00 ff ff aa 00 ff ff 00 aa ff 55 00 ff 00 ff 00 aa ff fe fe fe
after : aa 23 70 00 38 00 00 00 fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe 00 ff aa 00 00 ff ff 00 00 ff aa 00 00 ff ff aa 00 ff ff 00 aa ff 55 00 ff 00 ff 00 aa ff fe fe fe
```
(The three bytes at buffer offset 135-137 are packet bytes 8 + 23 = 31..33: `ff 00 00` -> `00 ff aa`.) Esc stays `80 00 ff` (#8000FF), all `fe fe fe` white keys and every other triplet are re-sent unchanged, as HUB does (a full-buffer write is how HUB changes one key).

## 5. Protections that keep the write to key A only
0. **Pins (checked offline, before any HID device is opened; `main()` returns 2 and never enumerates a device):**
   - `APPROVED_BASELINE_SHA256 = 2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f`. `load_baseline()` reads the file as raw bytes (`rb`, never modified) and refuses unless its SHA-256 equals this constant, **before** parsing anything. This pins every byte of the RGB buffer, the 64-byte settings block and the file text itself (even a re-formatted copy with identical values is refused).
   - `APPROVED_READ_DIGEST = 744db02f`, `APPROVED_WRITE_DIGEST = 7deefd99`, `APPROVED_VERIFY_DIGEST = 744db02f`: fixed constants, not derived from the loaded data. `build_plan()` aborts if any planned digest differs. At run time the write group rebuilt from the fresh read is compared with the **constant** `APPROVED_WRITE_DIGEST` (the earlier self-comparison with `plan.write.digest` is gone).
1. Target constants are fixed (`A`, offset 135, current `FF0000`, target `00FFAA`); `lookup("A")` must return offset 135; no CLI option for key or colour.
2. `assert_only_a_changes`: target buffer vs baseline differ in exactly bytes `[135, 136, 137]`, and the new bytes are `00 FF AA`.
3. `audit_write_step` (independent of the builder): the group is exactly `AA10 AA14 AA14 AA23x7 AA11`, contains no `AA 15`, the AA 23 payload reassembled equals the target buffer, and differs from the baseline only at `[135, 136, 137]`.
4. **Fresh read gates:** abort (nothing written) unless fresh A == `FF0000`, fresh 384 bytes == baseline, fresh settings block == baseline.
5. The write group is rebuilt from the **fresh** buffer, re-audited, and its digest must equal the approved digest `7deefd99`.
6. Both `AA 14` replies inside the write group must equal the read-back settings block **before the first `AA 23` is sent**.
7. Transport: re-validates every packet; each `AA 23` reply must echo its payload exactly (byte 7 = 0x55); any timeout, short write, wrong length or bad reply raises immediately.
8. Verification must show the device buffer equals the target exactly (so any collateral change would be reported as a failure).

## 6. Backup procedure
- Existing: the Stage 0 backup (`rgb_backup_20261205_090749.json`: 384 B RGB + 64 B settings, A `FF0000`), left untouched.
- Fresh backup: after the fresh read passes all gates and **before the first state-changing packet**, `save_backup()` writes `backups/rgb_backup_<time>.json` (refuses to overwrite) and the script **re-reads the file and checks it equals what was read**; if not, abort. Test: a fresh backup file already exists, with the expected contents, when the first `AA 23` reaches the (fake) device.

## 7. Verification procedure
1. Protocol: second read group (same 11 packets, `744db02f`); the reconstructed buffer must equal the target exactly and the settings block must be unchanged. A mismatch stops the run as `VERIFICATION FAILED` (listing the differing bytes); it is **not** retried.
2. Physical (you): look at key A. Expected #00FFAA (aquamarine). The script states that the read-back is not a physical confirmation. I will not claim a physical success unless you confirm it.
3. Optional afterwards (passive): open URX HUB and/or take a capture to see the same `AA 22` read-back.

## 8. What the first write does and does not test
Tests: whether `AA 23` alone (wrapped in `AA 10 / AA 14 x2 / AA 11`, **without** `AA 15`) changes A's colour in the device's read-back and on the LED. **Unknown / not tested:** whether the change is persistent across replug (HUB always followed its writes with `AA 15`; the effect of `AA 15` is unknown); whether LED shows it without `AA 15`. If A does not change as expected: **stop and report; `AA 15` is never added automatically** (your decision F3).

## 9. Failure and recovery procedure
No automatic recovery exists in the script by design. On any anomaly it stops, prints the phase and the matching message, closes the device in `finally` and exits (1; Ctrl+C -> 130).

| Phase of the stop | State of the keyboard | What you do |
|---|---|---|
| precondition / read / backup | unchanged (only read-only packets sent) | nothing; report the message to me |
| `writing` (inside the write group, incl. Ctrl+C) | **may be partially written**: some `AA 23` chunks may have been accepted | do not replug repeatedly; report; recover with a **separately approved** restore, or set A to `FF0000` again in URX HUB or by onboard Fn+Shift editing (user-observed method). Never "Reset RGB". |
| `written` / `verifying` | write completed, not verified | look at A, tell me what you see; read back via HUB or a new read-only run |
| verification failed | device acknowledged the write but the read-back differs | stop; report the byte list; no retry |

Notes: (a) a restore function exists (`run_restore` in `controller.py`, tested with fakes) but **there is no live restore script yet**; I will prepare one for review only if you ask. The fallback paths that need none of our code are URX HUB and the onboard editor. (b) Ctrl+C is honoured within about 1 s (every wait is bounded; 1000 ms reply timeout). Pressing it during the seven `AA 23` chunks is the one moment that can leave a partial write; avoid it.

## 10. How to run it (only after approval)
Dry (prints the plan, sends nothing, opens nothing): `python -I src/live_stage1.py --baseline backups/rgb_backup_20261205_090749.json`
Live: same command plus `--live`; type `HUB CLOSED`, then each `SEND <digest>` as shown. Close URX HUB first (also in the tray) and do not touch other keys or Fn combinations during the run.

## 11. Evidence and open risks
- [CONFIRMED offline] write group shape/order/headers/echo vs 18 captured groups; read group vs captures; 30 Stage 1 tests with a fake keyboard (flow, gates, anomalies at several points, no AA 15, cap, Ctrl+C, closure).
- [CONFIRMED on hardware, Stage 0] hidapi mechanics, MI_01 open, reads, 1.9 ms latency, 65/64-byte handling.
- [UNVERIFIED] any write on hardware; whether `AA 23` alone applies the colour; persistence; behaviour of a partial write.
- Design choice to review: the script is **strict**: any change of any key since Stage 0 aborts it (the approved digest then no longer applies). Say if you prefer a looser rule (then the write digest can only be shown after the fresh read).
- Residual risk: a half-sent `AA 23` sequence (timeout/Ctrl+C mid-group). Mitigated by lock-step, bounded waits, fresh backup, and the recovery paths above.

### Review-driven changes (Revision 2) and their tests
| Requirement | Implementation | Tests (`tests/test_live_stage1.py`) |
|---|---|---|
| Pin exact baseline | raw-file SHA-256 constant in `load_baseline` | A red but any other byte changed (6 positions) rejected; altered settings (3 positions) rejected; same values re-formatted rejected; wrong hash rejected before the HID device is opened (no `enumerate`, no device created, no prompt) |
| Pin approved digests | constants checked in `build_plan` (before opening) and in `run_stage1` | each of READ/WRITE/VERIFY constant enforced; `main --live` returns 2 without touching hid; source check that the constant, not the plan digest, is compared |
| Exact Stage 0 backup still yields the digests | fixture = byte-identical copy of the backup | `744db02f` / `7deefd99` / `744db02f` asserted with the real constants and no patching; full fake-keyboard run against the real baseline and real pins |
| Defence in depth | second layer when the hash pin is neutralised in a test | changed byte -> caught by the digest pin; altered settings -> caught by the fresh-settings gate; neither sends `AA 23` |

Note: the other flow tests use a *synthetic* baseline and monkeypatch the pins to that baseline's own values (documented in the fixture); the pins themselves are only tested unpatched.

## 12. Approval checklist (nothing runs until you tick these in chat)
- [ ] You reviewed the Revision 2 pins (section 5, item 0) and section 3 packets and digests (`7deefd99` write, `744db02f` read/verify) and section 4 comparison.
- [ ] You accept that `AA 23` is sent without `AA 15` and that the first test may show no change.
- [ ] You accept the strict gating and the recovery table (no automatic restore).
- [ ] URX HUB is fully closed; keyboard untouched since Stage 0 (A still red).
- [ ] You will type each confirmation yourself and watch key A.
- [ ] You tell me explicitly: "approved to run Stage 1".
