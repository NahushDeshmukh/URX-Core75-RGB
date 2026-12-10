"""H2: Urx75Device (protocol adapter) on the SIMULATED transport only. No `hid`, no enumeration, no packets leave the process.

Three facts are kept apart throughout: ACKNOWLEDGED (the packets were answered), SUCCESSFUL WRITE OPERATION (the adapter returned a
receipt) and VERIFIED (the manager's fresh read-back equals the target byte for byte). Only the last may be called verified.
"""
import ast
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

import src.hardware.urx75 as urx75_module
from src.controller import build_modified, commit_step, read_state_step, write_rgb_step
from src.engine import Frame
from src.hardware import (SIM_DEFAULT_MAX_PACKETS, ALLOWED_TRANSPORT_TYPES, PHYSICAL_TRANSPORT_APPROVED, AuthorizationError, Authorizer,
                          BadAcknowledgement, ConnectionState, DeviceFinder, DeviceManager, FakeKeyboard, FaultKind, FaultPlan,
                          HardwareError, InsufficientPacketBudget, PacketCapReached, PartialWriteError, SimTransport, TransportDisconnected, TransportNotApproved,
                          TransportTimeout, Urx75Device, WriteOutcome, WriteReceipt, URX75_INFO)
from src.key_mapping import lookup
from src.protocol import (CMD_BEGIN, CMD_END, CMD_READ_RGB, CMD_READ_SETTINGS, CMD_WRITE_RGB, CMD_WRITE_SETTINGS, ProtocolError,
                          RGB_LAYOUT, RGB_LEN, chunk_packet, control_packet, read_packets, rgb_payload, settings_payload,
                          validate_response, write_rgb_packets)
from src.rgb_buffer import RgbBuffer

ROOT = Path(__file__).resolve().parent.parent
S = ConnectionState
STAGE0_BACKUP = ROOT / "backups" / "rgb_backup_20261205_090749.json"
STAGE0_SHA256 = "2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f"
STAGE1_WRITE_DIGEST, STAGE2_WRITE_DIGEST, READ_DIGEST = "7deefd99", "f7bd2ace", "744db02f"
READ_SEQ = [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]
WRITE_SEQ = [0x10, 0x14, 0x14] + [0x23] * 7 + [0x11]


def digest(packets) -> str:
    return hashlib.sha256(b"".join(packets)).hexdigest()[:8]


def load_stage0():
    raw = STAGE0_BACKUP.read_bytes()                      # 'rb' only; the backup is immutable
    assert hashlib.sha256(raw).hexdigest() == STAGE0_SHA256
    d = json.loads(raw.decode("utf-8"))
    return RgbBuffer(bytes.fromhex(d["rgb_hex"])), bytes.fromhex(d["settings_hex"])


STAGE0, SETTINGS0 = load_stage0()
A_LED, S_LED, ESC_LED = lookup("A").led, lookup("S").led, lookup("Esc").led
STAGE1_TARGET = build_modified(STAGE0, A_LED, (0x00, 0xFF, 0xAA))                 # A -> #00FFAA
STAGE2_TARGET = build_modified(STAGE1_TARGET, S_LED, (0xFF, 0xFF, 0x00))          # S -> #FFFF00, A kept


def rig(rgb=None, settings=None, plan=None, cap=SIM_DEFAULT_MAX_PACKETS):
    kb = FakeKeyboard(STAGE0.data if rgb is None else rgb, SETTINGS0 if settings is None else settings)
    plan = plan if plan is not None else FaultPlan()
    tp = SimTransport(kb, plan, cap)
    return kb, plan, tp, Urx75Device(tp)


def cmds(packets):
    return [p[1] for p in packets]


# ================================================================== 1. exact packet sequences and digests
def test_read_sends_exactly_the_validated_read_group():
    kb, plan, tp, dev = rig()
    snap = dev.read_state()
    assert cmds(tp.sent) == READ_SEQ
    assert tp.sent == read_state_step().packets
    assert tp.sent[1:3] == read_packets(CMD_READ_SETTINGS) and tp.sent[3:10] == read_packets(CMD_READ_RGB)
    assert digest(tp.sent) == READ_DIGEST and len(tp.sent) == 11
    assert snap.rgb == STAGE0.data and snap.settings == SETTINGS0


def test_write_sends_exactly_the_validated_write_group():
    kb, plan, tp, dev = rig()
    dev.read_state()
    n = len(tp.sent)
    receipt = dev.write_rgb(STAGE1_TARGET.data)
    group = tp.sent[n:]
    assert cmds(group) == WRITE_SEQ and len(group) == 11
    assert group == write_rgb_step(STAGE1_TARGET).packets
    assert group[3:10] == write_rgb_packets(STAGE1_TARGET.data)
    assert receipt == WriteReceipt(True, 7, receipt.detail) and kb.rgb_bytes == STAGE1_TARGET.data


def test_stage1_and_stage2_write_digests_are_reproduced_exactly():
    # Stage 1: baseline (the immutable Stage 0 backup) -> A #00FFAA.  Stage 2: Stage 1 result -> S #FFFF00 with A kept.
    for base, target, want in ((STAGE0, STAGE1_TARGET, STAGE1_WRITE_DIGEST), (STAGE1_TARGET, STAGE2_TARGET, STAGE2_WRITE_DIGEST)):
        kb, plan, tp, dev = rig(rgb=base.data)
        dev.read_state()
        n = len(tp.sent)
        dev.write_rgb(target.data)
        assert digest(tp.sent[n:]) == want == write_rgb_step(target).digest
        assert digest(tp.sent[:n]) == READ_DIGEST
    assert STAGE2_TARGET.data[A_LED * 3: A_LED * 3 + 3] == bytes((0x00, 0xFF, 0xAA))
    assert STAGE1_TARGET.changed_leds(STAGE2_TARGET) == [S_LED]


