"""Guarded transport for the verified RGB interface (MI_01) ONLY.

NOT USED IN THE DRY-RUN STAGE: nothing in the dry-run, controller tests or CLI imports `hid` or opens a device.
`hid` is imported lazily inside `Mi01Transport.open()`, which exists only so the live path can be wired up after
the user explicitly approves the first physical write.

Safety properties enforced here (each is unit-tested with a fake hid module):
  * the device is selected by VID 36B0 / PID 3021 / interface_number 1 / usage page 0xFF60 / usage 0x61, and the
    selection is refused unless EXACTLY ONE collection matches; any MI_02 / Col05 path is refused outright
  * every outgoing packet is re-validated (allow-list, structure) immediately before hid.write
  * packet-count cap per session; strictly one request -> one reply (lock-step), no loops, no retries
  * a timeout, a short write, a wrong-length or invalid reply raises immediately; the caller must stop
  * no feature reports, no other report IDs, no firmware commands
"""
from __future__ import annotations

import time

from .protocol import (ALLOWED_DEFAULT, PACKET_LEN, MAGIC, ProtocolError, validate_packet, validate_response)

VID, PID = 0x36B0, 0x3021
RGB_INTERFACE, RGB_USAGE_PAGE, RGB_USAGE = 1, 0xFF60, 0x0061
REPLY_TIMEOUT_MS = 1000       # captured replies take 1-4 ms (max 3.66 ms over 735 pairs): ~270x margin
# cython-hidapi 0.15.0 (installed) maps read(n, timeout_ms<=0) to hid_read(), which in blocking mode waits FOREVER inside a
# nogil C call (Ctrl+C is not delivered). Only timeout_ms > 0 is bounded, so every read here uses a positive timeout.
DRAIN_POLL_MS = 10            # per-poll wait of the stale-input check (positive on purpose)
DRAIN_MAX_REPORTS = 16        # more pending reports than this = something else is talking to the keyboard
DRAIN_DEADLINE_S = 0.5        # hard wall-clock limit of the whole stale-input check
MAX_PACKETS_PER_SESSION = 40  # read(11) + write(11) + commit(5) + verify(11) = 38


class TransportError(RuntimeError):
    """Timeout / short write / malformed or unexpected reply. The session must stop.

    H4.2a: every failure kind has its own subclass so callers never parse message text. The base class and every message are unchanged
    (existing `except TransportError` / `match=` code keeps working). This module stays stdlib-only: translation to the hardware layer's
    exception types happens in `src.hardware_real`, never here.

    Where the device stands after each kind (classification itself is the adapter's job):
      * nothing was sent: TransportOpenError (+subclasses), TransportSessionError, PacketCapExhausted, StaleInputError, DrainFailed
      * a packet may have reached the device, outcome UNKNOWN: ReplyTimeout, TransportWriteError, TransportIOError, ReplyError
    EVERY OSError is reported as TransportIOError / OpenIOError: no attempt is made to tell a disconnect from another I/O failure (no extra
    enumeration, no probing); confirmed-disconnect classification waits for separately approved hardware experiments."""


class TransportOpenError(TransportError):
    """The single MI_01 collection could not be selected or opened. No packet was sent."""


class DeviceNotPresentError(TransportOpenError):
    """Zero or more than one MI_01 collection matched the selection."""


class OpenIOError(TransportOpenError, OSError):
    """hid enumerate/open_path/set_nonblocking raised an OSError (also an OSError, so earlier `except OSError` code still matches)."""


class TransportSessionError(TransportError):
    """Misuse or reuse of a session: not open, already open, or the session already failed and must not carry another packet."""


class PacketCapExhausted(TransportError):
    """The per-session packet cap was reached. The packet was NOT written."""


class ReplyTimeout(TransportError):
    """The write was accepted but no reply arrived in time. Whether the device acted on it is UNKNOWN."""


