"""H1: DeviceManager, the single gate between the application and a keyboard device.

States (nothing happens by itself: the manager has no thread, timer, callback or exit hook; every transition is the result of an
explicit call):

    IDLE          created. NOTHING has been detected, read or written (this is the state at application startup).
    ABSENT        detect() found no (or more than one) supported keyboard.
    DETECTED      detect() found exactly one; nothing was opened, read or written.
    SYNCED        a fresh authorized read (or a verified write) gives us a current snapshot.
    UNKNOWN       a fault happened (timeout, bad acknowledgement, failed verification, ...): the device state is not known; a fresh
                  authorized read is required. No write is possible from here.
    DISCONNECTED  the link was lost. Reconnection only ever leads to DETECTED via an explicit detect(): never to a read or a write.

Rules enforced here (each has an automated test):
  * detect() is passive; read_state needs a READ grant (AA 22 puts OUT packets on the wire); writing needs a WRITE grant bound to the
    exact target buffer; there is NO recovery operation in this class and nothing re-sends anything after a fault or a disconnect;
  * apply is two-phase: prepare_apply (fresh read, translate, backup, show the plan) then execute_apply (READ grant: is the keyboard
    still in the planned state? WRITE grant: one write; READ grant: verifying read-back). A changed keyboard rejects the plan with NO
    write (stale plan). EVERY AA 22 read, including these two, needs its own READ grant at this boundary. No retries;
  * only ELIGIBLE keys are written (WritePolicy x DeviceProfile); every other byte is copied from the fresh read;
  * "acknowledged" and "verified" are different facts (WriteOutcome). Only a byte-for-byte equal read-back is VERIFIED;
  * H4.1, OPERATION SESSIONS: every authorized operation opens its OWN device session through `DeviceFinder.open(info, budget=...)` and
    closes it when the operation ends, on every exit path. Read and Review get exactly one read's packets, Apply gets freshness read +
    write + verifying read in ONE session. No session, snapshot or packet count survives from one operation to the next, so no budget
    depends on what the user did before. Before the write's first packet the manager checks that the session can still carry the write AND
    its verifying read (`KeyboardDevice.packets_remaining`); if not it refuses with NOT_SENT and sends nothing (no AA 23, no retry).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable

from ..devices import get_profile, registered_profile_ids
from ..engine import Frame
from ..protocol import ProtocolError
from .auth import Authorizer, Permission, write_digest
from .eligibility import FIRST_APPLY_POLICY, WritePolicy
from .interfaces import (DeviceFinder, DeviceInfo, DeviceSnapshot, HardwareError, InsufficientPacketBudget, KeyboardDevice,
                         PartialWriteError, TransportDisconnected, WriteOutcome, WriteReceipt)
from .translator import FrameTranslator
from .verify import check_only_allowed_changed, diff_offsets, settings_unchanged, verify_readback

PLAN_TTL_S = 300.0


class ConnectionState(Enum):
    IDLE = "idle"
    ABSENT = "absent"
    DETECTED = "detected"
    SYNCED = "synced"
    UNKNOWN = "unknown"
    DISCONNECTED = "disconnected"


S = ConnectionState
ALLOWED_TRANSITIONS = {
    S.IDLE: {S.DETECTED, S.ABSENT},
    S.ABSENT: {S.ABSENT, S.DETECTED},
    S.DETECTED: {S.DETECTED, S.ABSENT, S.SYNCED, S.UNKNOWN, S.DISCONNECTED},
    S.SYNCED: {S.SYNCED, S.DETECTED, S.ABSENT, S.UNKNOWN, S.DISCONNECTED},
    S.UNKNOWN: {S.UNKNOWN, S.DETECTED, S.ABSENT, S.SYNCED, S.DISCONNECTED},
    S.DISCONNECTED: {S.DISCONNECTED, S.DETECTED, S.ABSENT},
}


@dataclass(eq=False)
class ApplyPlan:
    """What would be written, built from a FRESH read. Valid only until anything else happens to the manager, and only if the keyboard
    still holds exactly `base` when it is executed (`base_sha256`): the preserved bytes must never overwrite newer device state."""
    target_rgb: bytes
    base: DeviceSnapshot
    base_sha256: str               # SHA-256 of the RGB buffer this plan was built from
    digest: str                    # the typed-confirmation digest of the write group
    written_leds: tuple
    ignored_leds: tuple
    changed_offsets: tuple
    eligible_offsets: frozenset
    backup_ref: object             # whatever the backup sink returned: a backup exists before any write
    created_at: float
    epoch: int
    stale: bool = False            # set when execution found the keyboard changed; a stale plan can never be executed

    @property
    def changed(self) -> bool:
        return bool(self.changed_offsets)


@dataclass(frozen=True)
class ApplyResult:
    outcome: WriteOutcome
    state: ConnectionState
    acknowledged: bool
    mismatched_offsets: tuple = ()
    message: str = ""
    receipt: WriteReceipt | None = None
    stale: bool = False            # True when the plan was rejected because the keyboard no longer held the planned base state
    budget_refused: bool = False   # True when the write was refused BEFORE its first packet: the session could not carry write + verification

    @property
    def verified(self) -> bool:
        """True ONLY for a byte-for-byte equal read-back. An acknowledgement never makes this True."""
        return self.outcome is WriteOutcome.VERIFIED


class DeviceManager:
    def __init__(self, finder: DeviceFinder, authorizer: Authorizer, *, policy: WritePolicy = FIRST_APPLY_POLICY,
                 backup_sink: Callable[[DeviceSnapshot], object] | None = None):
        # Deliberately does nothing else: no detection, no open, no read, no write at construction.
        self._finder = finder
        self._auth = authorizer
        self._policy = policy
        self._backup_sink = backup_sink
        self._state = S.IDLE
        self._info: DeviceInfo | None = None
        self._device: KeyboardDevice | None = None    # the CURRENT operation's session only; None between operations
        self._snapshot: DeviceSnapshot | None = None
        self._verified: bytes | None = None
        self._plan: ApplyPlan | None = None
        self._epoch = 0
        self.last_error: str | None = None
        self.transitions: list = []
        self.close_failures: list = []                # H4.2b: (exception type name, text) of every session close() that raised (diagnostic only)

    # --- observation (never touches the device) --------------------------------------------------------------------
    @property
    def state(self) -> ConnectionState:
        return self._state

    @property
    def info(self) -> DeviceInfo | None:
        return self._info

    @property
    def snapshot(self) -> DeviceSnapshot | None:
        """The last fresh read; None whenever the state is not SYNCED."""
        return self._snapshot

    @property
    def verified_rgb(self) -> bytes | None:
        """The buffer the keyboard was last PROVEN to hold by a read-back after our write (None after any fault or disconnect)."""
        return self._verified

    # --- internals --------------------------------------------------------------------------------------------------
    def _set(self, new: ConnectionState, reason: str) -> None:
        if new not in ALLOWED_TRANSITIONS[self._state]:
            raise HardwareError(f"illegal state transition {self._state.value} -> {new.value} ({reason})")
        self.transitions.append((self._state, new, reason))
        self._state = new

    def _open_session(self, budget: int | None) -> KeyboardDevice:
        """Open the one session of the operation that is starting (never reuse an earlier one)."""
        if self._device is not None:
            raise HardwareError("internal error: an operation session is already open")
        dev = self._finder.open(self._info, budget=budget)
        self._device = dev
        return dev

    def _drop_device(self) -> None:
        """End the operation session (idempotent). A close() that raises an ordinary Exception must never mask the operation's own outcome, so
        it is not re-raised, but it is NOT silent: it is recorded in `close_failures` (H4.2b). The close is attempted once, never retried, and
        the session is forgotten first so it can never be reused. BaseException (Ctrl+C, SystemExit) from close() is not caught here."""
        dev, self._device = self._device, None
        if dev is not None:
            try:
                dev.close()
            except Exception as e:
                self.close_failures.append((type(e).__name__, str(e)))

    def _lose_state(self) -> None:
        self._snapshot = self._plan = self._verified = None
        self._auth.revoke_all()

    def _link_lost(self, reason: str) -> None:
        self._drop_device()
        self._lose_state()
        self.last_error = reason
        self._set(S.DISCONNECTED, reason)

    def _unknown(self, reason: str) -> None:
        self._lose_state()
        self.last_error = reason
        self._set(S.UNKNOWN, reason)

    def _abandon(self, reason: str) -> None:
        """H4.2b state protection for an exception that must NOT be translated or swallowed (KeyboardInterrupt, SystemExit, GeneratorExit, or
        anything that escaped unclassified): end the session, invalidate snapshot / plan / verified buffer, revoke every grant, and fall to
        UNKNOWN. It never raises, never sets DISCONNECTED (nothing positively established it) and leaves an existing DISCONNECTED/ABSENT state
        alone. The caller re-raises the ORIGINAL exception right after."""
        try:
            self._drop_device()
        finally:                                      # the invalidation runs even if cleanup itself is interrupted (that exception propagates)
            self._lose_state()
            self.last_error = reason
            if S.UNKNOWN in ALLOWED_TRANSITIONS[self._state]:
                self._set(S.UNKNOWN, reason)

    def _require_detected(self) -> None:
        if self._state in (S.IDLE, S.ABSENT, S.DISCONNECTED) or self._info is None:
            raise HardwareError(f"no detected device (state {self._state.value}): call detect() first")

    # --- detection (passive) ----------------------------------------------------------------------------------------
    def detect(self) -> ConnectionState:
        """Explicit user action. Enumeration only: no device is opened, read or written, and any earlier snapshot is discarded."""
        self._drop_device()
        self._lose_state()
        self._info = None
        try:
            found = [i for i in self._finder.find() if i.profile_id in registered_profile_ids()]
        except HardwareError as e:
            self.last_error = str(e)
            self._set(S.ABSENT, "detection failed")
            return self._state
        except BaseException as e:
            # H4.2b: an UNEXPECTED finder failure is not evidence that the keyboard is absent, so ABSENT is never claimed. Device info, snapshot,
            # plan and verified buffer were cleared and every grant revoked above; the state falls to UNKNOWN where that transition exists
            # (from DETECTED / SYNCED / UNKNOWN). From IDLE / ABSENT / DISCONNECTED the state is left as it was: those already claim nothing
            # about a trustworthy device, and the transition table is not widened for this. The ORIGINAL exception is re-raised unchanged.
            self._abandon(f"detection failed unexpectedly ({type(e).__name__}): {e}")
            raise
        if len(found) == 1:
            self._info, self.last_error = found[0], None
            self._set(S.DETECTED, "detected")
        else:
            self.last_error = None if not found else f"{len(found)} supported keyboards found; expected exactly one"
            self._set(S.ABSENT, "none found" if not found else "ambiguous")
        return self._state

    # --- read (needs a READ grant) ---------------------------------------------------------------------------------
    def read_state(self, read_grant) -> DeviceSnapshot:
        self._require_detected()
        self._auth.consume(read_grant, Permission.READ)            # raises before any device contact
        try:
            try:
                dev = self._open_session(self._info.read_budget)   # this read's own session: exactly one read's packets
                snap = dev.read_state()
            except TransportDisconnected as e:
                self._link_lost(f"disconnected during read: {e}")
                raise
            except (HardwareError, ProtocolError) as e:
                self._unknown(f"read failed: {e}")
                raise
            except Exception as e:                                # H4.2b: anything the adapter did not translate (bare OSError, TransportError, ...)
                self._unknown(f"read failed unexpectedly ({type(e).__name__}): {e}")
                raise
            finally:
                self._drop_device()                               # the session ends with the operation, whatever happened
        except BaseException as e:
            if not isinstance(e, Exception):                      # KeyboardInterrupt / SystemExit / ...: protect the state, never translate
                self._abandon(f"read interrupted ({type(e).__name__})")
            raise
        self._epoch += 1
        self._plan = None
        self._snapshot = snap
        self.last_error = None
        self._set(S.SYNCED, "fresh read")
        return snap

    # --- apply, phase 1: plan (fresh read + translate + backup) -----------------------------------------------------
    def prepare_apply(self, frame: Frame, read_grant) -> ApplyPlan:
        self._require_detected()
        if self._backup_sink is None:
            raise HardwareError("no backup sink configured: refusing to plan a write")
        profile = get_profile(self._info.profile_id)
        translator = FrameTranslator(profile, self._policy)         # validates the policy against the profile
        if not isinstance(frame, Frame) or frame.led_count != profile.led_count:
            raise HardwareError(f"frame must be a Frame of {profile.led_count} LEDs")
        snap = self.read_state(read_grant)                          # a failed read already left UNKNOWN with no plan (see read_state)
        try:
            res = translator.translate(frame, snap.rgb)
            try:
                ref = self._backup_sink(snap)
            except Exception as e:
                raise HardwareError(f"backup failed, nothing will be written: {e}") from e
            plan = ApplyPlan(res.buffer, snap, snap.rgb_sha256, write_digest(res.buffer), res.written_leds, res.ignored_leds, res.changed_offsets,
                             res.eligible_offsets, ref, self._auth.now(), self._epoch)
        except BaseException:                                       # H4.2b: whatever interrupts planning, no half-built plan may survive
            self._plan = None
            raise
        self._plan = plan
        return plan

    # --- apply, phase 2: freshness check, one write, one verifying read-back ----------------------------------------
    def execute_apply(self, plan: ApplyPlan, write_grant, *, fresh_read_grant, verify_read_grant) -> ApplyResult:
        """Three separately authorized steps, like the Stage scripts: a READ (is the keyboard still in the planned state?), the WRITE
        (bound to the exact target buffer) and a READ (verification). Every AA 22 read needs its own READ grant. All three grants are
        validated and burned BEFORE any device contact, so a bad grant means nothing was sent.
        If the freshness read differs from the planned base (RGB or settings), NOTHING is written: the plan is marked stale, all
        outstanding grants are revoked and a new prepare_apply is required. No automatic re-plan, no retry."""
        if plan.stale or plan is not self._plan or self._state is not S.SYNCED or plan.epoch != self._epoch:
            raise HardwareError("plan is stale or not current: prepare a new one (it needs a fresh read)")
        if self._auth.now() - plan.created_at > PLAN_TTL_S:
            raise HardwareError("plan expired: prepare a new one")
        if not plan.changed:
            raise HardwareError("nothing to write: the target equals the keyboard's current buffer")
        check_only_allowed_changed(plan.base.rgb, plan.target_rgb, plan.eligible_offsets)
        self._auth.consume(fresh_read_grant, Permission.READ)
        self._auth.consume(verify_read_grant, Permission.READ)
        self._auth.consume(write_grant, Permission.WRITE, target_rgb=plan.target_rgb)   # all raise before any device contact
        self._plan = None
        self._epoch += 1
        try:
            dev = self._open_session(self._info.apply_budget)     # the apply's own session: freshness read + write + verifying read
        except TransportDisconnected as e:
            self._link_lost(f"link lost before the write: {e}")
            return ApplyResult(WriteOutcome.NOT_SENT, self._state, False, (), f"nothing was written (link lost): {e}")
        except (HardwareError, ProtocolError) as e:
            self._unknown(f"apply session could not be opened: {e}")
            return ApplyResult(WriteOutcome.NOT_SENT, self._state, False, (), f"nothing was written (session could not be opened): {e}")
        except Exception as e:                                    # H4.2b: an unexpected failure to open: nothing was sent
            self._unknown(f"apply session could not be opened ({type(e).__name__}): {e}")
            return ApplyResult(WriteOutcome.NOT_SENT, self._state, False, (), f"nothing was written (session could not be opened, "
                                                                              f"{type(e).__name__}): {e}")
        except BaseException as e:                                # Ctrl+C / SystemExit while opening: protect the state, re-raise unchanged
            self._abandon(f"apply interrupted while opening the session ({type(e).__name__})")
            raise
        try:
            return self._apply_in_session(dev, plan)
        except BaseException as e:
            # Reached only by an exception that no phase classified (a BaseException, or a failure in the manager's own steps between the
            # phases). The phases below turn every ordinary Exception into a classified ApplyResult, so this never translates anything: it
            # invalidates snapshot / plan / verified buffer / grants, falls to UNKNOWN and re-raises the ORIGINAL exception.
            self._abandon(f"apply failed unexpectedly ({type(e).__name__})")
            raise
        finally:
            self._drop_device()                                   # closed on EVERY exit path; never reused

    def _refuse_write(self, fresh: DeviceSnapshot, why: str) -> ApplyResult:
        """The write was refused BEFORE its first packet because the session cannot carry write + verification. Nothing was written and
        the freshness read just proved the keyboard still holds the planned base, so this is SYNCED (not UNKNOWN). No retry."""
        self._auth.revoke_all()
        self._snapshot = fresh
        self.last_error = why
        self._set(S.SYNCED, "write refused: insufficient packet budget")
        return ApplyResult(WriteOutcome.NOT_SENT, self._state, False, (), f"nothing was written, no AA 23 was sent: {why}", None, False, True)

    def _apply_in_session(self, dev: KeyboardDevice, plan: ApplyPlan) -> ApplyResult:
        try:
            fresh = dev.read_state()                              # freshness read (READ grant #1): nothing has been written yet
        except TransportDisconnected as e:
            self._link_lost(f"link lost before the write: {e}")
            return ApplyResult(WriteOutcome.NOT_SENT, self._state, False, (), f"nothing was written (link lost): {e}")
        except (HardwareError, ProtocolError) as e:
            self._unknown(f"pre-write read failed: {e}")
            return ApplyResult(WriteOutcome.NOT_SENT, self._state, False, (), f"nothing was written (pre-write read failed): {e}")
        except Exception as e:                                    # H4.2b: untranslated failure of the freshness read: no AA 23 has been sent
            self._unknown(f"pre-write read failed unexpectedly ({type(e).__name__}): {e}")
            return ApplyResult(WriteOutcome.NOT_SENT, self._state, False, (),
                               f"nothing was written (pre-write read failed unexpectedly, {type(e).__name__}): {e}")
        if fresh.rgb_sha256 != plan.base_sha256 or not settings_unchanged(plan.base.settings, fresh.settings):
            plan.stale = True
            self._auth.revoke_all()
            self._snapshot = fresh                                # an authorized fresh read: this IS the current state now
            self.last_error = "keyboard state changed since the plan was prepared"
            self._set(S.SYNCED, "plan rejected: stale")
            return ApplyResult(WriteOutcome.NOT_SENT, self._state, False, diff_offsets(plan.base.rgb, fresh.rgb),
                               "nothing was written: the keyboard changed since the plan was prepared; prepare a new plan", None, True)
        need = self._info.write_and_verify_packets                # PRE-FLIGHT GATE: write + verifying read must both fit, BEFORE any AA 23
        if need is not None:
            left = dev.packets_remaining
            if left is None:
                return self._refuse_write(fresh, "the device session does not report its remaining packet budget, so write + verification "
                                                 "cannot be guaranteed")
            if left < need:
                return self._refuse_write(fresh, f"the session has {left} packets left but the write and its verifying read need {need}")
        try:
            receipt = dev.write_rgb(plan.target_rgb)
        except InsufficientPacketBudget as e:                     # the adapter's own check, nothing was sent
            return self._refuse_write(fresh, str(e))
        except (TransportDisconnected, PartialWriteError) as e:
            # PARTIAL STATE POSSIBLE either way. DISCONNECTED only when the transport CONFIRMED the device is gone; a timeout, bad
            # acknowledgement or any other failure leaves the link status unknown, so the state is UNKNOWN (grants revoked by both paths).
            if isinstance(e, TransportDisconnected) or getattr(e, "disconnected", False):
                self._link_lost(f"link lost during write: {e}")
            else:
                self._drop_device()               # a failed write session is never reused; the next AUTHORIZED read opens a fresh one
                self._unknown(f"write failed after the first AA 23 was sent: {e}")
            return ApplyResult(WriteOutcome.ABORTED, self._state, False, (),
                               f"write aborted, PARTIAL STATE POSSIBLE (the keyboard may hold a mixture of old and new data): {e}")
        except (HardwareError, ProtocolError) as e:
            self._unknown(f"write failed: {e}")
            return ApplyResult(WriteOutcome.ABORTED, self._state, False, (), f"write failed, the keyboard state is UNKNOWN: {e}")
        except Exception as e:
            # H4.2b: an exception the adapter did not translate. The manager cannot know whether an AA 23 had left, so it assumes the worst
            # (as the adapter does after the first AA 23): ABORTED, UNKNOWN, partial state possible. Never DISCONNECTED, never retried.
            self._unknown(f"write failed unexpectedly ({type(e).__name__}): {e}")
            return ApplyResult(WriteOutcome.ABORTED, self._state, False, (),
                               f"write aborted unexpectedly ({type(e).__name__}), PARTIAL STATE POSSIBLE (the keyboard may hold a mixture of old "
                               f"and new data): {e}")
        if not receipt.acknowledged:
            self._unknown("device did not acknowledge the write")
            return ApplyResult(WriteOutcome.ABORTED, self._state, False, (), "no acknowledgement; the keyboard state is UNKNOWN", receipt)
        try:
            after = dev.read_state()                              # verifying read-back (READ grant #2)
        except TransportDisconnected as e:
            self._link_lost(f"link lost during verification: {e}")
            return ApplyResult(WriteOutcome.ACKNOWLEDGED_UNVERIFIED, self._state, True, (),
                               f"acknowledged but NOT verified (link lost): {e}", receipt)
        except (HardwareError, ProtocolError) as e:
            self._unknown(f"verification read failed: {e}")
            return ApplyResult(WriteOutcome.ACKNOWLEDGED_UNVERIFIED, self._state, True, (),
                               f"acknowledged but NOT verified: {e}", receipt)
        except Exception as e:                                    # H4.2b: untranslated failure of the verifying read: never VERIFIED
            self._unknown(f"verification read failed unexpectedly ({type(e).__name__}): {e}")
            return ApplyResult(WriteOutcome.ACKNOWLEDGED_UNVERIFIED, self._state, True, (),
                               f"acknowledged but NOT verified (unexpected {type(e).__name__}): {e}", receipt)
        check = verify_readback(plan.target_rgb, after.rgb)
        if not check.ok or not settings_unchanged(plan.base.settings, after.settings):
            why = check.detail or "settings block changed"
            self._unknown(f"verification failed: {why}")
            return ApplyResult(WriteOutcome.VERIFICATION_FAILED, self._state, True, check.mismatched_offsets,
                               f"acknowledged but the read-back does NOT equal the target ({why}); the keyboard state is UNKNOWN", receipt)
        self._snapshot, self._verified, self.last_error = after, plan.target_rgb, None
        self._set(S.SYNCED, "write verified")
        return ApplyResult(WriteOutcome.VERIFIED, self._state, True, (), "verified by read-back", receipt)

    # --- link events and shutdown ------------------------------------------------------------------------------------
    def notify_link_lost(self, reason: str = "link lost") -> None:
        """For a caller that learns the keyboard is gone (e.g. a later hot-plug watcher). Sends nothing."""
        if self._state in (S.IDLE, S.ABSENT, S.DISCONNECTED):
            return
        self._link_lost(reason)

    def disconnect(self) -> None:
        """A DELIBERATE user disconnect (not a fault): drop the session, forget the snapshot, plan and verified state, revoke every grant
        and enter DISCONNECTED. Sends nothing, restores nothing, and never reconnects: the way back is an explicit detect() and then a
        fresh authorized read. Nothing is claimed about the keyboard's state afterwards. A no-op when there is nothing to disconnect."""
        if self._state in (S.IDLE, S.ABSENT, S.DISCONNECTED):
            return
        self._drop_device()
        self._lose_state()
        self.last_error = None
        self._set(S.DISCONNECTED, "disconnected by user")

    def close(self) -> None:
        """Release the device handle. Sends nothing, restores nothing."""
        self._drop_device()
