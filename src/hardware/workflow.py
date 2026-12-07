"""H3: DeviceWorkflow, the Qt-free, SIMULATION-ONLY device workflow behind the GUI's device panel.

It owns the whole simulated device lifecycle (simulated keyboard, `SimTransport`, `Urx75Device`, `DeviceManager`, `Authorizer`, an
in-memory backup sink) and hands the GUI plain view-model data. The GUI keeps NO device state of its own: status, plans and results all
originate here and in the manager.

Hard rules (each has a test):
  * simulation only: the finder can open nothing but an `Urx75Device` on a `SimTransport` over a `FakeKeyboard` (the adapter's own
    whitelist refuses everything else). Nothing here imports `hid`, enumerates devices or touches `Mi01Transport`;
  * every action goes through `DeviceManager`; grants are issued by the `Authorizer` ONLY from the exact typed phrase, and only after the
    caller passes it (the GUI passes it after the user confirmed). A wrong or missing phrase issues no grant and sends no packet;
  * the proposed frame is captured once, at Review time, together with an opaque scene/mode token. Anything that changes the token (a scene
    edit, a preview-mode change) invalidates the plan; applying an invalidated plan is impossible;
  * after ANY apply attempt the workflow drops its plan: another apply needs a new Review, which is a fresh authorized read;
  * nothing happens by itself: no timers, threads, startup reads, retries or recovery.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from ..devices import DeviceProfile, URX_CORE75_SE_ID, get_profile
from ..engine import Frame
from .auth import Authorizer, read_digest
from .eligibility import FIRST_APPLY_POLICY, MappingStatus, mapping_status
from .fake import FakeKeyboard, FaultKind, FaultPlan, SimTransport, default_rgb
from .interfaces import (DeviceFinder, DeviceInfo, DeviceSnapshot, HardwareError, KeyboardDevice, PartialWriteError, WriteOutcome, WriteReceipt)
from .manager import ApplyPlan, ConnectionState, DeviceManager
from .urx75 import URX75_INFO, Urx75Device

DEVICE_NAME = "URX Core75 SE (Simulated)"
CAP_CHOICES = (40, 44, 100)
DEFAULT_CAP = 100                     # ideal simulated session; the REAL transport allows 40 (unresolved, see HANDOFF)
APPLY_PACKETS = 33                    # freshness read 11 + write 11 + verifying read 11
S = ConnectionState


class SimFault(Enum):
    """Scripted, one-shot simulation faults. They only drive the existing `FaultPlan`; no protocol or packet is changed."""
    READ_TIMEOUT = "Next read: timeout"
    WRITE_TIMEOUT = "Apply: timeout during the write (chunk applied, never acknowledged)"
    WRITE_BAD_ACK = "Apply: invalid acknowledgement during the write"
    WRITE_DISCONNECT = "Apply: device disconnects during the write"
    ACK_WITHOUT_APPLY = "Apply: acknowledged but NOT applied"
    READBACK_MISMATCH = "Apply: verifying read-back returns wrong data"


class RowKind(Enum):
    WILL_CHANGE = "will change"
    UNCHANGED = "unchanged"
    NOT_WRITABLE = "not written (policy)"


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    message: str


@dataclass(frozen=True)
class DiffRow:
    key_id: str
    led: int
    offset: int
    mapping: MappingStatus
    writable: bool
    kind: RowKind
    current: tuple          # what the keyboard holds (from the fresh read)
    proposed: tuple         # what the scene asks for
    target: tuple           # what would be sent (== proposed if writable, else == current: preserved)


@dataclass(frozen=True)
class ReviewView:
    digest: str
    rows: tuple
    will_change: int
    unchanged: int
    not_writable: int
    unmapped_preserved: int
    unmapped_total: int
    changed_keys: tuple
    source: str             # "Composite" / "Base"
    captured_at: float
    frame_sha256: str
    packets_needed: int
    cap: int
    packets_used: int

    @property
    def would_exceed_cap(self) -> bool:
        return self.packets_used + self.packets_needed > self.cap

    @property
    def changes_anything(self) -> bool:
        return self.will_change > 0


@dataclass(frozen=True)
class ApplyView:
    kind: str               # verified | unverified | verification_failed | unknown | disconnected | not_sent | stale | refused
    headline: str
    detail: str
    severity: str           # ok | warn | bad | info
    outcome: WriteOutcome | None
    state: ConnectionState
    acknowledged: bool
    verified: bool
    partial_possible: bool
    at: float
    chunks_acknowledged: int | None = None   # AA 23 chunks acknowledged before a partial write (a lower bound on what was applied)


@dataclass(frozen=True)
class DeviceStatus:
    device_name: str
    simulated: bool
    state: ConnectionState
    connection: str
    connection_level: str
    sync: str
    sync_level: str
    last_read: str
    verification: str
    verification_level: str
    cap: int
    cap_pending: int | None
    packets_used: int
    session_open: bool
    detail: str
    armed_fault: SimFault | None
    has_plan: bool
    plan_note: str


class CountingAuthorizer(Authorizer):
    """Authorizer that counts the grants it issues (tests prove nothing is issued before a confirmation)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.issued = 0

    def grant_read(self, typed):
        g = super().grant_read(typed)
        self.issued += 1
        return g

    def grant_write(self, typed, target_rgb):
        g = super().grant_write(typed, target_rgb)
        self.issued += 1
        return g


