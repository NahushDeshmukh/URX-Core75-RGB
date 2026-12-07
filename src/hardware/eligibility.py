"""H0: write ELIGIBILITY, deliberately separate from mapping CONFIDENCE.

Confidence (how well we know which LED a key drives) lives in the device profile (`Confidence`). Eligibility (may this application
write that key to the physical keyboard right now?) is a separate, explicit allow-list. A capture-supported key does NOT become
eligible by itself, and an eligible key must still satisfy the policy's confidence requirement.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ..devices import Confidence, DeviceProfile
from .interfaces import HardwareError


class PolicyError(HardwareError):
    """A write policy does not fit the device profile."""


class MappingStatus(Enum):
    CONFIRMED = "physically_confirmed"        # the user saw it on the keyboard (Esc, A, S on URX; user-reported)
    CAPTURE_SUPPORTED = "capture_supported"   # a capture shows the triplet change; key identity from labels only
    UNKNOWN = "unknown"                       # no mapping, or an unverified one


def mapping_status(profile: DeviceProfile, key_id: str) -> MappingStatus:
    if not profile.has_mapping(key_id):
        return MappingStatus.UNKNOWN
    c = profile.mapping(key_id).confidence
    if c is Confidence.PHYSICALLY_CONFIRMED:
        return MappingStatus.CONFIRMED
    if c is Confidence.CAPTURE_SUPPORTED:
        return MappingStatus.CAPTURE_SUPPORTED
    return MappingStatus.UNKNOWN


@dataclass(frozen=True)
class WritePolicy:
    name: str
    allowed_keys: frozenset
    require_confirmed: bool = True

    def __post_init__(self):
        keys = frozenset(self.allowed_keys)
        if not keys or any(type(k) is not str or not k for k in keys):
            raise PolicyError("a write policy needs a non-empty set of key names")
        if len({k.casefold() for k in keys}) != len(keys):
            raise PolicyError("duplicate key names in a write policy")
        object.__setattr__(self, "allowed_keys", keys)

    def validate_against(self, profile: DeviceProfile) -> None:
        """Fail loudly (never silently skip) if an allowed key is unmapped, or unconfirmed while confirmation is required."""
        for k in sorted(self.allowed_keys):
            if not profile.has_mapping(k):
                raise PolicyError(f"policy {self.name!r}: key {k!r} has no RGB mapping in profile {profile.profile_id!r}")
            if self.require_confirmed and mapping_status(profile, k) is not MappingStatus.CONFIRMED:
                raise PolicyError(f"policy {self.name!r}: key {k!r} is {mapping_status(profile, k).value}, "
                                  "but this policy requires physical confirmation")

    def eligible_mappings(self, profile: DeviceProfile) -> tuple:
        self.validate_against(profile)
        return tuple(sorted((profile.mapping(k) for k in self.allowed_keys), key=lambda m: m.led_index))

    def is_eligible(self, profile: DeviceProfile, key_id: str) -> bool:
        self.validate_against(profile)
        return any(k.casefold() == str(key_id).casefold() for k in self.allowed_keys)


# The user's decision (2026-12-08): the first physical apply is restricted to the only physically confirmed keys.
FIRST_APPLY_POLICY = WritePolicy("first_apply_confirmed_keys", frozenset({"Esc", "A", "S"}), require_confirmed=True)
