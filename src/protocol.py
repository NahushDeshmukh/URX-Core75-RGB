"""Packet construction and validation for the URX Core75 SE vendor protocol (MI_01).

PURE functions: no USB, no hidapi, no I/O. Everything here is derived from, and unit-tested against,
the packets in captures/ (tests/test_protocol.py rebuilds the captured packets byte-for-byte).

Wire format (all packets are exactly 64 bytes; hidapi additionally needs a leading 0x00 report-ID byte,
which is the transport's job, never part of these packets):

    byte 0      0xAA
    byte 1      command
    bytes 2-3   buffer offset (u16 little-endian)      \\ only for chunked commands
    bytes 4-5   payload length (u16 little-endian)     /  (all zero for control commands)
    bytes 6-7   0x00 0x00 in requests (device sets byte 7 = 0x55 in replies)
    bytes 8-63  payload, zero padded
"""
from __future__ import annotations

import struct

PACKET_LEN = 64
HEADER_LEN = 8
MAX_CHUNK = PACKET_LEN - HEADER_LEN          # 56
RGB_LEN = 384                                # 128 RGB triplets
SETTINGS_LEN = 64                            # block read by AA 14 / written by AA 15
MAGIC = 0xAA
ACK = 0x55                                   # byte 7 of replies to every command used here (validated on all captures)

CMD_BEGIN, CMD_END = 0x10, 0x11              # header-only; bracket every command group in the captures
CMD_READ_SETTINGS, CMD_WRITE_SETTINGS = 0x14, 0x15
CMD_READ_RGB, CMD_WRITE_RGB = 0x22, 0x23

CONTROL_CMDS = frozenset({CMD_BEGIN, CMD_END})
READ_CMDS = frozenset({CMD_READ_SETTINGS, CMD_READ_RGB})
WRITE_CMDS = frozenset({CMD_WRITE_SETTINGS, CMD_WRITE_RGB})

# Commands the prototype may ever emit. AA 15 is excluded unless explicitly enabled.
ALLOWED_DEFAULT = frozenset({CMD_BEGIN, CMD_END, CMD_READ_SETTINGS, CMD_READ_RGB, CMD_WRITE_RGB})
ALLOWED_WITH_COMMIT = ALLOWED_DEFAULT | {CMD_WRITE_SETTINGS}


class ProtocolError(ValueError):
    """A packet or buffer failed validation. Nothing must be sent."""


def split_layout(total: int) -> list[tuple[int, int]]:
    return [(o, min(MAX_CHUNK, total - o)) for o in range(0, total, MAX_CHUNK)]


RGB_LAYOUT = split_layout(RGB_LEN)                  # [(0,56) ... (336,48)]  7 chunks
SETTINGS_LAYOUT = split_layout(SETTINGS_LEN)        # [(0,56), (56,8)]
COMMIT_LAYOUT = [(0, 56), (56, 8), (0, 56)]         # observed AA 15 chunk order
LAYOUT = {CMD_READ_RGB: RGB_LAYOUT, CMD_WRITE_RGB: RGB_LAYOUT,
          CMD_READ_SETTINGS: SETTINGS_LAYOUT, CMD_WRITE_SETTINGS: SETTINGS_LAYOUT}


# ------------------------------------------------------------------ construction
def control_packet(cmd: int) -> bytes:
    if cmd not in CONTROL_CMDS:
        raise ProtocolError(f"AA {cmd:02X} is not a control command")
    return bytes([MAGIC, cmd]) + bytes(PACKET_LEN - 2)


def chunk_packet(cmd: int, offset: int, data: bytes) -> bytes:
    if cmd not in READ_CMDS | WRITE_CMDS:
        raise ProtocolError(f"AA {cmd:02X} is not a chunked command")
    if not 0 < len(data) <= MAX_CHUNK:
        raise ProtocolError(f"chunk length {len(data)} outside 1..{MAX_CHUNK}")
    pkt = bytes([MAGIC, cmd]) + struct.pack("<HH", offset, len(data)) + b"\x00\x00" + bytes(data)
    return pkt.ljust(PACKET_LEN, b"\x00")


def read_packets(cmd: int) -> list[bytes]:
    """Read requests: same header scheme, all-zero payload (as captured)."""
    if cmd not in READ_CMDS:
        raise ProtocolError(f"AA {cmd:02X} is not a read command")
    return [chunk_packet(cmd, o, bytes(n)) for o, n in LAYOUT[cmd]]


def write_rgb_packets(buf: bytes) -> list[bytes]:
    if len(buf) != RGB_LEN:
        raise ProtocolError(f"RGB buffer must be {RGB_LEN} bytes, got {len(buf)}")
    return [chunk_packet(CMD_WRITE_RGB, o, buf[o:o + n]) for o, n in RGB_LAYOUT]


def settings_commit_packets(blob: bytes) -> list[bytes]:
    """AA 15 exactly as HUB sent it: block with byte 1 set 0->1, tail chunk, then the block with byte 1 restored."""
    if len(blob) != SETTINGS_LEN:
        raise ProtocolError(f"settings block must be {SETTINGS_LEN} bytes, got {len(blob)}")
    if blob[1] != 0:
        raise ProtocolError(f"settings block byte 1 is 0x{blob[1]:02X}, expected 0x00 (state differs from the captured one)")
    flagged = bytes(blob[:1]) + b"\x01" + bytes(blob[2:])
    return [chunk_packet(CMD_WRITE_SETTINGS, 0, flagged[0:56]),
            chunk_packet(CMD_WRITE_SETTINGS, 56, blob[56:64]),
            chunk_packet(CMD_WRITE_SETTINGS, 0, blob[0:56])]