class _RecordingDevice(KeyboardDevice):
    """Delegates everything to the adapter and records the `PartialWriteError` it raises. That exception is the adapter's STRUCTURED
    statement 'an AA 23 was sent and the write then failed', so the workflow never has to parse a user-facing message. It changes no
    behaviour: reads, writes, errors and close pass straight through (the exception is re-raised unchanged)."""

    def __init__(self, inner: KeyboardDevice, log: list):
        self._inner, self._log = inner, log

    @property
    def info(self) -> DeviceInfo:
        return self._inner.info

    def read_state(self) -> DeviceSnapshot:
        return self._inner.read_state()

    def write_rgb(self, rgb: bytes) -> WriteReceipt:
        try:
            return self._inner.write_rgb(rgb)
        except PartialWriteError as e:
            self._log.append(e)
            raise

    def close(self) -> None:
        self._inner.close()


class SimUrx75Finder(DeviceFinder):
    """Opens an `Urx75Device` over a NEW `SimTransport` (cap read at open time) on the shared simulated keyboard. Simulation only."""

    def __init__(self, keyboard: FakeKeyboard, plan: FaultPlan, cap: int):
        self.keyboard, self.plan, self.cap = keyboard, plan, cap
        self.transports: list = []
        self.partial_writes: list = []          # every PartialWriteError the adapter raised (structured evidence of a possible partial state)
        self.find_calls = self.open_calls = 0

    def find(self) -> list:
        self.find_calls += 1
        return [URX75_INFO] if self.keyboard.connected else []

    def open(self, info: DeviceInfo) -> KeyboardDevice:
        self.open_calls += 1
        tp = SimTransport(self.keyboard, self.plan, self.cap)
        self.transports.append(tp)
        return _RecordingDevice(Urx75Device(tp), self.partial_writes)


def _fmt(rgb) -> str:
    return "#%02X%02X%02X" % tuple(rgb)


