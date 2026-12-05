# Phase 7: two keys in one RGB transaction, review packet (Stage 2)

> **OUTCOME (added 2026-12-05): Stage 2 was approved and run by the user and reported FULLY SUCCESSFUL, including read-back verification and persistence after reconnect (both user-reported; see `docs/HANDOFF.md`). The status line and approval checklist below are the pre-run review text, kept as history.**
> **Revision 3 (2026-12-05): Stage 1 result recorded, user confirmations incorporated (item 0 below). No change to `src/live_stage2.py`, packets or digests.**
> **Status: PREPARED FOR REVIEW. NOT EXECUTED. NOT APPROVED.** The HID device was not opened, no USB command was sent and no `AA 23` packet was sent while preparing this. Stage 2 may be run only after the user's separate, explicit approval.

Script `src/live_stage2.py`; tests `tests/test_live_stage2.py` (36 tests). Stage 0 and Stage 1 scripts, tests and backups were **not modified**. **211 tests pass** (175 before + 36 new).

## 0. Things to confirm or correct before approving (assumptions I had to make)
0. **CONFIRMED BY YOU (this revision):** (a) Stage 1 SUCCESS: write completed, read-back verified, A physically red -> aquamarine, kept after unplug/reconnect (user-reported, not independently observed by me; recorded as such in HANDOFF/experiments/protocol/key_mapping). (b) Yellow = `#FFFF00`. (c) S offset 138 accepted as capture-supported; Stage 2 is its first physical check; **S stays physically unconfirmed** until you confirm which key changed. Items 1-3 below are the original questions, now answered.
1. *(Answered, see item 0; original text:)* **Stage 1 outcome is not recorded in the repo.** Your request treats A as aquamarine now. What I can verify offline: `backups/rgb_backup_20261205_092027.json` (written at 09:20, i.e. Stage 1 reached its backup step) is byte-identical to the Stage 0 baseline (same SHA-256), so A was red when Stage 1 started. Whether the `AA 23` was sent, verified, and what you saw on the LED is **user-stated only** and not yet logged by me. Stage 2 does **not** rely on it: it reads the device and aborts unless A is `#00FFAA`. Please tell me the Stage 1 result so I can record it (HANDOFF/experiments) and answer the open question "does `AA 23` alone work".
2. **"Yellow" = `#FFFF00`** (pure yellow, also the 4th colour in your recalled onboard palette). Note the earlier HUB capture `F_YELLOW` used `FFAA00` (orange-yellow). If you want a different value, the write digest changes and I must regenerate and re-pin it.
3. **Key S is not physically confirmed** (`key_mapping.py`: capture-supported only, from `S_BLUE.pcapng`: only offset 138 changed, labelled S by you; the Stage 0 buffer shows `0000FF` at 138, consistent with S being blue). The project rule refuses unconfirmed keys. For this test only, `live_stage2.py` waives that rule for S at offset 138 via `lookup("S", require_confirmed=False)`; `key_mapping.py` is **not** changed (S stays unconfirmed). Seeing S turn yellow would be its first physical confirmation; if another key changes instead, the offset-138 mapping is wrong. In the Stage 0 buffer exactly one triplet reads `0000FF` (offset 138), which fits S being the only blue key, but that is still indirect: the identity of S rests on the capture label and your statement.
4. **Requirement 5 wording:** you wrote "exactly six bytes should differ ... more precisely, only S's three bytes may differ". I implemented the precise form: **exactly three bytes differ from the fresh baseline (S: 138, 139, 140)**; A's three bytes (135-137) are *checked* to be `00 FF AA` before and after and are not among the changed bytes. (Against the *Stage 0* buffer six bytes would differ, A from Stage 1 plus S, which the test suite also asserts.)
5. **Expected baseline is derived, not read from a file:** the keyboard must equal the Stage 0 backup (pinned by SHA-256) with only A set to `00FFAA`, and that 384-byte buffer is itself pinned by a SHA-256 constant. So if anything else changed since Stage 0 (any key, any byte) Stage 2 aborts and a new approval is needed (same strictness as Stage 1).