def test_aa23_chunk_offsets_and_lengths():
    kb, plan, tp, dev = rig()
    dev.read_state()
    dev.write_rgb(STAGE1_TARGET.data)
    aa23 = [p for p in tp.sent if p[1] == CMD_WRITE_RGB]
    got = [(int.from_bytes(p[2:4], "little"), int.from_bytes(p[4:6], "little")) for p in aa23]
    assert got == RGB_LAYOUT == [(0, 56), (56, 56), (112, 56), (168, 56), (224, 56), (280, 56), (336, 48)]
    assert sum(n for _, n in got) == RGB_LEN == 384
    assert rgb_payload(aa23) == STAGE1_TARGET.data
    assert all(p[6:8] == b"\x00\x00" and len(p) == 64 for p in aa23)


def test_read_and_write_never_send_aa15_or_anything_off_the_allow_list():
    kb, plan, tp, dev = rig()
    dev.read_state()
    dev.write_rgb(STAGE1_TARGET.data)
    dev.read_state()
    assert set(cmds(tp.sent)) == {0x10, 0x11, 0x14, 0x22, 0x23}
    assert 0x15 not in cmds(tp.sent) and 0x15 not in kb.ops


# ================================================================== 2. response validation and reconstruction
def test_readback_reconstruction_is_byte_exact_for_any_buffer():
    for buf in (bytes(range(256)) + bytes(range(128)), bytes(RGB_LEN), b"\xfe" * RGB_LEN):
        kb, plan, tp, dev = rig(rgb=buf)
        snap = dev.read_state()
        assert snap.rgb == buf and type(snap.rgb) is bytes and snap.rgb_sha256 == hashlib.sha256(buf).hexdigest()
    sett = bytes((i * 3 + 1) % 256 for i in range(64))
    kb, plan, tp, dev = rig(settings=sett)
    assert dev.read_state().settings == sett


def _tamper(tp, fn):
    """Patch the instance (its type stays SimTransport, so the whitelist is unaffected): alter the reply of one exchange."""
    real = tp.exchange
    count = {"n": 0}

    def exchange(pkt):
        resp = real(pkt)
        count["n"] += 1
        return fn(count["n"], pkt, resp)
    tp.exchange = exchange


@pytest.mark.parametrize("label,fn", [
    ("wrong header", lambda n, p, r: (b"\xAB" + r[1:]) if n == 4 else r),
    ("byte 7 not 0x55", lambda n, p, r: (r[:7] + b"\x00" + r[8:]) if n == 5 else r),
    ("short reply", lambda n, p, r: r[:60] if n == 2 else r),
    ("control reply with payload", lambda n, p, r: (r[:8] + b"\x01" + r[9:]) if n == 1 else r),
    ("last reply bad", lambda n, p, r: (r[:7] + b"\x77" + r[8:]) if n == 11 else r),
])
def test_read_rejects_invalid_replies(label, fn):
    kb, plan, tp, dev = rig()
    _tamper(tp, fn)
    with pytest.raises(BadAcknowledgement):
        dev.read_state()
    assert len(tp.sent) <= 11


def test_write_reply_must_echo_its_payload():
    kb, plan, tp, dev = rig()
    dev.read_state()
    _tamper(tp, lambda n, p, r: (r[:8] + b"\x00" + r[9:]) if p[1] == CMD_WRITE_RGB and p[2] == 112 else r)
    with pytest.raises(PartialWriteError) as ei:
        dev.write_rgb(STAGE1_TARGET.data)
    assert isinstance(ei.value.__cause__, BadAcknowledgement) and ei.value.chunks_applied == 2


def test_validate_response_is_the_existing_validator():
    kb, plan, tp, dev = rig()
    dev.read_state()
    for req, resp in zip(tp.sent[:3], [tp.exchange(p) for p in tp.sent[:3]]):     # replies are what the existing validator accepts
        validate_response(req, resp)


# ================================================================== 3. settings-block validation
def test_write_refused_without_a_complete_prior_read_and_sends_nothing():
    kb, plan, tp, dev = rig()
    with pytest.raises(HardwareError, match="no complete read"):
        dev.write_rgb(STAGE1_TARGET.data)
    assert tp.sent == [] and not kb.touched
    plan.add(FaultKind.TIMEOUT, "AA22", nth=2)
    with pytest.raises(TransportTimeout):
        dev.read_state()
    n = len(tp.sent)
    with pytest.raises(HardwareError, match="no complete read"):                  # a failed read leaves no stale reference
        dev.write_rgb(STAGE1_TARGET.data)
    assert len(tp.sent) == n


def test_settings_change_between_read_and_write_stops_before_any_aa23():
    kb, plan, tp, dev = rig()
    dev.read_state()
    kb.settings[5] ^= 0xFF
    n = len(tp.sent)
    with pytest.raises(HardwareError, match="settings block changed"):
        dev.write_rgb(STAGE1_TARGET.data)
    assert cmds(tp.sent[n:]) == [0x10, 0x14, 0x14] and CMD_WRITE_RGB not in cmds(tp.sent[n:])
    assert kb.rgb_bytes == STAGE0.data and kb.chunks_applied == 0


def test_bad_buffers_are_refused_before_anything_is_sent():
    kb, plan, tp, dev = rig()
    dev.read_state()
    n = len(tp.sent)
    for bad in (b"", bytes(383), bytes(385), "x" * 384, None):
        with pytest.raises((ProtocolError, TypeError)):
            dev.write_rgb(bad)
    assert len(tp.sent) == n


# ================================================================== 4. read faults: no retry
@pytest.mark.parametrize("kind,exc", [(FaultKind.TIMEOUT, TransportTimeout), (FaultKind.DISCONNECT, TransportDisconnected),
                                      (FaultKind.BAD_ACK, BadAcknowledgement)])
