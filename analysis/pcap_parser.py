"""Read-only PCAPNG + USBPcap parser (stdlib only).

Never writes anywhere. Files are opened with mode "rb".
Supports pcapng Section Header / Interface Description / Enhanced Packet blocks
with link type 249 (LINKTYPE_USBPCAP), little-endian sections.
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

LINKTYPE_USBPCAP = 249
BLOCK_SHB = 0x0A0D0D0A
BLOCK_IDB = 0x00000001
BLOCK_EPB = 0x00000006

TRANSFER_NAMES = {0: "isoch", 1: "interrupt", 2: "control", 3: "bulk"}


class PcapError(Exception):
    pass


@dataclass(frozen=True)
class UsbPacket:
    index: int            # 1-based packet number within the file (Wireshark frame number)
    timestamp: float      # seconds (assumes default if_tsresol of 1e-6)
    bus: int
    device: int
    endpoint: int         # raw endpoint byte (bit 7 = IN)
    transfer: int         # 0 isoch, 1 interrupt, 2 control, 3 bulk
    function: int
    irp_id: int
    usbd_status: int
    info: int             # bit0: 1 = device->host (completion), 0 = host->device (submission)
    control_stage: int | None
    data: bytes           # payload after the USBPcap header(+stage byte)

    @property
    def is_in_endpoint(self) -> bool:
        return bool(self.endpoint & 0x80)

    @property
    def host_to_device_data(self) -> bool:
        """True if `data` travels host->device in this packet.

        USBPcap emits each URB twice: a submission (info bit0 = 0) and a completion
        (info bit0 = 1). For an OUT endpoint the data is present on the submission;
        for an IN endpoint it is present on the completion.
        For control transfers direction depends on bmRequestType, handled by callers.
        """
        if self.transfer == 2:
            return False
        return (not self.is_in_endpoint) and (self.info & 1) == 0

    @property
    def endpoint_label(self) -> str:
        return f"0x{self.endpoint:02X}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _iter_blocks(data: bytes) -> Iterator[tuple[int, bytes]]:
    off = 0
    n = len(data)
    while off < n:
        if off + 12 > n:
            raise PcapError(f"truncated block header at offset {off}")
        btype, blen = struct.unpack_from("<II", data, off)
        if blen < 12 or blen % 4 or off + blen > n:
            raise PcapError(f"bad block length {blen} at offset {off}")
        trailer = struct.unpack_from("<I", data, off + blen - 4)[0]
        if trailer != blen:
            raise PcapError(f"block length mismatch at offset {off}")
        yield btype, data[off + 8 : off + blen - 4]
        off += blen


def parse_usbpcap_record(index: int, ts: float, frame: bytes) -> UsbPacket:
    if len(frame) < 27:
        raise PcapError(f"frame {index}: too short for USBPcap header")
    hlen, irp_id, status, function, info, bus, device, endpoint, transfer, dlen = struct.unpack_from(
        "<HQIHBHHBBI", frame, 0
    )
    stage = None
    if transfer == 2:
        if len(frame) < 28:
            raise PcapError(f"frame {index}: control packet missing stage byte")
        stage = frame[27]
    data = frame[hlen : hlen + dlen]
    return UsbPacket(index, ts, bus, device, endpoint, transfer, function, irp_id, status, info, stage, data)


def read_pcapng(path: str | Path) -> list[UsbPacket]:
    """Parse a USBPcap pcapng file into packets. Read-only."""
    path = Path(path)
    with open(path, "rb") as f:
        data = f.read()
    packets: list[UsbPacket] = []
    link_ok = False
    seen_shb = False
    for btype, body in _iter_blocks(data):
        if btype == BLOCK_SHB:
            seen_shb = True
            if struct.unpack_from("<I", body, 0)[0] != 0x1A2B3C4D:
                raise PcapError("only little-endian pcapng supported")
        elif btype == BLOCK_IDB:
            linktype = struct.unpack_from("<H", body, 0)[0]
            if linktype != LINKTYPE_USBPCAP:
                raise PcapError(f"unsupported link type {linktype}")
            link_ok = True
        elif btype == BLOCK_EPB:
            if not link_ok:
                raise PcapError("EPB before IDB")
            _iface, ts_hi, ts_lo, caplen, origlen = struct.unpack_from("<IIIII", body, 0)
            if caplen != origlen:
                raise PcapError(f"packet {len(packets)+1} truncated in capture ({caplen}/{origlen})")
            frame = body[20 : 20 + caplen]
            ts = ((ts_hi << 32) | ts_lo) / 1e6
            packets.append(parse_usbpcap_record(len(packets) + 1, ts, frame))
    if not seen_shb:
        raise PcapError("no section header block: not a pcapng file")
    return packets