class DeviceWorkflow:
    def __init__(self, profile: DeviceProfile | None = None, *, cap: int = DEFAULT_CAP, wall_clock: Callable[[], float] = time.time,
                 clock: Callable[[], float] = time.monotonic):
        self.profile = profile or get_profile(URX_CORE75_SE_ID)
        self._wall = wall_clock
        self._cap = self._check_cap(cap)
        self._cap_pending: int | None = None
        self._fresh_keyboard()
        self.auth = CountingAuthorizer(clock)
        self._backups: list = []
        self.manager = DeviceManager(self.finder, self.auth, backup_sink=self._backup_sink)   # nothing is detected, read or written here
        self._plan: ApplyPlan | None = None
        self._review: ReviewView | None = None
        self._token = None
        self._plan_note = ""
        self._armed: SimFault | None = None
        self._last_read: str = "not read yet"
        self._device_colors: dict | None = None
        self._last_apply: ApplyView | None = None
        self._last_session_packets = 0

    # --- simulation internals ---------------------------------------------------------------------------------------------
    def _fresh_keyboard(self) -> None:
        self.keyboard = FakeKeyboard(default_rgb())
        self.faults = FaultPlan()
        self.finder = SimUrx75Finder(self.keyboard, self.faults, self._cap)

    @staticmethod
    def _check_cap(cap: int) -> int:
        if type(cap) is not int or cap not in CAP_CHOICES:
            raise ValueError(f"simulated packet cap must be one of {CAP_CHOICES}")
        return cap

    def _backup_sink(self, snap):
        self._backups.append(snap)                           # in memory only: this simulation never writes a backup file
        return f"in-memory backup #{len(self._backups)}"

    # --- phrases the user must confirm (shown by the GUI; the GUI passes them back after confirmation) ----------------------
    @property
    def read_phrase(self) -> str:
        return f"READ {read_digest()}"

    def apply_phrase(self) -> str | None:
        return None if self._plan is None else f"SEND {self._plan.digest}"

    # --- simulation controls ----------------------------------------------------------------------------------------------
    @property
    def cap(self) -> int:
        return self._cap

    def set_cap(self, cap: int) -> None:
        """Simulation-only. Takes effect when the NEXT simulated session is opened (an open session keeps its own cap)."""
        cap = self._check_cap(cap)
        if cap == self._cap:
            self._cap_pending = None
            return
        if self._session_transport() is None:
            self._cap = self.finder.cap = cap
            self._cap_pending = None
        else:
            self._cap_pending = cap

    def arm_fault(self, fault: SimFault | None) -> None:
        if fault is not None and not isinstance(fault, SimFault):
            raise ValueError("unknown simulation fault")
        self._armed = fault                                  # nothing is installed until the operation it targets starts

    def _install_read_fault(self) -> None:
        if self._armed is SimFault.READ_TIMEOUT:
            self.faults.add(FaultKind.TIMEOUT, "AA22", nth=self.faults.count("AA22") + 3)      # the 3rd AA 22 of THIS read
            self._armed = None

    def unplug(self) -> None:
        """Simulation-only: the simulated keyboard disappears. The next operation then sees a CONFIRMED disconnect."""
        self.keyboard.unplug()

    def replug(self) -> None:
        self.keyboard.plug()

    def reset_simulation(self) -> None:
        """Simulation-only: a brand-new simulated keyboard (synthetic contents), manager and grants. Not a hardware restore."""
        self.manager.disconnect()
        self._fresh_keyboard()
        self.finder.cap = self._cap_pending or self._cap
        self._cap, self._cap_pending = self.finder.cap, None
        self.manager = DeviceManager(self.finder, self.auth, backup_sink=self._backup_sink)
        self.auth.revoke_all()
        self._drop_plan("")
        self._armed = None
        self._last_read, self._device_colors, self._last_apply, self._last_session_packets = "not read yet", None, None, 0

    def _session_transport(self):
        tp = self.finder.transports[-1] if self.finder.transports else None
        return tp if tp is not None and not tp.closed else None

    # --- lifecycle --------------------------------------------------------------------------------------------------------
    def connect(self) -> ActionResult:
        """Passive detection of the simulated keyboard (`DeviceManager.detect`). Opens nothing, sends nothing, reads nothing."""
        self._drop_plan("")
        self._device_colors = None
        state = self.manager.detect()
        if state is S.DETECTED:
            return ActionResult(True, "Simulated keyboard found. Nothing has been read yet.")
        return ActionResult(False, self.manager.last_error or "No simulated keyboard found (it is unplugged).")

    def disconnect(self) -> ActionResult:
        self._remember_session()
        self.manager.disconnect()
        self._drop_plan("")
        self._device_colors = None
        return ActionResult(True, "Disconnected by user. Nothing is known about the keyboard's state until a new read.")

    def _remember_session(self) -> None:
        tp = self.finder.transports[-1] if self.finder.transports else None
        if tp is not None:
            self._last_session_packets = len(tp.sent)

    # --- read -------------------------------------------------------------------------------------------------------------
    def read_device(self, phrase: str | None) -> ActionResult:
        if phrase != self.read_phrase:                      # no confirmation, no grant, no packet
            return ActionResult(False, "Read not confirmed: nothing was read.")
        if self.manager.state in (S.IDLE, S.ABSENT, S.DISCONNECTED):
            return ActionResult(False, "Connect first: there is no detected simulated keyboard.")
        self._drop_plan("A new read replaced the previous plan.")
        self._install_read_fault()
        try:
            snap = self.manager.read_state(self.auth.grant_read(phrase))
        except (HardwareError, ValueError) as e:
            self._device_colors = None
            self._last_read = f"FAILED at {self._clock_text()}: {e}"
            self._remember_session()
            return ActionResult(False, f"Read failed ({type(e).__name__}): {e}")
        self._device_colors = self._colors_of(snap.rgb)
        self._last_read = f"OK at {self._clock_text()} (buffer {snap.rgb_sha256[:8]})"
        return ActionResult(True, "Read complete: the simulated device colours are shown.")

    def _colors_of(self, rgb: bytes) -> dict:
        p = self.profile
        return {m.key_id: tuple(rgb[m.buffer_offset: m.buffer_offset + 3]) for m in p.mappings}

    def _clock_text(self) -> str:
        return time.strftime("%H:%M:%S", time.localtime(self._wall()))

    @property
    def device_colors(self) -> dict | None:
        """Key colours of the LAST successful read while that read is still current (None otherwise). Unmapped LEDs are not shown."""
        return self._device_colors if self.manager.snapshot is not None else None

    # --- review (a fresh authorized read + the plan) ------------------------------------------------------------------------
    def review(self, frame: Frame, phrase: str | None, *, source: str, token) -> ActionResult:
        if phrase != self.read_phrase:
            return ActionResult(False, "Review not confirmed: nothing was read and no plan was made.")
        if self.manager.state in (S.IDLE, S.ABSENT, S.DISCONNECTED):
            return ActionResult(False, "Connect first: there is no detected simulated keyboard.")
        self._drop_plan("")
        self._install_read_fault()
        try:
            plan = self.manager.prepare_apply(frame, self.auth.grant_read(phrase))
        except (HardwareError, ValueError) as e:
            self._device_colors = None
            self._last_read = f"FAILED at {self._clock_text()}: {e}"
            self._remember_session()
            return ActionResult(False, f"Review failed ({type(e).__name__}): {e}")
        self._device_colors = self._colors_of(plan.base.rgb)
        self._last_read = f"OK at {self._clock_text()} (buffer {plan.base.rgb_sha256[:8]})"
        self._plan, self._token = plan, token
        self._review = self._build_review(plan, frame, source)
        self._plan_note = ""
        if not self._review.changes_anything:
            return ActionResult(True, "Nothing to apply: the simulated keyboard already holds the writable colours of this scene.")
        return ActionResult(True, f"{self._review.will_change} key(s) would change. Digest {plan.digest}.")

    def _build_review(self, plan: ApplyPlan, frame: Frame, source: str) -> ReviewView:
        import hashlib
        p, base, target = self.profile, plan.base.rgb, plan.target_rgb
        rows = []
        for m in sorted(p.mappings, key=lambda m: m.led_index):
            o = m.buffer_offset
            cur, tgt, prop = tuple(base[o:o + 3]), tuple(target[o:o + 3]), tuple(frame.color(m.led_index))
            writable = FIRST_APPLY_POLICY.is_eligible(p, m.key_id)
            kind = (RowKind.WILL_CHANGE if cur != tgt else RowKind.UNCHANGED) if writable else RowKind.NOT_WRITABLE
            rows.append(DiffRow(m.key_id, m.led_index, o, mapping_status(p, m.key_id), writable, kind, cur, prop, tgt))
        unmapped = [i for i in range(p.led_count) if p.key_for_led(i) is None]
        off = p.translation.offset_for_led
        preserved = sum(1 for i in unmapped if target[off(i, p.led_count): off(i, p.led_count) + 3] == base[off(i, p.led_count): off(i, p.led_count) + 3])
        tp = self._session_transport()
        return ReviewView(plan.digest, tuple(rows), sum(r.kind is RowKind.WILL_CHANGE for r in rows), sum(r.kind is RowKind.UNCHANGED for r in rows),
                          sum(r.kind is RowKind.NOT_WRITABLE for r in rows), preserved, len(unmapped),
                          tuple(r.key_id for r in rows if r.kind is RowKind.WILL_CHANGE), source, self._wall(),
                          hashlib.sha256(frame.data).hexdigest(), APPLY_PACKETS, tp.max_packets if tp else self._cap,
                          len(tp.sent) if tp else 0)

    @property
    def review_view(self) -> ReviewView | None:
        return self._review if self._plan is not None else None

    @property
    def has_plan(self) -> bool:
        return self._plan is not None

    def plan_is_current(self, token) -> bool:
        return self._plan is not None and token == self._token

    def invalidate_if_changed(self, token) -> bool:
        """Called by the GUI whenever the scene or the preview mode may have changed. Drops the plan if the token differs."""
        if self._plan is not None and token != self._token:
            self._drop_plan("The scene or the preview mode changed after the review: the plan was discarded. Review again.")
            return True
        return False

    def _drop_plan(self, note: str) -> None:
        self._plan = self._review = self._token = None
        self._plan_note = note

    # --- apply ------------------------------------------------------------------------------------------------------------
    def apply(self, typed: str | None, token) -> ApplyView:
        """One simulated apply through `DeviceManager.execute_apply`. Needs the EXACT `SEND <digest>` of the current plan; grants are
        requested only after that check. Whatever happens, the plan is consumed: another apply needs a new Review."""
        plan = self._plan
        if plan is None:
            return self._refused("No plan: review the changes first.")
        if token != self._token:
            self._drop_plan("The scene or the preview mode changed after the review: the plan was discarded. Review again.")
            return self._refused("The plan is outdated (the scene or the preview mode changed). Review again.")
        if typed != f"SEND {plan.digest}":
            return self._refused(f"Not confirmed: type exactly 'SEND {plan.digest}'. Nothing was sent.")
        if not self._review.changes_anything:
            return self._refused("Nothing to apply.")
        self._install_write_fault(plan)
        self._plan, self._review, self._token = None, None, None          # consumed from here on, whatever happens
        mark = len(self.finder.partial_writes)
        self._plan_note = "The previous plan was used; review again before another apply."
        try:
            wg = self.auth.grant_write(typed, plan.target_rgb)
            res = self.manager.execute_apply(plan, wg, fresh_read_grant=self.auth.grant_read(self.read_phrase),
                                             verify_read_grant=self.auth.grant_read(self.read_phrase))
        except HardwareError as e:
            self._remember_session()
            return self._record(ApplyView("not_sent", "Nothing was sent", str(e), "warn", None, self.manager.state, False, False, False, self._wall()))
        self._armed = None
        self._remember_session()
        view = self._view_of(res, self.finder.partial_writes[mark:])
        if res.verified:
            self._device_colors = self._colors_of(self.manager.verified_rgb)
        else:
            self._device_colors = None
        return self._record(view)

    def _install_write_fault(self, plan: ApplyPlan) -> None:
        f = self._armed
        if f is None or f is SimFault.READ_TIMEOUT:
            return
        first = plan.changed_offsets[0]
        chunk = first // 56 + 1                              # the AA 23 chunk (1-based) that carries the first changed byte
        n23 = self.faults.count("AA23") + chunk
        if f is SimFault.WRITE_TIMEOUT:
            self.faults.add(FaultKind.TIMEOUT, "AA23", nth=n23, applied=True)
        elif f is SimFault.WRITE_BAD_ACK:
            self.faults.add(FaultKind.BAD_ACK, "AA23", nth=n23, applied=True)
        elif f is SimFault.WRITE_DISCONNECT:
            self.faults.add(FaultKind.DISCONNECT, "AA23", nth=n23)
        elif f is SimFault.ACK_WITHOUT_APPLY:
            self.faults.add(FaultKind.ACK_WITHOUT_APPLY, "AA23", nth=n23)
        elif f is SimFault.READBACK_MISMATCH:
            self.faults.add(FaultKind.READBACK_MISMATCH, "AA22", nth=self.faults.count("AA22") + 8, corrupt={0: plan.target_rgb[0] ^ 0xFF})

    def _refused(self, msg: str) -> ApplyView:
        return ApplyView("refused", "Not applied", msg, "info", None, self.manager.state, False, False, False, self._wall())

    def _record(self, v: ApplyView) -> ApplyView:
        self._last_apply = v
        return v

    def _view_of(self, res, partial_errors: list) -> ApplyView:
        """`partial_errors` = the PartialWriteErrors the adapter raised during THIS apply (structured: no message is parsed)."""
        o, st, now = res.outcome, res.state, self._wall()
        partial = bool(partial_errors) and o is WriteOutcome.ABORTED
        acked = partial_errors[-1].chunks_applied if partial else None
        common = dict(outcome=o, state=st, acknowledged=res.acknowledged, verified=res.verified, partial_possible=partial, at=now,
                      chunks_acknowledged=acked)
        if o is WriteOutcome.VERIFIED:
            return ApplyView("verified", "Verified (simulated)", "A fresh read-back equals the target byte for byte. This is a SIMULATED "
                             "keyboard: nothing was written to a real device.", "ok", **common)
        if o is WriteOutcome.ACKNOWLEDGED_UNVERIFIED:
            return ApplyView("unverified", "Acknowledged, but NOT verified", f"The write was acknowledged but the verifying read could not be "
                             f"completed: {res.message}", "warn", **common)
        if o is WriteOutcome.VERIFICATION_FAILED:
            return ApplyView("verification_failed", "Verification FAILED", f"{res.message}. The read-back does not equal the target "
                             "(acknowledged is not applied).", "bad", **common)
        if o is WriteOutcome.ABORTED:
            if st is S.DISCONNECTED:
                head = "Disconnected during the write"
                kind = "disconnected"
            else:
                head = "UNKNOWN: partial state possible" if partial else "Write failed: device state UNKNOWN"
                kind = "unknown"
            detail = res.message
            if partial:
                detail = (f"PARTIAL STATE POSSIBLE: the write failed after the first AA 23 was sent ({acked} of 7 chunks acknowledged); the "
                          f"keyboard may hold a mixture of old and new data. {res.message}")
            return ApplyView(kind, head, detail, "bad", **common)
        if res.stale:
            return ApplyView("stale", "Plan was stale: nothing written", res.message, "warn", **common)
        return ApplyView("not_sent", "Nothing was written", res.message, "warn", **common)

    @property
    def last_apply(self) -> ApplyView | None:
        return self._last_apply

    # --- status -----------------------------------------------------------------------------------------------------------
    def status(self) -> DeviceStatus:
        st = self.manager.state
        if st is S.IDLE:
            conn, cl, sync, sl = "Not connected", "idle", "Not read", "idle"
        elif st is S.ABSENT:
            conn, cl, sync, sl = "Simulated keyboard not found", "bad", "Not read", "idle"
        elif st is S.DETECTED:
            conn, cl, sync, sl = "Connected (simulated)", "ok", "Not read yet", "idle"
        elif st is S.SYNCED:
            conn, cl, sync, sl = "Connected (simulated)", "ok", "Synchronized (fresh read)", "ok"
        elif st is S.UNKNOWN:
            conn, cl, sync, sl = "Link not confirmed lost", "warn", "UNKNOWN: a fresh authorized read is required", "bad"
        else:
            conn, cl, sync, sl = "Disconnected", "bad", "Not synchronized", "bad"
        la = self._last_apply
        if la is None:
            ver, vl = "No apply yet", "idle"
        elif la.verified and self.manager.verified_rgb is not None:
            ver, vl = "Verified (simulated)", "ok"
        elif la.kind == "verified":
            ver, vl = "Was verified; the device state is no longer current", "idle"
        else:
            ver, vl = f"Not verified: {la.headline}", "bad" if la.severity == "bad" else "warn"
        tp = self._session_transport()
        return DeviceStatus(DEVICE_NAME, True, st, conn, cl, sync, sl, self._last_read, ver, vl,
                            tp.max_packets if tp else self._cap, self._cap_pending, len(tp.sent) if tp else self._last_session_packets,
                            tp is not None, self.manager.last_error or "", self._armed, self._plan is not None, self._plan_note)

    def close(self) -> None:
        self.manager.close()
