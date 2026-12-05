"""Key -> LED index. Offsets come from docs/key_mapping.md (capture-supported).

`physically_confirmed` means the user saw the key change on the real keyboard through a write we know the
content of. Only such keys may be targeted by this prototype.
"""
from __future__ import annotations

from dataclasses import dataclass

from .protocol import ProtocolError


@dataclass(frozen=True)
class KeyInfo:
    name: str
    offset: int                 # byte offset in the 384-byte buffer (offset % 3 == 0)
    physically_confirmed: bool
    evidence: str = ""          # where the confirmation (or lack of it) comes from; never drop this

    @property
    def led(self) -> int:
        return self.offset // 3


_CAPTURE_SUPPORTED = {"Q": 90, "W": 93, "E": 96, "R": 99, "A": 135, "S": 138, "D": 141, "F": 144, "G": 147,
                      "H": 150, "J": 153, "K": 156, "L": 159, ";": 162, "Enter": 168}

_ESC_EVIDENCE = "HUB write of #8000FF to Esc (URX_ENUM_AND_ESC_HUB.pcapng); the user saw the LED change (Phase 3B)"
# A: promoted by the user's decision on 2026-12-05 (F1). The confirmation is NOT from a write we sent: it comes from the
# user's onboard Fn+Shift edit of A (blue -> red, observed physically) and the matching URX HUB AA 22 read-back, where
# only offset 135 changed 0000FF -> FF0000 (ONBOARD_A_BASELINE_HUB_READBACK.pcapng vs ONBOARD_A_RED_HUB_READBACK.pcapng),
# plus the earlier HUB captures where A_RGB_SEQUENCE changes only offset 135.
_A_EVIDENCE = ("user-observed onboard edit of A + matching AA 22 read-back at offset 135 (0000FF -> FF0000, only triplet "
               "changed); ALSO USER-REPORTED (2026-12-05): Stage 1 (this project's AA 23 write, no AA 15) changed A red -> #00FFAA, "
               "read-back verified, seen physically, and kept after unplug/reconnect (not independently observed by Claude)")

KEYS: dict[str, KeyInfo] = {"Esc": KeyInfo("Esc", 0, True, _ESC_EVIDENCE)}
KEYS.update({n: KeyInfo(n, o, False, "capture-supported only") for n, o in _CAPTURE_SUPPORTED.items()})
KEYS["A"] = KeyInfo("A", 135, True, _A_EVIDENCE)
# S: capture-supported (S_BLUE.pcapng) PLUS the user's report that Stage 2 (2026-12-05) changed S #0000FF -> #FFFF00 successfully.
# PROMOTED to physically_confirmed=True on 2026-12-05 by the user's explicit decision (the user states A and S were physically
# confirmed, incl. persistence after unplug/reconnect). The confirmation is USER-REPORTED, not independently observed by Claude.
_S_EVIDENCE = ("capture-supported (S_BLUE.pcapng, offset 138); ALSO USER-REPORTED (2026-12-05): Stage 2 (this project's AA 23 write, "
               "no AA 15) changed S #0000FF -> #FFFF00 while A stayed #00FFAA, reported fully successful incl. read-back and persistence after reconnect (user-reported; not independently observed by Claude); "
               "promoted to physically_confirmed by the user's decision 2026-12-05 (USER-REPORTED physical confirmation)")
KEYS["S"] = KeyInfo("S", 138, True, _S_EVIDENCE)


def lookup(name: str, require_confirmed: bool = True) -> KeyInfo:
    key = next((k for n, k in KEYS.items() if n.lower() == name.lower()), None)
    if key is None:
        raise ProtocolError(f"unknown key {name!r}")
    if require_confirmed and not key.physically_confirmed:
        raise ProtocolError(f"key {key.name!r} has capture evidence but is not physically confirmed: refusing to write it")
    return key