def test_read_faults_raise_without_retry(kind, exc):
    kb, plan, tp, dev = rig(plan=FaultPlan().add(kind, "AA22", nth=3))
    with pytest.raises(exc):
        dev.read_state()
    assert plan.count("AA22") == 3 and len(tp.sent) == 6          # AA10, AA14 x2, AA22 x3: stopped at the failure, nothing re-sent
    assert kb.chunks_applied == 0 and kb.write_attempts == 0


def test_timeout_on_the_very_first_packet():
    kb, plan, tp, dev = rig(plan=FaultPlan().add(FaultKind.TIMEOUT, "AA10", nth=1))
    with pytest.raises(TransportTimeout):
        dev.read_state()
    assert len(tp.sent) == 1


# ================================================================== 5. write failures: D1 (PartialWriteError after the first AA 23)
@pytest.mark.parametrize("kind", [FaultKind.TIMEOUT, FaultKind.DISCONNECT, FaultKind.BAD_ACK, FaultKind.PARTIAL_WRITE])
@pytest.mark.parametrize("nth", [1, 4, 7])
def test_any_failure_from_the_first_aa23_on_is_a_partial_write(kind, nth):
    kb, plan, tp, dev = rig(plan=FaultPlan().add(kind, "AA23", nth=nth))
    dev.read_state()
    n = len(tp.sent)
    with pytest.raises(PartialWriteError) as ei:
        dev.write_rgb(STAGE1_TARGET.data)
    assert ei.value.chunks_applied == nth - 1
    assert plan.count("AA23") == nth and cmds(tp.sent[n:]).count(0x23) == nth      # stopped at the failure: NO resend, NO retry
    assert 0x11 not in cmds(tp.sent[n:])
    assert "PARTIAL" in str(ei.value)


def test_failure_on_the_closing_aa11_after_all_chunks_is_still_a_partial_write():
    kb, plan, tp, dev = rig(plan=FaultPlan().add(FaultKind.TIMEOUT, "AA11", nth=2))        # nth 1 = the read group's AA 11
    dev.read_state()
    with pytest.raises(PartialWriteError) as ei:
        dev.write_rgb(STAGE1_TARGET.data)
    assert ei.value.chunks_applied == 7 and kb.rgb_bytes == STAGE1_TARGET.data      # probably applied, but not acknowledged as a whole


def test_failure_before_the_first_aa23_is_not_a_partial_write_and_applies_nothing():
    for op, nth in (("AA10", 2), ("AA14", 3), ("AA14", 4)):                        # the write group's own AA 10 / AA 14 x2
        kb, plan, tp, dev = rig(plan=FaultPlan().add(FaultKind.TIMEOUT, op, nth=nth))
        dev.read_state()
        with pytest.raises(TransportTimeout) as ei:
            dev.write_rgb(STAGE1_TARGET.data)
        assert not isinstance(ei.value, PartialWriteError)
        assert CMD_WRITE_RGB not in cmds(tp.sent) and kb.chunks_applied == 0 and kb.rgb_bytes == STAGE0.data


def test_partial_write_leaves_a_real_mixture_and_the_device_refuses_everything_after():
    kb, plan, tp, dev = rig(plan=FaultPlan().add(FaultKind.DISCONNECT, "AA23", nth=4))
    dev.read_state()
    inverted = bytes(b ^ 0x5A for b in STAGE0.data)
    with pytest.raises(PartialWriteError):
        dev.write_rgb(inverted)
    now = kb.rgb_bytes                                                            # 3 chunks (0..167) new, the rest still old
    assert now != STAGE0.data and now != inverted and now[:168] == inverted[:168] and now[168:] == STAGE0.data[168:]
    n = len(tp.sent)
    kb.plug()
    with pytest.raises(HardwareError, match="unusable"):
        dev.read_state()
    with pytest.raises(HardwareError, match="unusable"):
        dev.write_rgb(STAGE1_TARGET.data)
    assert len(tp.sent) == n                                                      # no retry, no recovery, nothing sent


def test_timeout_that_applied_the_chunk_is_still_reported_as_possibly_partial():
    kb, plan, tp, dev = rig(plan=FaultPlan().add(FaultKind.TIMEOUT, "AA23", nth=3, applied=True))     # chunk 3 (offset 112) holds A
    dev.read_state()
    with pytest.raises(PartialWriteError) as ei:
        dev.write_rgb(STAGE1_TARGET.data)
    assert ei.value.chunks_applied == 2                                           # only 2 chunks were ACKNOWLEDGED ...
    assert kb.rgb_bytes != STAGE0.data                                            # ... yet the device DID apply the third: why D1 is conservative


def test_partial_bytes_inside_a_chunk():
    kb, plan, tp, dev = rig(plan=FaultPlan().add(FaultKind.PARTIAL_WRITE, "AA23", nth=2, bytes=10))
    dev.read_state()
    with pytest.raises(PartialWriteError):
        dev.write_rgb(bytes(b ^ 0x5A for b in STAGE0.data))
    assert kb.chunks_applied == 1 and kb.rgb_bytes[56:66] != STAGE0.data[56:66] and kb.rgb_bytes[66:112] == STAGE0.data[66:112]


def test_adapter_never_starts_a_write_the_session_cannot_finish():
    """H4.1 defence in depth: with fewer packets left than the write group needs, NOTHING is sent (no AA 10, no AA 23) and the device stays
    usable. This is what turns a too-small budget into 'not sent' instead of a partial write."""
    kb, plan, tp, dev = rig(cap=11 + 5)                    # read (11) + only 5 packets left; the write group needs 11
    dev.read_state()
    assert dev.packets_remaining == 5
    with pytest.raises(InsufficientPacketBudget):
        dev.write_rgb(STAGE1_TARGET.data)
    assert len(tp.sent) == 11 and CMD_WRITE_RGB not in cmds(tp.sent) and kb.chunks_applied == 0 and kb.rgb_bytes == STAGE0.data
    with pytest.raises(PacketCapReached):                                        # not poisoned ('unusable'): it was refused, not interrupted
        dev.read_state()


