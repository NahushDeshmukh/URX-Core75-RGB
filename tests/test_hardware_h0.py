"""H0: eligibility, FrameTranslator, verification functions and the authorization mechanism. Offline only: no HID, no packets."""
import ast
import copy
import random
from pathlib import Path

import pytest

from src.controller import write_rgb_step
from src.devices import get_profile
from src.engine import Frame
from src.hardware import (FIRST_APPLY_POLICY, AuthorizationError, Authorizer, FrameTranslator, Grant, MappingStatus, Permission,
                          PolicyError, TranslationError, VerificationError, WritePolicy, check_only_allowed_changed, diff_leds,
                          diff_offsets, mapping_status, read_digest, settings_unchanged, verify_readback, write_digest)
from src.hardware.auth import _ISSUE_KEY
from src.protocol import RGB_LEN
from src.rgb_buffer import RgbBuffer

ROOT = Path(__file__).resolve().parent.parent
PROFILE = get_profile("urx_core75_se")
CONFIRMED = {"Esc": 0, "A": 135, "S": 138}


def rand_buf(seed=1) -> bytes:
    return random.Random(seed).randbytes(RGB_LEN)


def wild_frame() -> Frame:
    return Frame.from_colors([((i * 5) % 256, (i * 11 + 3) % 256, (i * 17 + 9) % 256) for i in range(128)])


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ------------------------------------------------------------------ B: confidence is separate from eligibility
def test_mapping_status_three_levels():
    assert {k: mapping_status(PROFILE, k) for k in ("Esc", "A", "S")} == {k: MappingStatus.CONFIRMED for k in ("Esc", "A", "S")}
    capture = [k for k in PROFILE.mapped_keys if k not in CONFIRMED]
    assert len(capture) == 13 and all(mapping_status(PROFILE, k) is MappingStatus.CAPTURE_SUPPORTED for k in capture)
    unmapped = PROFILE.layout_keys_without_mapping()
    assert len(unmapped) > 60 and all(mapping_status(PROFILE, k) is MappingStatus.UNKNOWN for k in unmapped)
    assert mapping_status(PROFILE, "NoSuchKey") is MappingStatus.UNKNOWN


def test_first_apply_policy_is_exactly_the_confirmed_keys():
    assert FIRST_APPLY_POLICY.allowed_keys == frozenset(CONFIRMED)
    assert FIRST_APPLY_POLICY.require_confirmed
    assert {m.key_id: m.buffer_offset for m in FIRST_APPLY_POLICY.eligible_mappings(PROFILE)} == CONFIRMED
    assert set(FIRST_APPLY_POLICY.allowed_keys) == set(PROFILE.confirmed_keys)


def test_capture_supported_keys_are_not_eligible_automatically():
    for k in PROFILE.mapped_keys:
        assert FIRST_APPLY_POLICY.is_eligible(PROFILE, k) == (k in CONFIRMED)
    assert not FIRST_APPLY_POLICY.is_eligible(PROFILE, "Q")
    assert not FIRST_APPLY_POLICY.is_eligible(PROFILE, PROFILE.layout_keys_without_mapping()[0])


def test_policy_naming_an_unconfirmed_or_unmapped_key_fails_loudly():
    with pytest.raises(PolicyError, match="requires physical confirmation"):
        WritePolicy("p", frozenset({"Esc", "Q"})).validate_against(PROFILE)
    with pytest.raises(PolicyError, match="no RGB mapping"):
        WritePolicy("p", frozenset({PROFILE.layout_keys_without_mapping()[0]})).validate_against(PROFILE)
    with pytest.raises(PolicyError):
        FrameTranslator(PROFILE, WritePolicy("p", frozenset({"Q"})))
    # relaxing the confirmation requirement is an explicit, separate decision (not the default)
    assert WritePolicy("p", frozenset({"Q"}), require_confirmed=False).eligible_mappings(PROFILE)[0].key_id == "Q"


def test_policy_shape_checks_and_immutability():
    for bad in (frozenset(), frozenset({""}), frozenset({"A", "a"}), frozenset({1})):
        with pytest.raises(PolicyError):
            WritePolicy("p", bad)
    with pytest.raises(Exception):
        FIRST_APPLY_POLICY.require_confirmed = False