# ------------------------------------------------------------------ validation
def validate_packet(pkt: bytes, allowed: frozenset[int] = ALLOWED_DEFAULT) -> int:
    """Validate one outgoing packet; returns its command byte or raises ProtocolError."""
    if not isinstance(pkt, (bytes, bytearray)):
        raise ProtocolError("packet must be bytes")
    if len(pkt) != PACKET_LEN:
        raise ProtocolError(f"packet length {len(pkt)} != {PACKET_LEN} (the report-ID byte must NOT be included)")
    if pkt[0] != MAGIC:
        raise ProtocolError(f"byte 0 is 0x{pkt[0]:02X}, expected 0xAA")
    cmd = pkt[1]
    if cmd not in allowed:
        raise ProtocolError(f"command AA {cmd:02X} is not on the allow-list {sorted(hex(c) for c in allowed)}")
    if cmd in CONTROL_CMDS:
        if any(pkt[2:]):
            raise ProtocolError(f"AA {cmd:02X}: bytes 2-63 must all be zero")
        return cmd
    off, ln = struct.unpack_from("<HH", pkt, 2)
    if (off, ln) not in LAYOUT[cmd] and not (cmd == CMD_WRITE_SETTINGS and (off, ln) in COMMIT_LAYOUT):
        raise ProtocolError(f"AA {cmd:02X}: (offset {off}, length {ln}) is not a known chunk of that command")
    if pkt[6:8] != b"\x00\x00":
        raise ProtocolError("header bytes 6-7 must be 00 00 in a request")
    if any(pkt[HEADER_LEN + ln:]):
        raise ProtocolError("non-zero bytes after the declared payload length")
    if cmd in READ_CMDS and any(pkt[HEADER_LEN:]):
        raise ProtocolError(f"AA {cmd:02X} is a read: payload must be all zero")
    return cmd


# A "step" is one of the command groups observed verbatim in the URX HUB capture.
STEP_SHAPES = {
    "read_state": [(CMD_BEGIN, 1), (CMD_READ_SETTINGS, 2), (CMD_READ_RGB, 7), (CMD_END, 1)],
    "write_rgb": [(CMD_BEGIN, 1), (CMD_READ_SETTINGS, 2), (CMD_WRITE_RGB, 7), (CMD_END, 1)],
    "commit": [(CMD_BEGIN, 1), (CMD_WRITE_SETTINGS, 3), (CMD_END, 1)],
}


def validate_step(kind: str, packets: list[bytes], allowed: frozenset[int] = ALLOWED_DEFAULT) -> None:
    """Every packet valid, and the group has exactly the shape/order of the captured group of that kind."""
    if kind not in STEP_SHAPES:
        raise ProtocolError(f"unknown step kind {kind!r}")
    cmds = [validate_packet(p, allowed) for p in packets]
    want = [c for c, n in STEP_SHAPES[kind] for _ in range(n)]
    if cmds != want:
        raise ProtocolError(f"step {kind}: command sequence {[hex(c) for c in cmds]} != expected {[hex(c) for c in want]}")
    pos = 0
    for c, n in STEP_SHAPES[kind]:
        group = packets[pos:pos + n]
        pos += n
        if c in CONTROL_CMDS:
            continue
        layout = COMMIT_LAYOUT if c == CMD_WRITE_SETTINGS else LAYOUT[c]
        got = [struct.unpack_from("<HH", p, 2) for p in group]
        if got != layout:
            raise ProtocolError(f"step {kind}: AA {c:02X} chunk order {got} != {layout}")


def rgb_payload(packets: list[bytes]) -> bytes:
    """Reassemble the 384-byte buffer carried by a list of AA 22/AA 23 packets (requests or replies)."""
    buf = bytearray(RGB_LEN)
    covered = bytearray(RGB_LEN)
    for p in packets:
        off, ln = struct.unpack_from("<HH", p, 2)
        if (off, ln) not in RGB_LAYOUT:
            raise ProtocolError(f"not an RGB chunk: ({off},{ln})")
        buf[off:off + ln] = p[HEADER_LEN:HEADER_LEN + ln]
        covered[off:off + ln] = b"\x01" * ln
    if not all(covered):
        raise ProtocolError("RGB chunks do not cover the whole buffer")
    return bytes(buf)


def settings_payload(packets: list[bytes]) -> bytes:
    """Reassemble the 64-byte settings block from AA 14 replies."""
    buf = bytearray(SETTINGS_LEN)
    for p in packets:
        off, ln = struct.unpack_from("<HH", p, 2)
        if (off, ln) not in SETTINGS_LAYOUT:
            raise ProtocolError(f"not a settings chunk: ({off},{ln})")
        buf[off:off + ln] = p[HEADER_LEN:HEADER_LEN + ln]
    return bytes(buf)


def validate_response(req: bytes, resp: bytes) -> None:
    """A reply must repeat bytes 0-6 of its request and carry ACK (0x55) in byte 7.

    Control replies must have an empty payload; write replies must echo the payload.
    (Rule holds for all 735 request/reply pairs of the commands used here in the captures.)
    """
    cmd = req[1]
    if len(resp) != PACKET_LEN:
        raise ProtocolError(f"reply length {len(resp)} != {PACKET_LEN}")
    if resp[:7] != req[:7]:
        raise ProtocolError(f"reply header {resp[:8].hex(' ')} does not match request {req[:8].hex(' ')}")
    if resp[7] != ACK:
        raise ProtocolError(f"reply byte 7 is 0x{resp[7]:02X}, expected 0x55")
    if cmd in CONTROL_CMDS and any(resp[HEADER_LEN:]):
        raise ProtocolError("control reply has unexpected payload")
    if cmd in WRITE_CMDS and resp[HEADER_LEN:] != req[HEADER_LEN:]:
        raise ProtocolError("write reply does not echo the payload")
