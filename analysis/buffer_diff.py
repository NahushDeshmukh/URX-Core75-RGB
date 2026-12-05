"""Buffer comparison helpers: changed positions, triplet-level diffs."""
from __future__ import annotations

from dataclasses import dataclass

from .rgb_reconstructor import hex_color


@dataclass(frozen=True)
class ByteChange:
    offset: int
    old: int
    new: int


@dataclass(frozen=True)
class TripletChange:
    offset: int           # byte offset of the first byte of the triplet (offset % 3 == 0 if aligned)
    old: tuple[int, int, int]
    new: tuple[int, int, int]

    def describe(self) -> str:
        return f"offset {self.offset}: {hex_color(self.old)} -> {hex_color(self.new)}"


def changed_bytes(a: bytes, b: bytes) -> list[ByteChange]:
    """Byte positions where a and b differ (compares over the shorter length)."""
    n = min(len(a), len(b))
    return [ByteChange(i, a[i], b[i]) for i in range(n) if a[i] != b[i]]


def changed_triplets(a: bytes, b: bytes) -> tuple[list[TripletChange], list[ByteChange]]:
    """Group byte changes into 3-byte aligned triplets.

    Returns (triplet_changes, bytes_in_unaligned_or_leftover_region).
    A change that straddles an alignment boundary is *not* silently merged; it shows
    up in the same aligned triplet bucket only when the bytes fall inside it, so the
    caller can see if a diff is consistent with 3-byte alignment.
    """
    n = min(len(a), len(b))
    tc, leftover = [], []
    seen: set[int] = set()
    for c in changed_bytes(a, b):
        base = c.offset - c.offset % 3
        if base + 3 > n:
            leftover.append(c)
            continue
        if base in seen:
            continue
        seen.add(base)
        tc.append(TripletChange(base, tuple(a[base:base + 3]), tuple(b[base:base + 3])))
    return tc, leftover
