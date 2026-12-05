# Key to buffer-offset mapping

Offsets are byte offsets in the reassembled 384-byte RGB buffer (LED index = offset / 3).
"Supported" means the capture diff against the previous capture was exactly one triplet at that offset
with the expected colour (reproduce: `analysis/run_phase1.py`). Key identity comes from the experiment label (file name)
that the user supplied; the packets only prove which triplet changed.

| Key | Offset | LED idx | Colour seen | Evidence file | Status |
|---|---:|---:|---|---|---|
| Esc | 0 | 0 | 8000FF (full-buffer write, chosen by user in HUB) | URX_ENUM_AND_ESC_HUB | **Supported**: complete 384-byte write, only bytes 0-2 changed vs AA 22 read-back. (Older URX_ESC_RGB_TEST is an aborted capture; do not rely on it.) Physical colour change not yet reported by user. |
| Q | 90 | 30 | 55FF00 | Q_LIME | Supported |
| W | 93 | 31 | FF00FF | W_MAGENTA | Supported |
| E | 96 | 32 | 00FF55 | E_GREEN | Supported |
| R | 99 | 33 | AAFF00 | R_LIME_YELLOW | **New**: no prior claim; discovered by diff |
| A | 135 | 45 | FF0000 / 0000FF / 00FF00 | A_RGB_SEQUENCE | Supported (3 transactions differ only here) |
| S | 138 | 46 | 0000FF | S_BLUE | Supported |
| D | 141 | 47 | FF0000 | D_RED | Supported |
| F | 144 | 48 | FFAA00 | F_YELLOW | Supported |
| G | 147 | 49 | 00FFFF | G_CYAN | Supported |
| H | 150 | 50 | AA00FF | H_PURPLE | Supported |
| J | 153 | 51 | FF00AA | J_PINK | Supported |
| K | 156 | 52 | FF5500 | K_ORANGE | Supported |
| L | 159 | 53 | FF00FF | L_MAGENTA | Supported |
| ; | 162 | 54 | 00AAFF | SEMICOLON_BLUE | Supported |
| Enter | 168 | 56 | AA00AA | ENTER_PURPLE | Supported (index 55 / offset 165 is an unexplored gap) |

Not inferred: do not extrapolate the rest of the layout from these.

Evidence levels (added 2026-12-05): **Esc** is capture-confirmed *and* physically confirmed by the user. **R (99)** is a new capture-derived finding (no earlier claim) and is not physically confirmed. All other rows are capture-supported only. The onboard Fn+Shift editor (`hardware.md`, user-observed) has not been used for any mapping yet.
Caveat for the key identity of every row: it relies on the experiment labels, not on anything in the packets.

## Update 2026-12-05: Key A promoted to confirmed (user decision F1)
`src/key_mapping.py` now marks **A (offset 135, LED 45) `physically_confirmed=True`**, with the evidence source stored in `KeyInfo.evidence`:
the confirmation comes from the **user's onboard Fn+Shift edit of A** (blue -> red, seen physically) and the **matching URX HUB AA 22 read-back**, where only offset 135 changed `0000FF -> FF0000` (`ONBOARD_A_BASELINE_HUB_READBACK.pcapng` vs `ONBOARD_A_RED_HUB_READBACK.pcapng`), plus the earlier HUB captures (`A_RGB_SEQUENCE.pcapng`) that change only offset 135. It was originally **not** confirmed by a write sent by this project; see the Stage 1 update below. Esc remains confirmed by a HUB write the user saw. All other keys stay capture-supported only and are refused.

## Update 2026-12-05: Stage 1 evidence for A (USER-REPORTED)
Stage 1 (this project's own AA 23 write, no AA 15) changed **A (offset 135)** from `#FF0000` to `#00FFAA`. Per the user: read-back verification confirmed it, A physically changed red -> aquamarine, and kept it after unplug/reconnect. **User-reported, not independently observed by Claude.** `KeyInfo.evidence` for A now says so. **S (offset 138) is unchanged: capture-supported only, NOT physically confirmed**; Stage 2 will be its first physical check and S is promoted only after the user confirms which physical key changed.

## Update 2026-12-05: Stage 2 evidence for S (USER-REPORTED)
Stage 2 (this project's AA 23 write, no AA 15) was reported FULLY successful by the user (protocol read-back verified, and colours physically persisted after unplug/reconnect; both user-reported, kept as separate evidence kinds): **S (offset 138)** `#0000FF` -> `#FFFF00`, A kept `#00FFAA`. **User-reported, not independently observed by Claude.** Repo corroboration: pre-write backup `rgb_backup_20261205_094054.json` (S = 0000FF at offset 138, A = 00FFAA). `KeyInfo.evidence` for S records this. The `physically_confirmed` flag for S is **still False** in code (only the evidence text changed); promoting it needs the user's explicit decision.

## Update 2026-12-05: S promoted to physically confirmed (user decision)
`src/key_mapping.py` now has `physically_confirmed=True` for **S (offset 138, LED 46)** by the user's explicit decision. Basis: Stage 2 as reported by the user (blue -> yellow, kept after unplug/reconnect). **USER-REPORTED, not independently observed by Claude.** Confirmed keys: Esc, A, S. All other keys remain capture-supported only and are refused by the controller.
