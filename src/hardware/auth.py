"""H0: authorization of hardware operations. The ONLY module that creates authorization objects.

What this is and is not: Python cannot make an object unforgeable (any code in the process could, in principle, subvert it). This is a
guard against ACCIDENTS and a single audited place that issues permission, not a security boundary against malicious code. Concretely:
  * `Grant` objects can only be constructed with a module-private key; the application/GUI never builds one. It hands the user's
    TYPED confirmation text to `Authorizer.grant_*`, which checks it and issues the grant (like the Stage scripts' `SEND <digest>`).
  * a grant is SINGLE USE, EXPIRES (default 120 s), is bound to the issuing Authorizer, and is revoked by `revoke_all()` (the
    DeviceManager calls it on every disconnect or fault);
  * a WRITE grant is bound to the EXACT target buffer (typed digest + full SHA-256), so it cannot authorize any other write;
    it covers the one write group only: the freshness read before it and the verifying read after it each need their own READ grant;
  * a READ grant is bound to the pinned read group (digest 744db02f, identical to the Stage scripts); AA 22 puts OUT packets on the wire;
  * RECOVER exists as a permission level so nothing else can pose as it, but NO issuer exists in this stage (recovery is a later,
    separately authorized stage; the existing offline `src/recovery.py` is not wired in).
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from ..controller import read_state_step, write_rgb_step
from ..protocol import ProtocolError
from ..rgb_buffer import RgbBuffer
from .interfaces import HardwareError

DEFAULT_TTL_S = 120.0
_ISSUE_KEY = object()                     # never exported; only Authorizer passes it


class AuthorizationError(HardwareError):
    """Authorization missing, wrong, expired, reused or revoked. Nothing was sent to the device."""


class Permission(Enum):
    READ = "read"
    WRITE = "write"
    RECOVER = "recover"                   # no issuer in this stage


def read_digest() -> str:
    """Digest of the read group (AA 10, AA 14 x2, AA 22 x7, AA 11), as pinned by the Stage scripts."""
    return read_state_step().digest


def write_digest(target_rgb: bytes) -> str:
    """Digest of the write group that would send `target_rgb` (same function the Stage scripts pin)."""
    try:
        return write_rgb_step(RgbBuffer(target_rgb)).digest
    except ProtocolError as e:
        raise AuthorizationError(f"invalid target buffer: {e}") from None


@dataclass(frozen=True, eq=False)
class Grant:
    permission: Permission
    digest: str
    token_id: int
    issued_at: float
    expires_at: float
    epoch: int
    scope_sha256: str | None = None       # WRITE: SHA-256 of the exact target buffer
    _key: object = field(default=None, repr=False)

    def __post_init__(self):
        if self._key is not _ISSUE_KEY:
            raise AuthorizationError("authorization grants can only be issued by an Authorizer")


class Authorizer:
    def __init__(self, clock: Callable[[], float] = time.monotonic, ttl_s: float = DEFAULT_TTL_S):
        if not ttl_s > 0:
            raise ValueError("ttl_s must be positive")
        self._clock = clock
        self._ttl = ttl_s
        self._live: dict = {}
        self._next_id = 1
        self._epoch = 0

    def now(self) -> float:
        return self._clock()

    # --- issuing (typed confirmation required) ---------------------------------------------------------------------
    @staticmethod
    def _typed_ok(typed, verb: str, digest: str) -> bool:
        return isinstance(typed, str) and typed.strip() == f"{verb} {digest}"

    def _issue(self, permission: Permission, digest: str, scope: str | None) -> Grant:
        now = self._clock()
        g = Grant(permission, digest, self._next_id, now, now + self._ttl, self._epoch, scope, _ISSUE_KEY)
        self._next_id += 1
        self._live[g.token_id] = g
        return g

    def grant_read(self, typed: str) -> Grant:
        d = read_digest()
        if not self._typed_ok(typed, "READ", d):
            raise AuthorizationError(f"read not authorized: type exactly 'READ {d}'")
        return self._issue(Permission.READ, d, None)

    def grant_write(self, typed: str, target_rgb: bytes) -> Grant:
        d = write_digest(target_rgb)
        if not self._typed_ok(typed, "SEND", d):
            raise AuthorizationError(f"write not authorized: type exactly 'SEND {d}'")
        return self._issue(Permission.WRITE, d, hashlib.sha256(target_rgb).hexdigest())

    # --- using ------------------------------------------------------------------------------------------------------
    def consume(self, grant, permission: Permission, *, target_rgb: bytes | None = None) -> None:
        """Validate and burn `grant` for `permission`. Raises AuthorizationError on ANY problem; once a registered grant is
        presented it is burned even if a later check fails (a wrong use must not leave a reusable grant behind)."""
        if not isinstance(grant, Grant):
            raise AuthorizationError("not an authorization grant")
        if self._live.get(grant.token_id) is not grant:
            raise AuthorizationError("grant is unknown, already used or revoked")
        del self._live[grant.token_id]
        if grant.permission is not permission:
            raise AuthorizationError(f"grant is for {grant.permission.value}, not {permission.value}")
        if grant.epoch != self._epoch:
            raise AuthorizationError("grant was revoked")
        if self._clock() >= grant.expires_at:
            raise AuthorizationError("grant expired")
        if permission is Permission.WRITE:
            if target_rgb is None:
                raise AuthorizationError("a write grant must be consumed against the exact target buffer")
            if write_digest(target_rgb) != grant.digest or hashlib.sha256(target_rgb).hexdigest() != grant.scope_sha256:
                raise AuthorizationError("write grant does not match this buffer (digest mismatch)")
        elif target_rgb is not None:
            raise AuthorizationError("only a write grant is bound to a buffer")

    def revoke_all(self) -> None:
        self._epoch += 1
        self._live.clear()

    @property
    def outstanding(self) -> int:
        return len(self._live)