## 1. Objective (fixed in code, no options)
In ONE `AA 23` transaction: **S** (LED 46, bytes **138, 139, 140**) `00 00 FF` -> **`FF FF 00`**; **A** (LED 45, bytes 135-137) stays `00 FF AA`. All other 381 bytes of the buffer (including A's three) are re-sent unchanged (HUB writes the full 384 bytes for any single change). No `--key`/`--color` option exists.

## 2. Commands the script can send (complete list)
`AA 10`, `AA 11`, `AA 14` (zero payload), `AA 22` (zero payload), `AA 23`. Enforced by the transport allow-list `{0x10, 0x11, 0x14, 0x22, 0x23}` before anything reaches `hid.write`. **`AA 15` is not importable in the module and is refused by the transport; no other command is possible.** Cap 33 packets (11 read + 11 write + 11 verify), lock-step, 1000 ms timeout, no retry, no loop, no recovery write. Interface MI_01 only.

## 3. Exact packet sequence and digests
| Step | Packets | Digest to type |
|---|---|---|
| 2.1 READ (fresh) | AA 10, AA 14 x2, AA 22 x7, AA 11 | `SEND 744db02f` |
| 2.3 WRITE | AA 10, AA 14 x2, AA 23 x7, AA 11 | `SEND f7bd2ace` |
| 2.4 VERIFY | identical to 2.1 | `SEND 744db02f` |

Pinned constants: `APPROVED_READ_DIGEST = 744db02f`, `APPROVED_WRITE_DIGEST = f7bd2ace`, `APPROVED_VERIFY_DIGEST = 744db02f`; SHA-256 of the 11 write packets = `f7bd2aceb3033de227dee37f75f11807b62e98d6522f6f6f35ca33910649d719`. They are checked during plan construction (offline, before any device is opened) and again against the **constant** at run time.

### 3.1 READ / VERIFY group (identical to the Stage 0 group that worked on hardware)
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
### 3.2 WRITE group (digest `f7bd2ace`)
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
06  AA 23 chunk 3/7, offset 112 (CONTAINS A unchanged at 135-137 and S at 138-140)
    aa 23 70 00 38 00 00 00 fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe 00 ff aa ff ff 00 ff 00 00 ff aa 00 00 ff ff aa 00 ff ff 00 aa ff 55 00 ff 00 ff 00 aa ff fe fe fe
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
Only chunk 3 differs from a write of the expected (pre-write) buffer:
```
expected: aa 23 70 00 38 00 00 00 fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe 00 ff aa 00 00 ff ff 00 00 ff aa 00 00 ff ff aa 00 ff ff 00 aa ff 55 00 ff 00 ff 00 aa ff fe fe fe
target  : aa 23 70 00 38 00 00 00 fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe fe 00 ff aa ff ff 00 ff 00 00 ff aa 00 00 ff ff aa 00 ff ff 00 aa ff 55 00 ff 00 ff 00 aa ff fe fe fe
```
(Packet bytes 31-33 = A, `00 ff aa`, unchanged; bytes 34-36 = S, `00 00 ff` -> `ff ff 00`.)

## 4. Buffer diff
```
Before / after (S changes; A is only checked, not changed):
  S  offset 138 (LED 46): #0000FF -> #FFFF00
  A  offset 135 (LED 45): #00FFAA -> #00FFAA   (must stay #00FFAA)
  bytes changed: 3 (138, 139, 140)   bytes identical: 381 (including A's 3 bytes, 135-137)
  AA 23 chunks (offset, length):
    (  0,56) bytes 0-55: identical to the expected buffer
    ( 56,56) bytes 56-111: identical to the expected buffer
    (112,56) bytes 112-167: CONTAINS the S change (and the unchanged A triplet)
    (168,56) bytes 168-223: identical to the expected buffer
    (224,56) bytes 224-279: identical to the expected buffer
    (280,56) bytes 280-335: identical to the expected buffer
    (336,48) bytes 336-383: identical to the expected buffer
```

## 5. Baseline requirements (all must hold or nothing is written)
Offline, before any device: Stage 0 backup raw-file SHA-256 = `2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f`; derived expected buffer SHA-256 = `4670469c10e2a170ebf2059fee6c7619560d3d4850e21438ecca1d100c204cf3`; planned digests equal the constants; target buffer differs from the expected buffer in exactly `[138, 139, 140]` and carries A = `00FFAA`; AA 23 payload audited independently.
After the fresh read (live): **A == `#00FFAA`**, **S == `#0000FF`**, the whole fresh 384 bytes == the expected buffer, the settings block == the Stage 0 settings block. Any difference: abort, nothing written (and no backup is needed because nothing state-changing was sent).

## 6. Backup procedure
Fresh backup `backups/rgb_backup_<time>.json` is written **after** all gates pass and **before** the first state-changing packet, then re-read and compared with what was read (abort on mismatch). It will hold the state with A aquamarine and S blue. The Stage 0 and Stage 1 backups are never touched. Test: a fresh backup with the expected contents already exists when the first `AA 23` reaches the fake device.

## 7. Verification
A second read group (`744db02f`): the reconstructed buffer must equal the target exactly, the settings block must be unchanged, **A must read `#00FFAA`** and **S must read `#FFFF00`**. The script prints both values. Any difference = `VERIFICATION FAILED`, stop, no retry (tests cover: write acknowledged but not applied; device corrupting A; device changing another LED). A read-back is **not** a physical confirmation: please look at S (yellow) and A (still aquamarine) and tell me.

## 8. Confirmation prompts (typed by you)
1. `HUB CLOSED` (before any device is opened; anything else aborts).
2. `SEND 744db02f` for the fresh read (the 11 packets and their purpose are printed first).
3. `SEND f7bd2ace` for the write; the screen first shows `*** THIS STEP CHANGES THE KEYBOARD ***` and the before/after table.
4. `SEND 744db02f` for the verification read.
A wrong or empty answer aborts (nothing further sent). Stage 1's write digest `7deefd99` is rejected.

## 9. Failure behaviour and recovery
Same engine as Stage 1: lock-step, first anomaly (timeout, short write, wrong length, bad/unexpected reply, pending stale input, settings changed between reads, mismatch) stops everything, closes the device in `finally`, exits 1 (Ctrl+C -> 130). **No retry and no automatic recovery write.**

| Phase of the stop | State | What you do |
|---|---|---|
| precondition / read / backup | unchanged (read-only packets only) | report the message; if it says A or S differs, tell me what the keys show |
| `writing` (incl. Ctrl+C inside the 7 AA 23 chunks) | **may be partially written**: S and/or other keys could be wrong | report; recover with a separately approved restore of the fresh backup, or set S back to blue `0000FF` (and A to `00FFAA`) in URX HUB or by onboard Fn+Shift editing. Never "Reset RGB" |
| `written` / `verifying` | write completed, not verified | look at S and A, tell me; read back via HUB or a new read-only run |
| verification failed | acknowledged but read-back differs | report the printed byte list; no retry |

There is still **no live restore script**; I will prepare one for review only if you ask. Ctrl+C is honoured within about 1 s; avoid it during the seven `AA 23` chunks.

## 10. How to run (only after approval)
Dry: `python -I src/live_stage2.py --baseline backups/rgb_backup_20261205_090749.json`. Live: same plus `--live`. Close URX HUB (also in the tray) first; do not touch other keys or Fn combinations during the run.

## 11. Evidence and open risks
- [CONFIRMED offline] write-group shape equals the captured/verified structure (same builder as Stage 1); 36 Stage 2 tests with a fake keyboard (pins, diff audit, gates for A and S, anomalies, collateral-change detection, no AA 15, cap, Ctrl+C, closure). 211 tests pass.
- [CONFIRMED on hardware] Stage 0 reads (diag file in repo).
- [USER-REPORTED] Stage 1: AA 23 alone applied the colour to A, read-back verified, persisted across replug. No Stage 1 diag file in the repo.
- [UNVERIFIED] S offset 138 physically; partial-write behaviour; AA 15's purpose; behaviour of a second write after Stage 1.
- Strict gating (any drift aborts) is deliberate; say if you want a looser rule.

## 12. Approval checklist
- [x] You told me the Stage 1 result (success, user-reported).
- [x] You confirmed yellow = `#FFFF00`.
- [x] You accepted that S's offset is capture-supported only and that this test is its first physical check.
- [ ] You reviewed the packets/digests above and the diff.
- [ ] URX HUB fully closed; keyboard untouched since Stage 1.
- [ ] You will type each confirmation and watch S and A.
- [ ] You say explicitly: "approved to run Stage 2".