class TransportWriteError(TransportError):
    """hid.write returned a length other than the full report (or failed). The packet may or may not have reached the device."""


class TransportIOError(TransportError, OSError):
    """hid read/write raised an OSError. Link status UNCERTAIN (never assumed to be a disconnect). The original error is __cause__."""


class ReplyError(TransportError):
    """A reply arrived but is not acceptable."""


class MalformedReply(ReplyError):
    """Wrong length or first byte."""


class UnexpectedReply(ReplyError):
    """Well-formed, but not the valid reply to the packet that was sent (chained from the ProtocolError)."""


class StaleInputError(TransportError):
    """`require_clean()` found input reports already pending. The check consumed them, so this is evidence that something else was
    talking to the keyboard, not a persistent condition."""

    def __init__(self, message: str, pending: int):
        super().__init__(message)
        self.pending = pending


class DrainFailed(TransportError):
    """The bounded stale-input check could not finish (deadline exceeded, or the device keeps sending reports)."""


def _path_str(d: dict) -> str:
    p = d["path"]
    return p.decode(errors="replace") if isinstance(p, bytes) else p


def select_device(devices: list[dict]) -> dict:
    """Pick the single MI_01 vendor collection from hid.enumerate() output, or raise."""
    cands = [d for d in devices
             if d.get("vendor_id") == VID and d.get("product_id") == PID
             and d.get("interface_number") == RGB_INTERFACE
             and d.get("usage_page") == RGB_USAGE_PAGE and d.get("usage") == RGB_USAGE]
    for d in cands:
        low = _path_str(d).lower()
        if "col05" in low or "mi_02" in low or "mi_01" not in low:
            raise TransportOpenError(f"refusing path that is not MI_01: {_path_str(d)}")
    if len(cands) != 1:
        raise DeviceNotPresentError(f"expected exactly 1 MI_01 (0xFF60/0x61) collection, found {len(cands)}")
    return cands[0]