# ------------------------------------------------------------------ translator
def test_translate_writes_only_eligible_triplets_and_preserves_every_other_byte():
    base, frame = rand_buf(), wild_frame()
    res = FrameTranslator(PROFILE, FIRST_APPLY_POLICY).translate(frame, base)
    want = bytearray(base)
    for off in CONFIRMED.values():
        want[off: off + 3] = bytes(frame.color(off // 3))
    assert res.buffer == bytes(want)
    assert set(res.changed_offsets) <= {o + i for o in CONFIRMED.values() for i in range(3)}
    assert res.eligible_leds == (0, 45, 46)
    outside = [i for i in range(RGB_LEN) if i not in res.eligible_offsets]
    assert all(res.buffer[i] == base[i] for i in outside) and len(outside) == RGB_LEN - 9


def test_unmapped_and_capture_supported_leds_are_preserved_even_if_the_frame_differs():
    base, frame = rand_buf(2), wild_frame()
    res = FrameTranslator(PROFILE, FIRST_APPLY_POLICY).translate(frame, base)
    q = PROFILE.led_for_key("Q")
    assert res.buffer[q * 3: q * 3 + 3] == base[q * 3: q * 3 + 3]
    assert q in res.ignored_leds
    unmapped = {l for l in range(128) if PROFILE.key_for_led(l) is None}
    assert len(unmapped) >= 100 and unmapped <= set(res.ignored_leds)
    assert not set(res.written_leds) & set(res.ignored_leds)


def test_translate_is_deterministic_and_idempotent():
    t = FrameTranslator(PROFILE, FIRST_APPLY_POLICY)
    base, frame = rand_buf(3), wild_frame()
    r1 = t.translate(frame, base)
    assert r1 == t.translate(frame, base)
    r2 = t.translate(frame, r1.buffer)                 # applying the same frame again changes nothing
    assert r2.buffer == r1.buffer and not r2.changed and r2.written_leds == ()


def test_translate_reports_no_change_when_eligible_keys_already_match():
    base = rand_buf(4)
    frame = Frame.from_colors([tuple(base[i * 3: i * 3 + 3]) for i in range(128)])
    assert not FrameTranslator(PROFILE, FIRST_APPLY_POLICY).translate(frame, base).changed


def test_translate_with_a_relaxed_policy_writes_that_key_only():
    pol = WritePolicy("test", frozenset({"Q"}), require_confirmed=False)
    base, frame = rand_buf(5), Frame.filled(128, (1, 2, 3))
    res = FrameTranslator(PROFILE, pol).translate(frame, base)
    assert res.buffer[90:93] == bytes((1, 2, 3)) and res.buffer[:90] == base[:90] and res.buffer[93:] == base[93:]


def test_translate_rejects_bad_inputs():
    t = FrameTranslator(PROFILE, FIRST_APPLY_POLICY)
    with pytest.raises(TranslationError):
        t.translate(Frame.black(64), rand_buf())
    with pytest.raises(TranslationError):
        t.translate(b"x" * 384, rand_buf())
    with pytest.raises(VerificationError):
        t.translate(Frame.black(128), rand_buf()[:100])
    with pytest.raises(VerificationError):
        t.translate(Frame.black(128), bytearray(rand_buf()))


# ------------------------------------------------------------------ verification
def test_diff_and_allowed_change_checks():
    a = rand_buf(6)
    b = bytearray(a)
    b[10] ^= 1
    b[300] ^= 1
    b = bytes(b)
    assert diff_offsets(a, b) == (10, 300) and diff_leds(a, b) == (3, 100)
    check_only_allowed_changed(a, b, {10, 300})
    with pytest.raises(VerificationError, match="outside the allowed set"):
        check_only_allowed_changed(a, b, {10})
    with pytest.raises(VerificationError):
        diff_offsets(a, a[:-1])


def test_verify_readback_is_whole_buffer_and_byte_exact():
    a = rand_buf(7)
    assert verify_readback(a, a).ok
    bad = bytearray(a)
    bad[383] ^= 0x01
    r = verify_readback(a, bytes(bad))
    assert not r.ok and r.mismatched_offsets == (383,) and r.mismatched_leds == (127,)
    assert not verify_readback(a, a[:-1]).ok and not verify_readback(a, bytearray(a)).ok
    with pytest.raises(VerificationError):
        verify_readback(a[:-1], a)


def test_settings_unchanged():
    s = bytes(range(64))
    assert settings_unchanged(s, bytes(s)) and not settings_unchanged(s, bytes(64))


# ------------------------------------------------------------------ A: authorization
def test_digests_are_the_pinned_stage_digests():
    assert read_digest() == "744db02f"                                   # READ/VERIFY digest pinned by the Stage scripts
    buf = rand_buf(8)
    assert write_digest(buf) == write_rgb_step(RgbBuffer(buf)).digest
    assert write_digest(buf) != write_digest(rand_buf(9))


def test_grants_require_the_exact_typed_confirmation():
    a = Authorizer(Clock())
    for typed in ("", "READ", "read 744db02f", "READ 744db02e", "SEND 744db02f", None, 5):
        with pytest.raises(AuthorizationError):
            a.grant_read(typed)
    buf = rand_buf(10)
    d = write_digest(buf)
    for typed in ("", f"READ {d}", f"SEND {d[:-1]}0" if d[-1] != "0" else f"SEND {d[:-1]}1", f"SEND {write_digest(rand_buf(11))}", d):
        with pytest.raises(AuthorizationError):
            a.grant_write(typed, buf)
    assert a.outstanding == 0
    assert a.grant_read("  READ 744db02f \n").permission is Permission.READ
    assert a.grant_write(f"SEND {d}", buf).permission is Permission.WRITE
    with pytest.raises(AuthorizationError):
        a.grant_write("SEND 00000000", b"short")


def test_grant_is_single_use():
    a = Authorizer(Clock())
    g = a.grant_read("READ 744db02f")
    a.consume(g, Permission.READ)
    with pytest.raises(AuthorizationError, match="already used"):
        a.consume(g, Permission.READ)


def test_grant_expires():
    clk = Clock()
    a = Authorizer(clk, ttl_s=60)
    g = a.grant_read("READ 744db02f")
    clk.t += 59.9
    a.consume(g, Permission.READ)
    g2 = a.grant_read("READ 744db02f")
    clk.t += 60
    with pytest.raises(AuthorizationError, match="expired"):
        a.consume(g2, Permission.READ)
    with pytest.raises(AuthorizationError):
        a.consume(g2, Permission.READ)                                   # an expired grant is burned as well
    with pytest.raises(ValueError):
        Authorizer(ttl_s=0)


def test_grant_is_bound_to_its_permission():
    a = Authorizer(Clock())
    buf = rand_buf(12)
    g = a.grant_read("READ 744db02f")
    with pytest.raises(AuthorizationError, match="not write"):
        a.consume(g, Permission.WRITE, target_rgb=buf)
    w = a.grant_write(f"SEND {write_digest(buf)}", buf)
    with pytest.raises(AuthorizationError, match="not read"):
        a.consume(w, Permission.READ)
    w2 = a.grant_write(f"SEND {write_digest(buf)}", buf)
    with pytest.raises(AuthorizationError, match="not recover"):
        a.consume(w2, Permission.RECOVER)


def test_write_grant_is_bound_to_the_exact_buffer():
    a = Authorizer(Clock())
    buf, other = rand_buf(13), rand_buf(14)
    g = a.grant_write(f"SEND {write_digest(buf)}", buf)
    with pytest.raises(AuthorizationError, match="digest mismatch"):
        a.consume(g, Permission.WRITE, target_rgb=other)
    with pytest.raises(AuthorizationError):                              # the wrong use burned it: it cannot be retried on the right buffer
        a.consume(g, Permission.WRITE, target_rgb=buf)
    g2 = a.grant_write(f"SEND {write_digest(buf)}", buf)
    with pytest.raises(AuthorizationError, match="exact target buffer"):
        a.consume(g2, Permission.WRITE)
    g3 = a.grant_write(f"SEND {write_digest(buf)}", buf)
    a.consume(g3, Permission.WRITE, target_rgb=buf)


def test_read_grant_refuses_a_buffer():
    a = Authorizer(Clock())
    with pytest.raises(AuthorizationError, match="only a write grant"):
        a.consume(a.grant_read("READ 744db02f"), Permission.READ, target_rgb=rand_buf())


def test_revoke_all_invalidates_outstanding_grants():
    a = Authorizer(Clock())
    g1, g2 = a.grant_read("READ 744db02f"), a.grant_read("READ 744db02f")
    assert a.outstanding == 2
    a.revoke_all()
    assert a.outstanding == 0
    for g in (g1, g2):
        with pytest.raises(AuthorizationError):
            a.consume(g, Permission.READ)
    a.consume(a.grant_read("READ 744db02f"), Permission.READ)            # new grants after a revoke work


def test_grants_cannot_be_constructed_directly_or_forged():
    now = 0.0
    with pytest.raises(AuthorizationError, match="only be issued"):
        Grant(Permission.WRITE, "00000000", 1, now, now + 99, 0)
    with pytest.raises(AuthorizationError):
        Grant(Permission.WRITE, "00000000", 1, now, now + 99, 0, None, object())
    a, b = Authorizer(Clock()), Authorizer(Clock())
    g = a.grant_read("READ 744db02f")
    with pytest.raises(AuthorizationError):
        b.consume(g, Permission.READ)                                    # issued by another authorizer
    clone = copy.copy(g)                                                 # a copy is not the registered object
    with pytest.raises(AuthorizationError):
        a.consume(clone, Permission.READ)
    for junk in (None, "READ", 1, object()):
        with pytest.raises(AuthorizationError):
            a.consume(junk, Permission.READ)


def test_no_recovery_grant_can_be_issued():
    a = Authorizer(Clock())
    assert not any("recover" in n.lower() for n in dir(a) if n.startswith("grant"))
    assert Permission.RECOVER in Permission


def test_only_the_auth_module_creates_grants():
    """Static check: nothing outside src/hardware/auth.py touches the issue key or instantiates Grant (the GUI/app never mint grants)."""
    offenders = []
    for path in list((ROOT / "src").rglob("*.py")) + list((ROOT / "gui").rglob("*.py")):
        if path in (ROOT / "src" / "hardware" / "auth.py", ROOT / "src" / "hardware" / "__init__.py"):
            continue                                  # __init__ only re-exports the TYPE name for annotations
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in ("_ISSUE_KEY", "Grant"):
                offenders.append(f"{path.name}:{node.lineno}")
            if isinstance(node, ast.Attribute) and node.attr in ("_ISSUE_KEY", "_issue"):
                offenders.append(f"{path.name}:{node.lineno}")
            if isinstance(node, ast.ImportFrom) and any(a.name in ("_ISSUE_KEY", "Grant") for a in node.names):
                offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == [], offenders