def test_a_cap_that_appears_inside_a_write_is_still_a_partial_write():
    """If the transport's limit shrinks AFTER the write started (the pre-check passed), D1 still applies: any failure after the first AA 23
    is a PartialWriteError."""
    kb, plan, tp, dev = rig(cap=40)
    dev.read_state()
    orig, n23 = tp.exchange, [0]

    def squeeze(pkt):
        if pkt[1] == CMD_WRITE_RGB:
            n23[0] += 1
            if n23[0] == 3:
                tp.max_packets = len(tp.sent)                                    # the cap is hit exactly here
        return orig(pkt)
    tp.exchange = squeeze
    with pytest.raises(PartialWriteError) as ei:
        dev.write_rgb(STAGE1_TARGET.data)
    assert isinstance(ei.value.__cause__, PacketCapReached) and ei.value.chunks_applied == 2 and CMD_WRITE_RGB in cmds(tp.sent)
    with pytest.raises(HardwareError, match="unusable"):
        dev.read_state()


# ================================================================== 6. acknowledged != applied != verified
def test_acknowledged_but_not_applied_returns_a_receipt_that_proves_nothing():
    kb, plan, tp, dev = rig(plan=FaultPlan().add(FaultKind.ACK_WITHOUT_APPLY, "AA23", nth=3))
    dev.read_state()
    receipt = dev.write_rgb(STAGE1_TARGET.data)
    assert receipt.acknowledged and receipt.chunks_acknowledged == 7
    assert not hasattr(receipt, "verified")
    assert dev.read_state().rgb != STAGE1_TARGET.data                              # the fresh read shows the truth


# ================================================================== 7. AA 15 and unsupported commands
def test_adapter_refuses_aa15_and_unsupported_commands_before_the_transport():
    kb, plan, tp, dev = rig()
    commit = commit_step(bytes(64)).packets
    assert commit[1][1] == CMD_WRITE_SETTINGS
    for pkt in (commit[1], chunk_packet(0x15, 0, bytes(56)), bytes([0xAA, 0x3C]) + bytes(62), bytes([0xAA, 0x32]) + bytes(62),
                bytes([0xAB, 0x10]) + bytes(62), control_packet(CMD_BEGIN)[:63]):
        with pytest.raises(ProtocolError):
            dev._exchange(pkt)
    assert tp.sent == [] and not kb.touched


def test_adapter_source_cannot_name_aa15():
    src = Path(urx75_module.__file__).read_text(encoding="utf-8")
    code = "\n".join(line.split("#")[0] for line in src.splitlines())
    for word in ("CMD_WRITE_SETTINGS", "commit_step", "settings_commit_packets", "ALLOWED_WITH_COMMIT", "0x15"):
        assert word not in code


# ================================================================== 8. transport whitelist (hardware isolation)
class DummyHid:
    """Stands in for the `hid` module: any use at all is recorded."""
    def __init__(self):
        self.calls = []

    def enumerate(self, *a, **k):
        self.calls.append("enumerate")
        return []

    def device(self):
        self.calls.append("device")
        raise AssertionError("a physical device handle must never be created")


def test_real_transport_is_rejected_at_construction_without_touching_it():
    from src.hid_device import Mi01Transport
    dummy = DummyHid()
    real = Mi01Transport(hid_module=dummy)
    with pytest.raises(TransportNotApproved):
        Urx75Device(real)
    assert dummy.calls == [] and real._dev is None and real.sent == real.log.__len__() == 0


def test_only_the_simulated_transport_is_whitelisted():
    assert ALLOWED_TRANSPORT_TYPES == (SimTransport,)
    assert PHYSICAL_TRANSPORT_APPROVED is False and urx75_module.PHYSICAL_TRANSPORT_APPROVED is False

    class Sub(SimTransport):
        pass

    class Duck:
        def exchange(self, packet):
            raise AssertionError("must never be called")

        def close(self):
            pass

    kb = FakeKeyboard(STAGE0.data, SETTINGS0)
    for bad in (Sub(kb), Duck(), None, object(), "transport"):
        with pytest.raises(TransportNotApproved):
            Urx75Device(bad)
    assert Urx75Device(SimTransport(kb)).info == URX75_INFO and not kb.touched


def test_construction_sends_nothing():
    kb, plan, tp, dev = rig()
    assert tp.sent == [] and not kb.touched and plan.count("AA10") == 0


def test_flipping_the_flag_does_not_whitelist_a_physical_transport(monkeypatch):
    from src.hid_device import Mi01Transport
    monkeypatch.setattr(urx75_module, "PHYSICAL_TRANSPORT_APPROVED", True)
    with pytest.raises(TransportNotApproved):                                      # H2 refuses everything while the flag is set
        Urx75Device(Mi01Transport(hid_module=DummyHid()))
    with pytest.raises(TransportNotApproved):
        Urx75Device(SimTransport(FakeKeyboard()))


# ================================================================== 9. import isolation, run in clean interpreters
BANNED = {"hid", "hid_device", "hid_enumerate", "recovery", "dry_run", "live_stage0", "live_stage1", "live_stage2", "gui", "PySide6",
          "threading", "atexit", "signal", "asyncio", "subprocess", "multiprocessing"}