class Mi01Transport:
    def __init__(self, hid_module=None, max_packets: int = MAX_PACKETS_PER_SESSION,
                 allowed: frozenset[int] = ALLOWED_DEFAULT, timeout_ms: int = REPLY_TIMEOUT_MS):
        if not isinstance(timeout_ms, int) or timeout_ms <= 0:
            raise ValueError("timeout_ms must be a positive int (0 would block forever in cython-hidapi)")
        self._hid = hid_module
        self._dev = None
        self.max_packets = max_packets
        self.allowed = allowed
        self.timeout_ms = timeout_ms
        self.sent = 0
        self.log: list[tuple[str, bytes]] = []     # ("OUT"/"IN", 64 bytes) for audit
        self.drain_info: dict | None = None        # result of the last stale-input check (for diagnostics)
        self.diag: list[dict] = []                 # one entry per exchange: cmd, write_ret, reply_len, elapsed_ms, outcome
        self.failure: str | None = None            # H4.2a failure latch: set by the first communication failure, never cleared

    @property
    def packets_remaining(self) -> int:
        """Packets this session may still send before the cap (read-only; `sent` counts every packet whose write was attempted)."""
        return max(0, self.max_packets - self.sent)

    def _latch(self, e: BaseException) -> None:
        """Remember the first failure. From then on the session refuses every exchange: a fresh operation needs a fresh session, so a late
        reply to the failed exchange can never be read as the answer to a later one. (Pre-send refusals - cap, not open, packet
        validation - send nothing and do not latch.)"""
        if self.failure is None:
            self.failure = f"{type(e).__name__}: {e}"

    # -- lifecycle (live path only) ------------------------------------------------
    def open(self) -> dict:
        """Open the single MI_01 collection. The handle is retained the moment open_path succeeds, so that any later
        failure (e.g. set_nonblocking) can be cleaned up here and `close()` always has something to close."""
        if self._dev is not None:
            raise TransportSessionError("transport is already open: refusing to open a second device")
        if self.failure is not None:
            raise TransportSessionError(f"this session already failed ({self.failure}): create a new one")
        if self._hid is None:
            import hid  # lazy: never imported in dry-run
            self._hid = hid
        try:
            devices = list(self._hid.enumerate(VID, PID))
        except OSError as e:
            raise OpenIOError(f"hid.enumerate failed: {e}") from e
        info = select_device(devices)                                 # exact MI_01 selection, unchanged
        dev = self._hid.device()
        try:
            dev.open_path(info["path"])
        except OSError as e:
            raise OpenIOError(f"open_path failed: {e}") from e
        self._dev = dev                                               # retain immediately after a successful open
        try:
            dev.set_nonblocking(0)
        except OSError as e:
            self.close()                                              # configuration failed: do not leak the handle
            raise OpenIOError(f"set_nonblocking failed: {e}") from e
        except BaseException:
            self.close()
            raise
        return info

    def close(self) -> None:
        """Idempotent. The handle is forgotten first, so a failing close() can never leave a stale 'open' transport."""
        dev, self._dev = self._dev, None
        if dev is not None:
            dev.close()

    def drain_stale(self, poll_ms: int = DRAIN_POLL_MS, max_reports: int = DRAIN_MAX_REPORTS,
                    deadline_s: float = DRAIN_DEADLINE_S) -> int:
        """Discard unread input reports and return how many were pending (the caller treats >0 as unexpected).

        Guaranteed to terminate: every read has a POSITIVE timeout (poll_ms), at most max_reports+1 reads are made, and
        the whole check has a wall-clock deadline. Exceeding either limit raises TransportError. It never calls
        read() with a zero/negative timeout (that would block forever, see the constants above)."""
        if self._dev is None:
            raise TransportSessionError("transport not open")
        if self.failure is not None:
            raise TransportSessionError(f"session already failed ({self.failure}): create a new one")
        start = time.monotonic()
        n = 0
        reads = 0
        info = {"poll_ms": poll_ms, "max_reports": max_reports, "deadline_s": deadline_s, "reads": 0, "pending": 0,
                "elapsed_ms": None, "outcome": "running"}
        self.drain_info = info
        try:
            while True:
                if time.monotonic() - start > deadline_s:
                    raise DrainFailed(f"stale-input check exceeded its {deadline_s} s deadline")
                reads += 1
                info["reads"] = reads
                got = self._read(poll_ms)
                if not got:
                    info["outcome"] = "ok"
                    return n
                n += 1
                info["pending"] = n
                if n > max_reports:
                    raise DrainFailed("device keeps sending unsolicited reports")
        except BaseException as e:
            if info["outcome"] == "running":
                orig = e.__cause__ if isinstance(e, TransportIOError) and e.__cause__ is not None else e   # diagnostics name the OS error
                info["outcome"] = f"FAILED: {type(orig).__name__}: {orig}"
            self._latch(e)                                # a failed check ends the session (a pending report is not consumed twice)
            raise
        finally:
            info["elapsed_ms"] = round((time.monotonic() - start) * 1000, 2)

    def require_clean(self, poll_ms: int = DRAIN_POLL_MS, max_reports: int = DRAIN_MAX_REPORTS,
                      deadline_s: float = DRAIN_DEADLINE_S) -> None:
        """`drain_stale()` that FAILS CLOSED: raises StaleInputError (and latches the session) if any input report was pending.

        What this guarantees, and what it does not:
          * it looks for pending input within the existing bounded drain (<= max_reports+1 reads, each `poll_ms`, hard deadline) and
            refuses the session if any is found;
          * it does NOT prove that no late reply can ever arrive: a report that arrives after the check (or after the 10 ms poll window)
            is invisible to it. That residual uncertainty is covered only by response validation (header echo / payload echo) and by the
            failure latch, never by this method;
          * it sends nothing, retries nothing and does not discard-and-continue."""
        n = self.drain_stale(poll_ms, max_reports, deadline_s)
        if n:
            e = StaleInputError(f"{n} input report(s) were already pending: another program may be using the keyboard", n)
            self._latch(e)
            raise e

    # -- one lock-step exchange ------------------------------------------------------
    def exchange(self, packet: bytes) -> bytes:
        if self._dev is None:
            raise TransportSessionError("transport not open")
        if self.failure is not None:                           # H4.2a latch: a failed session never carries another packet
            raise TransportSessionError(f"session already failed ({self.failure}): create a new one")
        if self.sent >= self.max_packets:
            raise PacketCapExhausted("per-session packet cap reached")
        validate_packet(packet, self.allowed)                 # defence in depth: re-validate right before the write
        try:
            return self._exchange_checked(packet)
        except BaseException as e:                            # any failure after validation (incl. Ctrl+C) latches; re-raised unchanged
            self._latch(e)
            raise

    def _exchange_checked(self, packet: bytes) -> bytes:
        # hidapi report-ID rule: first byte of the buffer is the report ID. This interface has no report IDs,
        # so ID = 0x00 and Windows strips it: the wire carries exactly our 64 bytes (matches the captures).
        buf = b"\x00" + bytes(packet)
        d = {"n": self.sent + 1, "cmd": f"AA {packet[1]:02X}", "buf_len": len(buf), "write_ret": None,
             "reply_len": None, "elapsed_ms": None, "timeout_ms": self.timeout_ms, "outcome": "write not completed"}
        self.diag.append(d)
        t0 = time.perf_counter()
        try:
            n = self._dev.write(buf)
        except OSError as e:
            d["outcome"] = f"WRITE FAILED: {type(e).__name__}: {e}"
            raise TransportIOError(f"I/O error during hid.write of AA {packet[1]:02X}: {e}") from e
        d["write_ret"] = n
        self.sent += 1
        self.log.append(("OUT", bytes(packet)))
        if n != len(buf):
            d["outcome"] = f"SHORT/FAILED WRITE (returned {n}, expected {len(buf)})"
            raise TransportWriteError(f"short/failed write: hid.write returned {n}, expected {len(buf)}")
        try:
            resp = self._read(self.timeout_ms)
        except BaseException as e:
            d["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
            d["outcome"] = f"READ FAILED: {type(e).__name__}: {e}"
            raise
        d["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        if not resp:
            d["outcome"] = f"TIMEOUT after {self.timeout_ms} ms"
            raise ReplyTimeout(f"timeout ({self.timeout_ms} ms) waiting for reply to AA {packet[1]:02X}")
        resp = bytes(resp)
        d["reply_len"] = len(resp)
        if len(resp) == PACKET_LEN + 1 and resp[0] == 0:       # tolerate an un-stripped report ID byte
            resp = resp[1:]
        self.log.append(("IN", resp))
        if len(resp) != PACKET_LEN or resp[0] != MAGIC:
            d["outcome"] = f"MALFORMED REPLY ({len(resp)} bytes, first byte 0x{resp[0]:02X})"
            raise MalformedReply(f"malformed reply ({len(resp)} bytes, first byte 0x{resp[0]:02X})")
        try:
            validate_response(packet, resp)
        except ProtocolError as e:
            d["outcome"] = f"UNEXPECTED REPLY: {e}"
            raise UnexpectedReply(f"unexpected reply: {e}") from e
        d["outcome"] = "ok"
        return resp

    def _read(self, timeout_ms: int):
        if not isinstance(timeout_ms, int) or timeout_ms <= 0:
            raise TransportError(f"refusing read with timeout {timeout_ms!r}: only positive timeouts are bounded "
                                 "(cython-hidapi maps 0 to a blocking hid_read)")
        try:
            return self._dev.read(PACKET_LEN + 1, timeout_ms)
        except OSError as e:
            raise TransportIOError(f"I/O error during hid.read: {e}") from e
