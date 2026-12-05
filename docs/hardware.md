# Hardware notes: URX Core75 SE

Evidence labels used throughout this file and in HANDOFF.md:
- **[PROTOCOL-CONFIRMED]**: reproduced from USB captures or live read-only enumeration by code in this repo.
- **[USER-OBSERVED]**: seen physically by the user on the keyboard. Not verified by any packet capture yet.
- **[HYPOTHESIS]**: plausible inference, not proven.

## Identification [PROTOCOL-CONFIRMED]
- USB VID 0x36B0, PID 0x3021, bcdDevice 0x0104. Strings: manufacturer `URX`, product `URX Core75 SE`, serial `0123456789`.
- Windows re-enumerates the device at a different USB address between sessions (seen: 7, 9, 10). Identify by VID/PID, never by address.
- Config descriptor: 3 HID interfaces. Interface 0 (MI_00): keyboard, EP 0x81 IN. Interface 1 (MI_01): vendor, EP 0x82 IN + EP 0x03 OUT, 64 B, usage page 0xFF60 usage 0x61, report ID 0, 64 B in/out, no feature report (raw 34-byte descriptor captured). Interface 2 (MI_02): Col01 mouse, Col02 system control, Col03 consumer, Col04 keyboard (report ID 6), **Col05 vendor 0xFF00 report ID 5 (63 B in/out)**.
- RGB traffic from URX HUB uses MI_01 only. MI_02&Col05 is a different interface and must not be written to.
- Sources: `phase1_report.md`, `phase3a_report.md`, `phase3b_report.md`, `protocol.md`.

## Onboard (no software) per-key RGB editing [USER-OBSERVED]
Reported by the user on 2026-12-05. **No USB capture of this process exists yet; nothing about its protocol, memory or persistence is known.**

Procedure:
1. Press **Fn + Shift** to enter editing mode.
2. The **Caps Lock** and **Windows** keys blink white (mode indicator).
3. Physically click the key whose colour should change.
4. Each further click on that same key cycles to the next colour in the palette below.
5. Press **Fn + Shift** again to exit editing mode.

Observed palette, in cycle order (15 states):

| # | Hex | # | Hex | # | Hex |
|---:|---|---:|---|---:|---|
| 1 | FF0000 | 6 | 00FF00 | 11 | AA00FF |
| 2 | FF5500 | 7 | 00FFAA | 12 | FF00FF |
| 3 | FFAA00 | 8 | 00FFFF | 13 | FF00AA |
| 4 | FFFF00 | 9 | 00AAFF | 14 | FEFEFE (white) |
| 5 | AAFF00 | 10 | 0000FF | 15 | 000000 (LED off) |

Cross-reference with the captures (computed offline, 2026-12-05) [PROTOCOL-CONFIRMED about the captures, HYPOTHESIS about meaning]:
- 13 of the 15 palette values occur as triplets in captured 384-byte AA 23/AA 22 buffers; `FFFF00` and `00FFAA` never occur. Most of those captured colours were chosen by us in HUB, so this is weak evidence.
- Captures also contain colours that are not in the palette (`00FF55`, `55FF00`, `8000FF`, `AA00AA`): URX HUB can write arbitrary RGB, the onboard editor cycles a fixed list.
- HYPOTHESIS: the onboard palette uses the same 3-byte R,G,B encoding as the HUB buffer, including `FE FE FE` for white (note: not `FF FF FF`) and `00 00 00` for off. Unproven.
- HYPOTHESIS: the 47 `000000` and 12 `FF5500` triplets that appear unchanged in every capture (never touched by any experiment) may be unused LED slots or onboard defaults. Unproven.

Unknown (do not assume):
- Whether onboard edits change the same device buffer that AA 22 reads and AA 23 writes, or a separate store.
- Whether onboard edits persist across power cycle / replug (flash vs volatile), and whether HUB sees them.
- What USB traffic, if any, the keyboard emits or receives during editing (Fn is usually not visible to the host).
- Whether the key cycle position is stored per key (the next click continues from the key's current colour, or always from #1?), and whether the cycle starts at FF0000 for every key.
- Whether the onboard cycle can reach colours HUB wrote that are not in the palette, and what the first click does to such a key.
- Whether Fn+Shift mode interacts with HUB if both are used.
- Whether this affects only per-key colours or also effects/brightness.
- Idea to test (HYPOTHESIS about usefulness): edit one key onboard, then open URX HUB (its start-up is read-only: AA 22 reads the whole buffer) in a capture. The AA 22 reply would show which triplet changed, mapping that key to an offset without any write from us.

Next investigation: passive USB capture of this procedure. See `HANDOFF.md`, section "Exact next task".

### Update 2026-12-05: capture A result
Passive capture `ONBOARD_RGB_EDIT_A.pcapng` shows no traffic on the vendor endpoints (0x03/0x82/0x07/0x86) and no AA commands; only boot-keyboard EP 0x81 reports (Ctrl, usage 0x06). See `docs/protocol.md`. The palette list is user-recalled with unconfirmed cycle order. Persistence, buffer relation and HUB interaction remain unknown.

### Update 2026-12-05: red capture result
`ONBOARD_A_RED_HUB_READBACK.pcapng`: after an onboard edit of A (blue -> 4 clicks, LED went off on the way -> red, user-observed), HUB's AA 22 read-back shows A (offset 135) = FF0000 versus 0000FF in the baseline, and no other triplet changed. So onboard edits are stored in the device and visible through the HUB read path. The recalled 15-colour order is not consistent with 4 clicks (blue->off->red) and is unconfirmed; persistence across replug untested.
