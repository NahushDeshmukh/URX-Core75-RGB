"""Minimal HID report-descriptor extraction and decoder (offline, stdlib only)."""
from __future__ import annotations

import struct
from dataclasses import dataclass

from .pcap_parser import UsbPacket
from .rgb_reconstructor import DeviceId

GLOBAL = {0x0: "Usage Page", 0x1: "Logical Minimum", 0x2: "Logical Maximum", 0x3: "Physical Minimum",
          0x4: "Physical Maximum", 0x5: "Unit Exponent", 0x6: "Unit", 0x7: "Report Size", 0x8: "Report ID",
          0x9: "Report Count", 0xA: "Push", 0xB: "Pop"}
LOCAL = {0x0: "Usage", 0x1: "Usage Minimum", 0x2: "Usage Maximum"}
MAIN = {0x8: "Input", 0x9: "Output", 0xB: "Feature", 0xA: "Collection", 0xC: "End Collection"}


@dataclass
class Item:
    kind: str
    name: str
    value: int | None
    raw: bytes


def get_hid_report_descriptors(packets: list[UsbPacket], kb: DeviceId) -> dict[int, tuple[bytes, int]]:
    """interface number -> (descriptor bytes, packet index of the response).

    Matches GET_DESCRIPTOR(HID Report): bmRequestType 0x81, bRequest 6, wValue 0x2200, wIndex = interface.
    Uses the last complete response for each interface.
    """
    pend: dict[int, tuple[int, bytes]] = {}
    out: dict[int, tuple[bytes, int]] = {}
    for x in packets:
        if x.device != kb.device or x.transfer != 2:
            continue
        if not x.info & 1 and x.control_stage == 0 and len(x.data) == 8:
            pend[x.irp_id] = (x.index, x.data)
        elif x.info & 1 and x.irp_id in pend:
            _i, s = pend.pop(x.irp_id)
            bm, br, wv, wi, wl = struct.unpack("<BBHHH", s)
            if (bm, br, wv) == (0x81, 6, 0x2200) and x.data:
                out[wi] = (bytes(x.data), x.index)
    return out


def decode(desc: bytes) -> list[Item]:
    items, i = [], 0
    while i < len(desc):
        pre = desc[i]
        if pre == 0xFE:  # long item
            ln = desc[i + 1]
            items.append(Item("long", "Long Item", None, desc[i:i + 3 + ln]))
            i += 3 + ln
            continue
        size = {0: 0, 1: 1, 2: 2, 3: 4}[pre & 3]
        typ, tag = (pre >> 2) & 3, pre >> 4
        data = desc[i + 1:i + 1 + size]
        val = int.from_bytes(data, "little") if size else 0
        name = {0: MAIN, 1: GLOBAL, 2: LOCAL}.get(typ, {}).get(tag, f"?{typ}/{tag}")
        kind = {0: "main", 1: "global", 2: "local", 3: "reserved"}[typ]
        items.append(Item(kind, name, val, desc[i:i + 1 + size]))
        i += 1 + size
    return items


def pretty(desc: bytes) -> str:
    """Indented, human-readable listing."""
    depth, lines = 0, []
    for it in decode(desc):
        if it.name == "End Collection":
            depth -= 1
        v = "" if it.value is None else f" 0x{it.value:X}" if it.name.startswith(("Usage", "Report ID")) else f" {it.value}"
        if it.name in ("Input", "Output", "Feature"):
            v = f" 0x{it.value:02X} ({'Const' if it.value & 1 else 'Data'},{'Var' if it.value & 2 else 'Array'},{'Rel' if it.value & 4 else 'Abs'})"
        if it.name == "Collection":
            v = f" {it.value} ({ {0: 'Physical', 1: 'Application', 2: 'Logical'}.get(it.value, '?') })"
        lines.append(f"{it.raw.hex(' '):<14}  {'  ' * depth}{it.name}{v}")
        if it.name == "Collection":
            depth += 1
    return "\n".join(lines)


def report_summary(desc: bytes) -> dict:
    """Per (report type, report id): total payload bits, plus top-level usage page/usage."""
    gl: dict[str, int] = {}
    usages: list[int] = []
    totals: dict[tuple[str, int], int] = {}
    top = None
    for it in decode(desc):
        if it.kind == "global":
            gl[it.name] = it.value
        elif it.name == "Usage":
            usages.append(it.value)
        elif it.name == "Collection":
            if top is None:
                top = (gl.get("Usage Page"), usages[-1] if usages else None)
            usages = []
        elif it.name in ("Input", "Output", "Feature"):
            key = (it.name.lower(), gl.get("Report ID", 0))
            totals[key] = totals.get(key, 0) + gl.get("Report Size", 0) * gl.get("Report Count", 0)
            usages = []
    return dict(top=top, bits=totals, bytes={k: v // 8 for k, v in totals.items()})
