"""Locate the keyboard in a capture, extract AA 23 OUT packets, reassemble RGB buffers.

Everything here is *observational*: header field meanings (offset/length) are decoded
from the bytes and then cross-checked; nothing assumes 7 chunks / 56 bytes / 384 bytes.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

from .pcap_parser import UsbPacket

VID, PID = 0x36B0, 0x3021
RGB_CMD = b"\xaa\x23"


@dataclass(frozen=True)
class DeviceId:
    bus: int
    device: int
    vid: int
    pid: int
    evidence_packet: int


def find_devices(packets: list[UsbPacket]) -> list[DeviceId]:
    """Device descriptors seen in GET_DESCRIPTOR(DEVICE) completions."""
    out = []
    for p in packets:
        d = p.data
        if (p.transfer == 2 and p.info & 1 and p.endpoint == 0x80 and len(d) >= 18
                and d[0] == 18 and d[1] == 1):
            vid, pid = struct.unpack_from("<HH", d, 8)
            out.append(DeviceId(p.bus, p.device, vid, pid, p.index))
    return out


def find_keyboard(packets: list[UsbPacket]) -> DeviceId | None:
    for d in find_devices(packets):
        if (d.vid, d.pid) == (VID, PID):
            return d
    return None


@dataclass(frozen=True)
class Chunk:
    packet_index: int
    raw: bytes            # full 64-byte OUT packet as captured
    header: bytes         # first 8 bytes
    offset: int           # decoded from header[2:4] little-endian (hypothesis, validated below)
    length: int           # decoded from header[4:6] little-endian (hypothesis, validated below)
    payload: bytes        # raw[8:]
    echo_index: int | None = None
    echo_raw: bytes | None = None


@dataclass
class Transaction:
    """A run of consecutive AA 23 OUT chunks (no other OUT traffic in between)."""
    chunks: list[Chunk]
    buffer: bytearray = field(default_factory=bytearray)
    covered: bytearray = field(default_factory=bytearray)  # 1 where a byte was written
    problems: list[str] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.buffer)

    @property
    def first_packet(self) -> int:
        return self.chunks[0].packet_index


def keyboard_out_packets(packets: list[UsbPacket], kb: DeviceId) -> list[UsbPacket]:
    return [p for p in packets
            if p.bus == kb.bus and p.device == kb.device and p.host_to_device_data and p.transfer != 2]


def keyboard_in_packets(packets: list[UsbPacket], kb: DeviceId) -> list[UsbPacket]:
    return [p for p in packets
            if p.bus == kb.bus and p.device == kb.device and p.is_in_endpoint and p.info & 1
            and p.transfer != 2 and p.data]


def build_transactions(packets: list[UsbPacket], kb: DeviceId) -> list[Transaction]:
    outs = keyboard_out_packets(packets, kb)
    ins = keyboard_in_packets(packets, kb)
    txs: list[Transaction] = []
    cur: list[Chunk] = []
    for p in outs:
        if p.data[:2] == RGB_CMD and len(p.data) >= 8:
            h = p.data[:8]
            off, ln = struct.unpack_from("<HH", h, 2)
            # pair with the first IN packet after this OUT that echoes the same command bytes
            echo = next((i for i in ins if i.index > p.index and i.data[:6] == h[:6]), None)
            cur.append(Chunk(p.index, p.data, h, off, ln, p.data[8:],
                             echo.index if echo else None, echo.data if echo else None))
        elif cur:
            txs.append(_assemble(cur))
            cur = []
    if cur:
        txs.append(_assemble(cur))
    return txs


def _assemble(chunks: list[Chunk]) -> Transaction:
    tx = Transaction(chunks)
    end = max(c.offset + c.length for c in chunks)
    tx.buffer = bytearray(end)
    tx.covered = bytearray(end)
    for c in chunks:
        if len(c.payload) < c.length:
            tx.problems.append(f"pkt {c.packet_index}: payload {len(c.payload)}B < declared length {c.length}")
        data = c.payload[: c.length]
        for i, b in enumerate(data):
            pos = c.offset + i
            if tx.covered[pos] and tx.buffer[pos] != b:
                tx.problems.append(f"pkt {c.packet_index}: overlap conflict at {pos}")
            tx.buffer[pos] = b
            tx.covered[pos] = 1
        pad = c.payload[c.length:]
        if any(pad):
            tx.problems.append(f"pkt {c.packet_index}: non-zero bytes after declared length")
    if not all(tx.covered):
        gaps = [i for i, v in enumerate(tx.covered) if not v]
        tx.problems.append(f"gaps in buffer: {len(gaps)} uncovered bytes, first at {gaps[0]}")
    offs = [c.offset for c in chunks]
    if offs != sorted(offs):
        tx.problems.append(f"chunks not in ascending offset order: {offs}")
    return tx


def triplets(buf: bytes) -> list[tuple[int, int, int]]:
    return [tuple(buf[i:i + 3]) for i in range(0, len(buf) - len(buf) % 3, 3)]


def hex_color(t: tuple[int, int, int]) -> str:
    return "#%02X%02X%02X" % t


@dataclass
class IfaceInfo:
    number: int
    alt: int
    cls: int
    subcls: int
    proto: int
    hid_report_desc_len: int | None = None
    endpoints: list[tuple[int, int, int, int]] = field(default_factory=list)  # (addr, attr, maxpkt, interval)


def get_config_descriptor(packets: list[UsbPacket], kb: DeviceId) -> tuple[bytes, int] | None:
    """Return (descriptor_bytes, packet_index) of a GET_DESCRIPTOR(CONFIGURATION) response."""
    for p in packets:
        d = p.data
        if (p.device == kb.device and p.transfer == 2 and p.info & 1 and p.endpoint == 0x80
                and len(d) >= 9 and d[1] == 2 and struct.unpack_from("<H", d, 2)[0] == len(d)):
            return bytes(d), p.index
    return None


def parse_config_descriptor(d: bytes) -> list[IfaceInfo]:
    out: list[IfaceInfo] = []
    i = 0
    while i + 2 <= len(d) and d[i] >= 2:
        ln, typ = d[i], d[i + 1]
        if typ == 4:
            out.append(IfaceInfo(d[i + 2], d[i + 3], d[i + 5], d[i + 6], d[i + 7]))
        elif typ == 0x21 and out and ln >= 9:  # HID descriptor: report descriptor length at bytes 7-8
            out[-1].hid_report_desc_len = struct.unpack_from("<H", d, i + 7)[0]
        elif typ == 5 and out:
            out[-1].endpoints.append((d[i + 2], d[i + 3], struct.unpack_from("<H", d, i + 4)[0], d[i + 6]))
        i += ln
    return out