def components(path: Path) -> set:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.update(a.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            out.update((node.module or "").split("."))
            out.update(a.name for a in node.names)
    return out


def test_urx75_module_imports_no_physical_transport_or_live_code():
    assert not components(Path(urx75_module.__file__)) & BANNED


def run_clean(body: str) -> str:
    code = ("import sys; sys.path.insert(0, %r)\n"
            "class Poison:\n"
            "    def __getattr__(self, n): raise AssertionError('hid touched: ' + n)\n"
            "sys.modules['hid'] = Poison()\n" % str(ROOT)) + body
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_import_and_full_simulated_use_never_touch_hid_enumeration_or_a_device_handle():
    body = (
        "import src.hardware as h\n"
        "kb = h.FakeKeyboard(); tp = h.SimTransport(kb); dev = h.Urx75Device(tp)\n"
        "dev.read_state(); dev.write_rgb(bytes(reversed(kb.rgb_bytes))); dev.read_state(); dev.close()\n"
        "bad = [m for m in ('src.hid_device','src.hid_enumerate','src.recovery','src.live_stage0','src.live_stage1','src.live_stage2',"
        "'src.dry_run','gui','PySide6','threading') if m in sys.modules]\n"
        "assert not bad, bad\n"
        "assert isinstance(sys.modules['hid'], Poison)\n"
        "print('ok')\n")
    assert run_clean(body) == "ok"


def test_application_modules_do_not_import_the_adapter_or_hardware():
    for base in ("gui", "analysis"):
        for path in (ROOT / base).rglob("*.py"):
            if path.relative_to(ROOT).as_posix() == "gui/device_panel.py":
                continue                                                           # H3: the one intended, lazily loaded consumer (via the workflow)
            assert "urx75" not in components(path) and "hardware" not in components(path), path
    for base in ("engine", "app", "models", "storage", "devices"):
        for path in (ROOT / "src" / base).rglob("*.py"):
            assert "hardware" not in components(path), path
    for name in ("recovery", "live_stage0", "live_stage1", "live_stage2", "hid_device", "protocol", "controller"):
        assert "hardware" not in components(ROOT / "src" / f"{name}.py"), name


# ================================================================== 10. simulated packet cap
def test_sim_transport_enforces_its_cap_and_does_not_count_the_refused_packet():
    kb = FakeKeyboard(STAGE0.data, SETTINGS0)
    tp = SimTransport(kb, max_packets=3)
    pk = read_state_step().packets
    for p in pk[:3]:
        tp.exchange(p)
    with pytest.raises(PacketCapReached):
        tp.exchange(pk[3])
    assert len(tp.sent) == 3 and len(kb.ops) == 3
    with pytest.raises(PacketCapReached):
        tp.exchange(pk[3])


def test_cap_defaults_to_the_real_transports_cap_and_is_validated():
    from src.hid_device import MAX_PACKETS_PER_SESSION
    assert SIM_DEFAULT_MAX_PACKETS == MAX_PACKETS_PER_SESSION == 40
    assert SimTransport(FakeKeyboard()).max_packets == 40
    for bad in (0, -1, True, 1.5, "40", None):
        with pytest.raises(ValueError):
            SimTransport(FakeKeyboard(), max_packets=bad)


def test_cap_is_checked_before_packet_validation_like_the_real_transport():
    tp = SimTransport(FakeKeyboard(), max_packets=1)
    tp.exchange(control_packet(CMD_BEGIN))
    with pytest.raises(PacketCapReached):
        tp.exchange(b"garbage")                                                    # the cap answers first, as in Mi01Transport.exchange


# ================================================================== 11. DeviceManager + Urx75Device on the simulator
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Urx75SimFinder(DeviceFinder):
    """Test-local finder: opens an Urx75Device over a NEW SimTransport per open() call (= per operation session, H4.1). The transport's
    cap is the session `budget` the manager asked for, further limited by `cap` (a simulated transport that grants less than asked)."""

    def __init__(self, kb, plan, cap):
        self.kb, self.plan, self.cap = kb, plan, cap
        self.transports, self.budgets, self.find_calls, self.open_calls = [], [], 0, 0

    def find(self):
        self.find_calls += 1
        return [URX75_INFO]

    def open(self, info, *, budget):
        self.open_calls += 1
        self.budgets.append(budget)
        tp = SimTransport(self.kb, self.plan, min(budget, self.cap))
        self.transports.append(tp)
        return Urx75Device(tp)


# Esc, A and S are the first-apply eligible keys; the frame must state all three (the translator copies exactly those LEDs).
def frame_for(target: RgbBuffer) -> Frame:
    return Frame.black(128).with_colors({led: target.color(led) for led in (ESC_LED, A_LED, S_LED)})


class Mgr:
    def __init__(self, cap=100, plan=None, rgb=None):
        self.kb = FakeKeyboard(STAGE0.data if rgb is None else rgb, SETTINGS0)
        self.plan_faults = plan if plan is not None else FaultPlan()
        self.finder = Urx75SimFinder(self.kb, self.plan_faults, cap)
        self.auth = Authorizer(Clock())
        self.backups = []
        self.mgr = DeviceManager(self.finder, self.auth, backup_sink=lambda snap: self.backups.append(snap) or f"b{len(self.backups)}")

    @property
    def sent(self):
        """Every packet that reached the simulated keyboard, in order, across all operation sessions."""
        return [p for t in self.finder.transports for p in t.sent]

    def rg(self):
        return self.auth.grant_read(f"READ {READ_DIGEST}")

    def prepare(self, target=STAGE1_TARGET):
        self.mgr.detect()
        return self.mgr.prepare_apply(frame_for(target), self.rg())

    def execute(self, p, wg="issue", fresh=True, verify=True):
        wg = self.auth.grant_write(f"SEND {p.digest}", p.target_rgb) if isinstance(wg, str) else wg
        return self.mgr.execute_apply(p, wg, fresh_read_grant=self.rg() if fresh is True else fresh,
                                      verify_read_grant=self.rg() if verify is True else verify)


def test_full_apply_is_44_packets_in_two_operation_sessions_and_is_verified():
    m = Mgr()
    p = m.prepare()
    assert p.digest == STAGE1_WRITE_DIGEST and p.written_leds == (A_LED,)
    res = m.execute(p)
    sent = m.sent
    assert len(sent) == 44 and [len(t.sent) for t in m.finder.transports] == [11, 33]          # Review (11), then Apply (33)
    assert m.finder.budgets == [11, 33] and all(t.closed for t in m.finder.transports)         # explicit budgets; every session closed
    groups = [sent[i:i + 11] for i in range(0, 44, 11)]
    assert [digest(g) for g in groups] == [READ_DIGEST, READ_DIGEST, STAGE1_WRITE_DIGEST, READ_DIGEST]
    assert res.outcome is WriteOutcome.VERIFIED and res.verified and res.acknowledged
    assert m.kb.rgb_bytes == STAGE1_TARGET.data and m.mgr.verified_rgb == STAGE1_TARGET.data and m.mgr.state is S.SYNCED


def test_the_real_default_40_cap_does_not_block_an_apply_any_more():
    """Each session needs at most 33 packets, so even a transport limited to today's 40 completes and VERIFIES the apply."""
    m = Mgr(cap=SIM_DEFAULT_MAX_PACKETS)
    res = m.execute(m.prepare())
    assert res.outcome is WriteOutcome.VERIFIED and res.verified and m.mgr.state is S.SYNCED
    assert max(len(t.sent) for t in m.finder.transports) == 33 <= SIM_DEFAULT_MAX_PACKETS
    assert m.kb.rgb_bytes == STAGE1_TARGET.data


@pytest.mark.parametrize("cap,left", [(32, 21), (30, 19), (22, 11), (11, 0)])
def test_a_session_that_cannot_carry_write_and_verification_is_refused_before_any_aa23(cap, left):
    """Pre-flight gate: the freshness read succeeds (read-only), then, with fewer than 22 packets left, NOTHING of the write is sent."""
    m = Mgr(cap=cap)
    p = m.prepare()
    res = m.execute(p)
    assert res.outcome is WriteOutcome.NOT_SENT and not res.acknowledged and not res.verified and res.receipt is None
    assert f"has {left} packets left" in res.message and "need 22" in res.message
    assert m.mgr.state is S.SYNCED and m.mgr.state is not S.UNKNOWN              # the freshness read proved the keyboard still holds the base
    assert CMD_WRITE_RGB not in cmds(m.sent) and len(m.finder.transports[-1].sent) == 11      # only the freshness read; not even the write's AA 10
    assert len(m.sent) == 22 and m.kb.chunks_applied == 0 and m.kb.write_attempts == 0 and m.kb.rgb_bytes == STAGE0.data
    assert m.mgr.snapshot is not None and m.mgr.snapshot.rgb == STAGE0.data and m.mgr.verified_rgb is None
    assert m.auth.outstanding == 0 and all(t.closed for t in m.finder.transports)
    assert m.finder.open_calls == 2                                               # no retry, no second apply session


def test_a_failure_before_the_gate_is_unknown_but_still_sends_no_aa23():
    m = Mgr(plan=FaultPlan().add(FaultKind.TIMEOUT, "AA22", nth=10))             # the freshness read itself dies inside its AA 22 run
    p = m.prepare()
    res = m.execute(p)
    assert res.outcome is WriteOutcome.NOT_SENT and m.mgr.state is S.UNKNOWN and CMD_WRITE_RGB not in cmds(m.sent)
    assert m.kb.chunks_applied == 0


def test_every_operation_opens_a_fresh_session_so_a_second_apply_flow_just_works():
    """The old design spent one shared 44-packet session; now a second Review after an apply opens a new 11-packet session."""
    m = Mgr()
    assert m.execute(m.prepare()).verified
    again = m.mgr.prepare_apply(frame_for(STAGE2_TARGET), m.rg())
    assert [len(t.sent) for t in m.finder.transports] == [11, 33, 11] and m.finder.budgets == [11, 33, 11]
    assert again.base_sha256 == hashlib.sha256(STAGE1_TARGET.data).hexdigest() and m.mgr.state is S.SYNCED
    assert m.mgr.snapshot.rgb == STAGE1_TARGET.data                              # the snapshot comes from the NEW read, not the old session


def test_acknowledged_but_not_applied_is_verification_failed_through_the_manager():
    m = Mgr(plan=FaultPlan().add(FaultKind.ACK_WITHOUT_APPLY, "AA23", nth=3))
    res = m.execute(m.prepare())
    assert res.acknowledged and res.outcome is WriteOutcome.VERIFICATION_FAILED and not res.verified
    assert res.mismatched_offsets and m.mgr.verified_rgb is None and m.mgr.state is S.UNKNOWN
    assert m.kb.rgb_bytes != STAGE1_TARGET.data


def _partial(kind, nth=3, **params):
    m = Mgr(plan=FaultPlan().add(kind, "AA23", nth=nth, **params))
    p = m.prepare()
    held = [m.rg(), m.rg()]                                      # outstanding grants that the failure must revoke
    held_write = m.auth.grant_write(f"SEND {p.digest}", p.target_rgb)
    assert m.auth.outstanding == 3
    res = m.execute(p)
    return m, p, res


def _assert_partial_common(m, res, aa23_sent):
    assert res.outcome is WriteOutcome.ABORTED and not res.acknowledged and not res.verified and res.receipt is None
    assert "PARTIAL STATE POSSIBLE" in res.message and res.state is m.mgr.state
    assert m.mgr.state is not S.SYNCED and m.mgr.snapshot is None and m.mgr.verified_rgb is None
    assert m.plan_faults.count("AA23") == aa23_sent == cmds(m.sent).count(CMD_WRITE_RGB)       # nothing resent, no retry
    assert m.sent[-1][1] == CMD_WRITE_RGB and len(m.sent) == 22 + 3 + aa23_sent           # 2 reads + AA10/AA14x2 + chunks, then stop
    assert m.auth.outstanding == 0                                                              # every outstanding grant revoked


@pytest.mark.parametrize("nth", [1, 3, 7])
def test_timeout_after_the_first_aa23_is_unknown_not_disconnected(nth):
    m, p, res = _partial(FaultKind.TIMEOUT, nth)
    assert m.mgr.state is S.UNKNOWN and m.mgr.state is not S.DISCONNECTED
    _assert_partial_common(m, res, nth)


@pytest.mark.parametrize("nth", [1, 3, 7])
def test_bad_acknowledgement_after_an_aa23_is_unknown_not_disconnected(nth):
    m, p, res = _partial(FaultKind.BAD_ACK, nth, applied=True)
    assert m.mgr.state is S.UNKNOWN and m.mgr.state is not S.DISCONNECTED
    _assert_partial_common(m, res, nth)


def test_failure_on_the_closing_aa11_is_unknown_with_the_partial_warning():
    m = Mgr(plan=FaultPlan().add(FaultKind.TIMEOUT, "AA11", nth=3))          # AA 11 of: read, fresh read, then the write group
    res = m.execute(m.prepare())
    assert m.mgr.state is S.UNKNOWN and "PARTIAL STATE POSSIBLE" in res.message and not res.verified and m.mgr.snapshot is None
    assert len(m.sent) == 22 + 11 and m.auth.outstanding == 0


@pytest.mark.parametrize("kind,params", [(FaultKind.DISCONNECT, {}), (FaultKind.PARTIAL_WRITE, {"bytes": 10})])
def test_confirmed_disconnect_after_an_aa23_is_disconnected(kind, params):
    m, p, res = _partial(kind, 3, **params)
    assert m.mgr.state is S.DISCONNECTED and m.mgr.state is not S.UNKNOWN
    _assert_partial_common(m, res, 3)
    assert m.kb.connected is False


def test_unknown_after_partial_write_needs_a_fresh_authorized_read_before_another_apply():
    m, p, res = _partial(FaultKind.TIMEOUT, 3, applied=True)     # chunk 3 (holds A) applied, never acknowledged
    sent = len(m.sent)
    with pytest.raises(HardwareError):                                       # the failed plan can never be executed
        m.execute(p)
    with pytest.raises(AuthorizationError):                                  # a read still needs its own grant
        m.mgr.read_state(None)
    with pytest.raises(AuthorizationError):
        m.mgr.prepare_apply(frame_for(STAGE1_TARGET), None)
    assert len(m.sent) == sent and m.finder.open_calls == 2               # nothing was sent, nothing reopened (Review + Apply sessions only)
    snap = m.mgr.read_state(m.rg())                                          # explicit, authorized, fresh read (new session)
    assert m.finder.open_calls == 3 and len(m.finder.transports[-1].sent) == 11 and m.finder.budgets[-1] == 11
    assert snap.rgb == m.kb.rgb_bytes != STAGE0.data and m.mgr.state is S.SYNCED
    assert not m.mgr.verified_rgb                                            # a read proves the state, never that the write was verified
    again = m.mgr.prepare_apply(frame_for(STAGE1_TARGET), m.rg())            # only now can a new apply be planned (from the fresh read)
    assert again.base_sha256 == hashlib.sha256(m.kb.rgb_bytes).hexdigest()
    assert cmds(m.sent).count(CMD_WRITE_RGB) == 3                         # still only the original 3 chunks were ever sent


def test_disconnected_after_partial_write_needs_detect_and_a_fresh_authorized_read():
    m, p, res = _partial(FaultKind.DISCONNECT, 3)
    sent = len(m.sent)
    with pytest.raises(HardwareError, match="detect"):
        m.mgr.read_state(m.rg())
    with pytest.raises(HardwareError):
        m.execute(p)
    assert len(m.sent) == sent
    m.kb.plug()
    assert m.mgr.detect() is S.DETECTED and len(m.sent) == sent and m.finder.open_calls == 2      # detect is passive
    with pytest.raises(AuthorizationError):
        m.mgr.read_state(None)
    m.mgr.read_state(m.rg())
    assert m.mgr.state is S.SYNCED and m.finder.open_calls == 3
    assert cmds(m.sent).count(CMD_WRITE_RGB) == 3 and cmds(m.finder.transports[-1].sent).count(CMD_WRITE_RGB) == 0


@pytest.mark.parametrize("kind", [FaultKind.DISCONNECT, FaultKind.BAD_ACK, FaultKind.PARTIAL_WRITE])
def test_other_write_faults_through_the_manager(kind):
    m = Mgr(plan=FaultPlan().add(kind, "AA23", nth=2))
    res = m.execute(m.prepare())
    assert res.outcome is WriteOutcome.ABORTED and "PARTIAL" in res.message and not res.verified
    assert m.plan_faults.count("AA23") == 2


def test_verification_read_faults_through_the_manager():
    for kind, state in ((FaultKind.TIMEOUT, S.UNKNOWN), (FaultKind.DISCONNECT, S.DISCONNECTED)):
        m = Mgr(plan=FaultPlan().add(kind, "AA22", nth=15))                        # 7 + 7 reads, then the verifying read's first AA 22
        res = m.execute(m.prepare())
        assert res.outcome is WriteOutcome.ACKNOWLEDGED_UNVERIFIED and res.acknowledged and not res.verified
        assert m.mgr.state is state and m.kb.rgb_bytes == STAGE1_TARGET.data


def test_readback_mismatch_after_a_real_write_is_verification_failed():
    m = Mgr(plan=FaultPlan().add(FaultKind.READBACK_MISMATCH, "AA22", nth=15, corrupt={3: 0x99}))     # first AA 22 of the verifying read
    res = m.execute(m.prepare())
    assert res.outcome is WriteOutcome.VERIFICATION_FAILED and res.acknowledged and not res.verified and res.mismatched_offsets == (3,)
    assert m.kb.rgb_bytes == STAGE1_TARGET.data and m.mgr.verified_rgb is None            # the device is fine; the read lied: still NOT verified


# ------------------------------------------------------------------ stale plan, READ and WRITE authorization on the real adapter
def test_stale_plan_is_rejected_with_no_write():
    m = Mgr()
    p = m.prepare()
    m.kb.rgb[300] ^= 0xFF                                                          # something else changed the keyboard
    res = m.execute(p)
    assert res.stale and res.outcome is WriteOutcome.NOT_SENT and not res.verified
    assert CMD_WRITE_RGB not in cmds(m.sent) and len(m.sent) == 22 and m.kb.chunks_applied == 0


def test_changed_settings_block_makes_the_plan_stale_too():
    m = Mgr()
    p = m.prepare()
    m.kb.settings[9] ^= 0x01
    res = m.execute(p)
    assert res.stale and CMD_WRITE_RGB not in cmds(m.sent) and m.kb.chunks_applied == 0


def test_read_authorization_is_enforced_before_any_packet():
    m = Mgr()
    with pytest.raises(HardwareError, match="detect"):
        m.mgr.read_state(m.rg())
    m.mgr.detect()
    for bad in (None, object(), "READ 744db02f"):
        with pytest.raises(AuthorizationError):
            m.mgr.read_state(bad)
    with pytest.raises(AuthorizationError):
        m.auth.grant_read("READ 00000000")
    assert m.finder.open_calls == 0 and not m.kb.touched
    g = m.rg()
    m.mgr.read_state(g)
    with pytest.raises(AuthorizationError):
        m.mgr.read_state(g)                                                        # single use
    assert len(m.sent) == 11


def test_freshness_and_verification_reads_need_their_own_read_grants():
    m = Mgr()
    p = m.prepare()
    for kw in ({"fresh": None}, {"verify": None}, {"fresh": object()}):
        with pytest.raises(AuthorizationError):
            m.execute(p, **kw)
    assert len(m.sent) == 11 and m.kb.write_attempts == 0                      # only prepare's read reached the device


def test_write_authorization_is_enforced_before_any_packet():
    m = Mgr()
    p = m.prepare()
    other = bytes(reversed(p.target_rgb))
    with pytest.raises(AuthorizationError):
        m.execute(p, wg=None)
    with pytest.raises(AuthorizationError):
        m.execute(p, wg=m.rg())                                                    # READ grant is not a WRITE grant
    with pytest.raises(AuthorizationError):
        m.execute(p, wg=m.auth.grant_write(f"SEND {write_digest_of(other)}", other))   # grant bound to another buffer
    with pytest.raises(AuthorizationError):
        m.auth.grant_write("SEND 00000000", p.target_rgb)
    assert len(m.sent) == 11 and m.kb.write_attempts == 0 and CMD_WRITE_RGB not in cmds(m.sent)


def write_digest_of(buf: bytes) -> str:
    return write_rgb_step(RgbBuffer(buf)).digest


def test_expired_and_reused_write_grants_are_refused():
    m = Mgr()
    p = m.prepare()
    g = m.auth.grant_write(f"SEND {p.digest}", p.target_rgb)
    m.auth._clock.t += 121
    with pytest.raises(AuthorizationError, match="expired"):
        m.execute(p, wg=g)
    assert CMD_WRITE_RGB not in cmds(m.sent)


def test_adapter_has_no_authorization_so_the_manager_is_the_only_gate():
    # Direct use of Urx75Device would not be stopped (like FakeDevice); this proves the PATH through the application is gated:
    # the manager never reaches the device without a grant, and nothing in the adapter reads or issues grants.
    src = Path(urx75_module.__file__).read_text(encoding="utf-8")
    assert "Authorizer" not in src.replace("DeviceManager is the only gate", "") and "Grant(" not in src
    m = Mgr()
    m.mgr.detect()
    with pytest.raises(AuthorizationError):
        m.mgr.prepare_apply(frame_for(STAGE1_TARGET), None)
    assert m.finder.open_calls == 0 and not m.kb.touched


def test_no_write_at_startup_detect_or_reconnect():
    m = Mgr()
    assert m.finder.find_calls == 0 and m.finder.open_calls == 0 and not m.kb.touched
    m.mgr.detect()
    assert m.finder.open_calls == 0 and not m.kb.touched
    m.mgr.read_state(m.rg())
    m.kb.unplug()
    m.mgr.notify_link_lost("test")
    m.kb.plug()
    m.mgr.detect()
    assert m.kb.write_attempts == 0 and m.kb.chunks_applied == 0 and CMD_WRITE_RGB not in cmds(m.sent)
    assert len(m.sent) == 11


def test_policy_still_limits_what_the_adapter_is_asked_to_write():
    m = Mgr()
    m.mgr.detect()
    d = lookup("D", require_confirmed=False).led                                    # capture-supported only: NOT write-eligible
    p = m.mgr.prepare_apply(frame_for(STAGE1_TARGET).with_colors({d: (1, 2, 3)}), m.rg())
    assert d in p.ignored_leds and p.written_leds == (A_LED,)
    assert p.target_rgb[d * 3: d * 3 + 3] == STAGE0.data[d * 3: d * 3 + 3]         # copied from the fresh read, never from the frame
    assert rgb_payload(write_rgb_packets(p.target_rgb)) == p.target_rgb
