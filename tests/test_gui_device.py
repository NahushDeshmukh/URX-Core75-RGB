"""H3: the simulated device panel in the real window, run headless (offscreen). Needs PySide6 (project .venv); skipped otherwise.
SIMULATION ONLY: no HID, no enumeration, no packets leave the process. Dialogs are scripted stubs, so nothing blocks."""
import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication                  # noqa: E402

from gui.app import build_session                           # noqa: E402
from gui.main_window import MainWindow                      # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


class StubDialogs:
    """Scripted dialogs. `confirm_answer` answers the Read/Review confirmation; `typed` answers the Apply phrase prompt
    (None = cancel, 'EXACT' = type exactly what is expected, anything else = typed as given)."""

    def __init__(self):
        self.confirm_answer = True
        self.typed = "EXACT"
        self.confirmations, self.prompts = [], []

    def confirm_device_action(self, title, text, phrase):
        self.confirmations.append((title, text, phrase))
        return self.confirm_answer

    def ask_typed_phrase(self, title, text, expected):
        self.prompts.append((title, text, expected))
        return expected if self.typed == "EXACT" else self.typed

    def confirm(self, title, text):
        return True

    def ask_text(self, title, label, default=""):
        return None

    def ask_unsaved(self, text):
        return "discard"

    def error(self, text):
        pass

    def pick_color(self, initial=(255, 255, 255)):
        return None


@pytest.fixture
def win(qapp, tmp_path):
    dialogs = StubDialogs()
    w = MainWindow(build_session(tmp_path), dialogs=dialogs)
    w.stub = dialogs
    yield w
    w.close()


def open_panel(w):
    w.act_device.setChecked(True)
    assert w.device_panel is not None
    return w.device_panel


def paint_writable_keys(w, rgb=(200, 20, 20)):
    w.session.set_selection(["Esc", "A", "S"])
    w.session.apply_color(rgb)


def reviewed(w):
    p = open_panel(w)
    paint_writable_keys(w)
    p._on_connect_clicked()
    p.on_review()
    assert p.workflow.has_plan
    return p


def apply_now(p):
    """Run the Apply action; returns what the panel is showing as the result (None if nothing was attempted)."""
    p._banner = None
    p.on_apply()
    return p._banner


def set_fault(p, fault):
    p.fault_box.setCurrentIndex(p.fault_box.findData(fault))
    p._arm()


def set_cap(p, cap):
    p.cap_box.setCurrentIndex(p.cap_box.findData(cap))
    p._set_cap()


# ================================================================== laziness: nothing happens at startup
def test_startup_creates_no_panel_and_loads_no_hardware_in_a_clean_process(tmp_path):
    code = f"""
import os, sys
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, r'{ROOT}')
sys.modules['hid'] = None
from PySide6.QtWidgets import QApplication
app = QApplication([])
from gui.app import build_session
from gui.main_window import MainWindow
w = MainWindow(build_session(r'{tmp_path}'))
w.show(); app.processEvents()
assert w.device_panel is None and w.device_dock is None
bad = [m for m in sys.modules if m.startswith(('src.hardware', 'gui.device_panel', 'src.hid_device', 'src.controller', 'src.recovery'))]
print('BAD', bad)
"""
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    assert "BAD []" in r.stdout, r.stdout


def test_opening_the_panel_performs_no_device_operation(win):
    p = open_panel(win)
    wf = p.workflow
    assert wf.keyboard.ops == [] and wf.finder.find_calls == 0 and wf.finder.open_calls == 0 and wf.auth.issued == 0
    assert win.stub.confirmations == [] and win.stub.prompts == []


# ================================================================== A. device panel states
def test_initial_panel_states_and_the_simulated_nature_is_unmistakable(win):
    p = open_panel(win)
    assert "SIMULATED" in p.sim_banner.text() and "No physical keyboard" in p.sim_banner.text()
    assert p.name.text() == "URX Core75 SE (Simulated)"
    assert p.chips["connection"].text() == "Not connected" and p.chips["sync"].text() == "Not read"
    assert p.chips["verification"].text() == "No apply yet" and "not read yet" in p.last_read.text()
    assert p.connect_btn.text() == "Connect"
    assert not p.read_btn.isEnabled() and not p.review_btn.isEnabled() and not p.apply_btn.isEnabled()
    assert p.table.rowCount() == 0 and "Nothing to compare yet" in p.empty.text()
    assert "SIMULATION CONTROLS" in [lab.text() for lab in p.findChildren(type(p.name)) if lab.objectName() == "heading"][-1]
    assert p.packets.value() == 0 and "No session yet" in p.packets_label.text() and "Apply 33" in p.packets_label.text()
    assert "Simulated transport limit: 100" in p.packets_label.text()


def test_dock_toggle_shows_and_hides_without_touching_the_device(win):
    p = open_panel(win)
    assert not win.device_dock.isHidden()
    win.act_device.setChecked(False)
    assert win.device_dock.isHidden() and p.workflow.keyboard.ops == []
    win.act_device.setChecked(True)
    assert not win.device_dock.isHidden() and win.device_panel is p                  # the same panel and workflow: nothing was recreated


# ================================================================== B. connect / disconnect
def test_connect_and_explicit_disconnect(win):
    p = open_panel(win)
    p._on_connect_clicked()
    assert p.chips["connection"].text() == "Connected (simulated)" and p.chips["sync"].text() == "Not read yet"
    assert p.connect_btn.text() == "Disconnect" and p.read_btn.isEnabled() and p.review_btn.isEnabled()
    assert p.workflow.keyboard.ops == [] and p.workflow.auth.issued == 0                # connecting is passive
    p._on_connect_clicked()
    assert p.chips["connection"].text() == "Disconnected" and p.chips["sync"].text() == "Not synchronized"
    assert p.connect_btn.text() == "Connect" and not p.read_btn.isEnabled()
    p._on_connect_clicked()                                                              # reconnect = a new detect, still no read
    assert p.chips["connection"].text() == "Connected (simulated)" and p.workflow.keyboard.ops == []
    assert p.chips["sync"].text() == "Not read yet"


# ================================================================== C. explicit authorized read
def test_read_is_explicit_confirmed_and_shows_the_exact_phrase(win):
    p = open_panel(win)
    p._on_connect_clicked()
    p.on_read()
    title, text, phrase = win.stub.confirmations[-1]
    assert phrase == "READ 744db02f" and "SIMULATED" in text and "11 packets" in text
    assert p.chips["sync"].text().startswith("Synchronized") and p.last_read.text().startswith("Last read: OK")
    assert p.table.rowCount() == 16 and "Device colours as last read" in p.empty.text()
    assert p.workflow.auth.issued == 1 and p.packets.value() == 11 and "Last session: Read, 11 of 11" in p.packets_label.text()


def test_cancelled_read_and_review_issue_no_grant_and_send_no_packet(win):
    p = open_panel(win)
    p._on_connect_clicked()
    win.stub.confirm_answer = False
    p.on_read()
    assert "cancelled" in p.message.text() and p.workflow.auth.issued == 0 and p.workflow.keyboard.ops == []
    p.on_review()
    assert "cancelled" in p.message.text() and p.workflow.auth.issued == 0 and p.workflow.keyboard.ops == [] and not p.workflow.has_plan
    assert len(win.stub.confirmations) == 2 and p.chips["sync"].text() == "Not read yet"


def test_read_failure_shows_unknown_not_disconnected(win):
    p = open_panel(win)
    p._on_connect_clicked()
    set_fault(p, __import__("src.hardware", fromlist=["SimFault"]).SimFault.READ_TIMEOUT)
    p.on_read()
    assert p.chips["connection"].text() == "Link not confirmed lost" and p.chips["sync"].text().startswith("UNKNOWN")
    assert "Disconnected" not in (p.chips["connection"].text(), p.chips["sync"].text())
    assert p.chips["sync"].property("level") == "bad" and p.table.rowCount() == 0


# ================================================================== D. difference preview
def test_review_shows_differences_and_labels_unwritable_keys(win):
    p = reviewed(win)
    title, text, phrase = win.stub.confirmations[-1]
    assert title == "Review changes" and phrase == "READ 744db02f" and "fresh authorized read" in text and "Nothing is written" in text
    rows = {p.table.item(r, 0).text(): [p.table.item(r, c).text() for c in range(6)] for r in range(p.table.rowCount())}
    assert len(rows) == 16
    for key in ("Esc", "A", "S"):
        assert rows[key][5] == "will change" and rows[key][3] == "#C81414"
    others = [k for k in rows if k not in ("Esc", "A", "S")]
    assert all(rows[k][5].startswith("not written (policy)") or rows[k][5].startswith("not writable (policy)") for k in others)
    assert all(rows[k][4] == "-" for k in others)                                         # nothing is written for them
    assert rows["Esc"][1] == "confirmed" and any(rows[k][1] == "capture-supported" for k in others)
    assert "112 of 112 unmapped LEDs are preserved" in p.footer.text() and "Only Esc, A and S" in p.footer.text()
    assert "Composite snapshot captured at" in p.summary.text() and "3 keys would change" in p.summary.text()
    assert p.workflow.review_view.digest in p.summary.text() and p.apply_btn.isEnabled()


def test_review_uses_the_base_view_when_the_preview_mode_is_base(win):
    p = open_panel(win)
    win.toolbar.mode.setCurrentIndex(1)
    win.toolbar.mode.activated.emit(1)
    paint_writable_keys(win)
    p._on_connect_clicked()
    p.on_review()
    assert "Base only snapshot" in p.summary.text() and p.workflow.review_view.source == "Base only"


def test_review_with_nothing_to_change_disables_apply(win):
    p = open_panel(win)
    p._on_connect_clicked()
    p.on_review()                                                                         # an empty (black) scene vs the synthetic keyboard
    first = p.workflow.review_view
    assert first is not None
    # make the scene equal the device for the writable keys by reading what the device holds and painting it
    colors = p.workflow.device_colors
    for key in ("Esc", "A", "S"):
        win.session.set_selection([key])
        win.session.apply_color(colors[key])
    p.on_review()
    assert p.workflow.review_view.will_change == 0 and not p.apply_btn.isEnabled() and "Nothing to apply" in p.summary.text()


# ================================================================== E. apply confirmation
def test_apply_dialog_shows_digest_keys_packets_and_grants(win):
    p = reviewed(win)
    apply_now(p)
    title, text, expected = win.stub.prompts[-1]
    d = p.workflow.last_apply
    assert expected.startswith("SEND ") and len(expected.split()[1]) == 8
    assert expected.split()[1] in text and "Keys that will change" in text and "Esc:" in text
    assert "33" in text and "freshness read" in text and "verifying read" in text
    assert "TWO READ grants and ONE WRITE grant" in text and "only after you type" in text
    assert d is not None


def test_apply_needs_the_exact_typed_phrase(win):
    p = reviewed(win)
    issued = p.workflow.auth.issued
    for wrong in ("send", "SEND 00000000", "yes", ""):
        win.stub.typed = wrong
        v = apply_now(p)
        assert v.kind == "refused" and not v.verified
        assert p.banner_head.text() == "Not applied" and p.workflow.auth.issued == issued and p.workflow.has_plan
    assert p.workflow.keyboard.chunks_applied == 0


def test_cancelling_the_apply_prompt_sends_nothing_and_keeps_the_plan(win):
    p = reviewed(win)
    ops, issued = len(p.workflow.keyboard.ops), p.workflow.auth.issued
    win.stub.typed = None
    p.on_apply()
    assert "cancelled" in p.message.text() and len(p.workflow.keyboard.ops) == ops and p.workflow.auth.issued == issued
    assert p.workflow.has_plan and p.workflow.last_apply is None


# ================================================================== F. results
def test_verified_apply_cap_100(win):
    p = reviewed(win)
    v = apply_now(p)
    assert v.kind == "verified" and p.banner_head.text() == "Verified (simulated)" and p.banner_head.property("level") == "ok"
    assert p.chips["verification"].text() == "Verified (simulated)" and p.chips["verification"].property("level") == "ok"
    assert p.chips["sync"].text().startswith("Synchronized") and not p.apply_btn.isEnabled()
    assert "SIMULATED" in p.banner_detail.text() and p.packets.value() == 33 and "Last session: Apply, 33 of 33" in p.packets_label.text()


def test_todays_real_cap_of_40_no_longer_blocks_review_then_apply(win):
    p = open_panel(win)
    set_cap(p, 40)
    paint_writable_keys(win)
    p._on_connect_clicked()
    p.on_review()
    assert "refused" not in p.summary.text()                                              # no warning: 33 packets fit in 40
    v = apply_now(p)
    assert v.kind == "verified" and p.banner_head.text() == "Verified (simulated)" and p.banner_head.property("level") == "ok"
    assert p.packets.value() == 33 and p.packets.maximum() == 33


def test_read_review_apply_under_cap_40_is_verified_because_no_budget_carries_over(win):
    p = open_panel(win)
    set_cap(p, 40)
    paint_writable_keys(win)
    p._on_connect_clicked()
    p.on_read()
    p.on_review()
    v = apply_now(p)
    assert v.kind == "verified" and "PARTIAL" not in p.banner_detail.text() and p.workflow.manager.state.name == "SYNCED"
    assert [len(t.sent) for t in p.workflow.finder.transports] == [11, 11, 33]


def test_a_transport_limit_below_33_is_announced_and_the_apply_is_refused_before_aa23(win):
    p = open_panel(win)
    set_cap(p, 22)
    paint_writable_keys(win)
    p._on_connect_clicked()
    p.on_review()
    assert "refused before any AA 23" in p.summary.text()                                 # the panel warns BEFORE the apply
    v = apply_now(p)
    assert "REFUSED before any AA 23" in win.stub.prompts[-1][1] and "33 packets" in win.stub.prompts[-1][1]
    assert v.kind == "budget_refused" and p.banner_head.property("level") == "warn"
    assert p.banner_head.text() == "Refused before the write: not enough packets in the session"
    assert "No AA 23 was sent" in p.banner_detail.text() and "PARTIAL" not in p.banner_detail.text()
    assert p.chips["sync"].text().startswith("Synchronized") and p.chips["sync"].property("level") == "ok"           # known state, not UNKNOWN
    assert p.chips["verification"].text().startswith("Not verified") and p.chips["verification"].property("level") == "warn"
    assert p.workflow.keyboard.chunks_applied == 0 and not p.apply_btn.isEnabled()


def test_verification_failures(win):
    from src.hardware import SimFault
    for fault in (SimFault.ACK_WITHOUT_APPLY, SimFault.READBACK_MISMATCH):
        p = reviewed(win)
        set_fault(p, fault)
        v = apply_now(p)
        assert v.kind == "verification_failed" and p.banner_head.text() == "Verification FAILED" and p.banner_head.property("level") == "bad"
        assert not p.chips["verification"].text().startswith("Verified")
        p._on_reset()


def test_unknown_partial_and_disconnected_are_shown_differently(win):
    from src.hardware import SimFault
    p = reviewed(win)
    set_fault(p, SimFault.WRITE_TIMEOUT)
    apply_now(p)
    unknown = (p.banner_head.text(), p.chips["connection"].text(), p.chips["sync"].text())
    assert "PARTIAL STATE POSSIBLE" in p.banner_detail.text()
    p._on_reset()
    p._on_connect_clicked()
    p.on_review()
    set_fault(p, SimFault.WRITE_DISCONNECT)
    apply_now(p)
    gone = (p.banner_head.text(), p.chips["connection"].text(), p.chips["sync"].text())
    assert "PARTIAL STATE POSSIBLE" in p.banner_detail.text()
    assert unknown[0] != gone[0] and unknown[1] == "Link not confirmed lost" and gone[1] == "Disconnected"
    assert gone[2] == "Not synchronized" and unknown[2].startswith("UNKNOWN") and not gone[2].startswith("Synchronized")
    assert p.connect_btn.text() == "Connect"                                              # confirmed gone: only an explicit Connect is offered


def test_success_is_never_shown_unless_the_manager_reports_verified(win):
    from src.hardware import SimFault
    for fault in (SimFault.WRITE_TIMEOUT, SimFault.WRITE_BAD_ACK, SimFault.WRITE_DISCONNECT, SimFault.ACK_WITHOUT_APPLY, SimFault.READBACK_MISMATCH):
        p = reviewed(win)
        set_fault(p, fault)
        v = apply_now(p)
        assert not v.verified and p.banner_head.property("level") in ("bad", "warn")
        assert "Verified" not in p.banner_head.text().replace("NOT verified", "").replace("not verified", "")
        assert p.chips["verification"].property("level") != "ok"
        p._on_reset()


# ================================================================== G. plan invalidation and reuse
def test_scene_edit_invalidates_the_plan(win):
    p = reviewed(win)
    assert p.apply_btn.isEnabled()
    win.session.set_selection(["Esc"])
    win.session.apply_color((1, 1, 1))                                                    # any committed edit
    assert not p.workflow.has_plan and not p.apply_btn.isEnabled() and "discarded" in p.plan_note.text()
    assert p.summary.text() == "" and p.workflow.apply_phrase() is None
    n = len(win.stub.prompts)
    p.on_apply()
    assert len(win.stub.prompts) == n and "review the changes first" in p.message.text()


def test_structural_edit_invalidates_the_plan(win):
    p = reviewed(win)
    win.session.add_static_layer((10, 20, 30), use_selection=False)
    assert not p.workflow.has_plan


def test_a_transient_drag_candidate_also_invalidates_the_plan(win):
    lid = win.session.add_effect_layer("breathing", use_selection=False)
    p = reviewed(win)
    assert p.workflow.has_plan
    win.session.preview_layer_param(lid, "min_level", 0.5)                          # slider drag: no undo entry, a different display scene
    assert win.session.has_preview_edit and not p.workflow.has_plan and not p.apply_btn.isEnabled()


def test_preview_mode_change_invalidates_the_plan(win):
    p = reviewed(win)
    win.toolbar.mode.setCurrentIndex(1)
    win.toolbar.mode.activated.emit(1)
    assert not p.workflow.has_plan and not p.apply_btn.isEnabled() and "discarded" in p.plan_note.text()


def test_review_snapshot_is_immutable_while_the_scene_animates_or_changes(win):
    p = reviewed(win)
    frame_hash = p.workflow.review_view.frame_sha256
    digest = p.workflow.review_view.digest
    win.driver.step(0.5)                                                                  # animation ticks do not touch the plan
    assert p.workflow.has_plan and p.workflow.review_view.frame_sha256 == frame_hash and p.workflow.review_view.digest == digest


def test_after_a_failed_apply_the_old_plan_cannot_be_reused_and_a_new_review_is_needed(win):
    from src.hardware import SimFault
    p = reviewed(win)
    set_fault(p, SimFault.WRITE_TIMEOUT)
    apply_now(p)
    assert not p.workflow.has_plan and not p.apply_btn.isEnabled()
    n = len(win.stub.prompts)
    p.on_apply()
    assert len(win.stub.prompts) == n                                                     # no typed prompt: there is nothing to apply
    chunks = p.workflow.keyboard.chunks_applied
    set_fault(p, None)
    p.on_read()                                                                           # a fresh authorized read is required first
    assert p.chips["sync"].text().startswith("Synchronized")
    assert not p.apply_btn.isEnabled()                                                    # a read alone does not create a plan
    p.on_review()
    assert p.workflow.has_plan and p.workflow.keyboard.chunks_applied == chunks           # a review is a read, never a write


# ================================================================== simulation controls are separate and labelled
def test_simulation_controls_are_labelled_and_reset_works(win):
    p = reviewed(win)
    box = p.cap_box.parentWidget()
    assert box.objectName() == "simbox" and p.fault_box.parentWidget() is box and p.unplug_btn.parentWidget() is box
    assert p.apply_btn.parentWidget() is not box and p.connect_btn.parentWidget() is not box
    assert [p.cap_box.itemData(i) for i in range(p.cap_box.count())] == [100, 40, 30, 22]
    assert "no extra limit" in p.cap_box.itemText(0) and "real default cap" in p.cap_box.itemText(1) and "too small" in p.cap_box.itemText(3)
    texts = [lab.text() for lab in box.findChildren(type(p.name))]
    assert any("OWN session" in t and "Read Device 11, Review 11, Apply 33" in t and "NOT proof" in t for t in texts)      # the explanation of the budgets
    p.unplug_btn.click()
    assert not p.workflow.keyboard.connected
    p.reset_btn.click()
    assert p.workflow.keyboard.connected and p.chips["connection"].text() == "Not connected" and p.table.rowCount() == 0
    assert "not a hardware restore" in p.message.text()


# ================================================================== hardware isolation
def drive_everything(w):
    p = open_panel(w)
    paint_writable_keys(w)
    p._on_connect_clicked()
    p.on_read()
    p.on_review()
    apply_now(p)
    return p


def test_gui_workflow_in_a_clean_process_never_touches_hid(tmp_path):
    code = f"""
import os, sys
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, r'{ROOT}')
class Poison:
    def __getattr__(self, n): raise AssertionError('hid touched: ' + n)
sys.modules['hid'] = Poison()
sys.modules['usb'] = None
from PySide6.QtWidgets import QApplication
app = QApplication([])
from gui.app import build_session
from gui.main_window import MainWindow
from src.hardware import SimFault
class D:
    def __getattr__(self, name):
        if name == 'confirm_device_action': return lambda t, x, p: True
        if name == 'ask_typed_phrase': return lambda t, x, e: e
        if name == 'ask_unsaved': return lambda x: 'discard'
        return lambda *a, **k: None
w = MainWindow(build_session(r'{tmp_path}'), dialogs=D())
w.act_device.setChecked(True)
p = w.device_panel
for fault in (None, SimFault.WRITE_TIMEOUT, SimFault.WRITE_DISCONNECT, SimFault.ACK_WITHOUT_APPLY, SimFault.READBACK_MISMATCH):
    p._on_reset()
    w.session.set_selection(['Esc', 'A', 'S']); w.session.apply_color((9, 9, 9)); w.session.undo()
    w.session.apply_color((7, 7, 7))
    p._on_connect_clicked(); p.on_read(); p.on_review()
    p.fault_box.setCurrentIndex(p.fault_box.findData(fault)); p._arm()
    p.on_apply()
p._on_connect_clicked()
w.close()
bad = [m for m in sys.modules if m.startswith(('src.hid_device', 'src.hid_enumerate', 'src.recovery', 'src.live_stage', 'src.dry_run', 'src.run_phase3a'))]
assert isinstance(sys.modules['hid'], Poison)
print('BAD', bad)
"""
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=180, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    assert "BAD []" in r.stdout, r.stdout


def _names(path: Path) -> set:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            out.update((node.module or "").split("."))
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.Import):
            for a in node.names:
                out.update(a.name.split("."))
    return out


def test_the_panel_cannot_bypass_the_workflow_manager_or_authorization():
    names = _names(ROOT / "gui" / "device_panel.py")
    assert not names & {"Grant", "Authorizer", "CountingAuthorizer", "_issue", "_ISSUE_KEY", "manager", "DeviceManager", "keyboard", "FakeKeyboard",
                        "finder", "SimTransport", "Urx75Device", "Mi01Transport", "hid", "hid_device", "grant_read", "grant_write", "execute_apply",
                        "prepare_apply", "read_state", "write_rgb", "exchange", "FaultPlan", "threading", "QTimer", "Thread"}
    assert "DeviceWorkflow" in names                                                      # everything goes through the workflow


def test_only_the_lazy_panel_module_imports_the_hardware_layer():
    for f in (ROOT / "gui").glob("*.py"):
        comps = _names(f)
        if f.name == "device_panel.py":
            assert "hardware" in comps
        else:
            assert "hardware" not in comps and "workflow" not in comps and "DeviceWorkflow" not in comps, f.name
    top_level = [n for n in ast.parse((ROOT / "gui" / "main_window.py").read_text(encoding="utf-8")).body
                 if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert not any("device_panel" in (getattr(n, "module", None) or "") + "".join(a.name for a in n.names) for n in top_level)   # lazy: inside a method


def test_the_gui_never_gets_to_name_the_real_transport_or_hid(tmp_path):
    for f in list((ROOT / "gui").glob("*.py")) + [ROOT / "src" / "hardware" / "workflow.py"]:
        assert not _names(f) & {"Mi01Transport", "hid_device", "hid_enumerate", "recovery", "live_stage1", "live_stage2"}, f.name
    import src.hardware as hw
    assert hw.PHYSICAL_TRANSPORT_APPROVED is False
    assert __import__("src.recovery", fromlist=["LIVE_RECOVERY_APPROVED"]).LIVE_RECOVERY_APPROVED is False


# ================================================================== the four packet-cap scenarios as the user sees them
def _panel_scenario(w, cap, with_read):
    p = open_panel(w)
    set_cap(p, cap)
    paint_writable_keys(w)
    p._on_connect_clicked()
    if with_read:
        p.on_read()
    p.on_review()
    apply_now(p)
    return p


SCENARIOS = [
    # id, transport limit, read first?, banner headline, banner level, PARTIAL STATE POSSIBLE shown?, manager state, verification chip
    ("cap100_review_apply", 100, False, "Verified (simulated)", "ok", False, "SYNCED", "Verified (simulated)"),
    ("cap40_review_apply", 40, False, "Verified (simulated)", "ok", False, "SYNCED", "Verified (simulated)"),
    ("cap40_read_review_apply", 40, True, "Verified (simulated)", "ok", False, "SYNCED", "Verified (simulated)"),
    ("cap30_review_apply", 30, False, "Refused before the write: not enough packets in the session", "warn", False, "SYNCED",
     "Not verified: Refused before the write: not enough packets in the session"),
    ("cap22_read_review_apply", 22, True, "Refused before the write: not enough packets in the session", "warn", False, "SYNCED",
     "Not verified: Refused before the write: not enough packets in the session"),
]


@pytest.mark.parametrize("name,cap,with_read,headline,level,partial,state,chip", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_packet_cap_scenarios_as_displayed(win, name, cap, with_read, headline, level, partial, state, chip):
    p = _panel_scenario(win, cap, with_read)
    wf = p.workflow
    assert p.banner_head.text() == headline and p.banner_head.property("level") == level
    assert ("PARTIAL STATE POSSIBLE" in p.banner_detail.text()) is partial
    assert wf.manager.state.name == state and p.chips["verification"].text() == chip
    # the invariant that matters most: green appears ONLY when the manager itself reports a verified, byte-for-byte read-back
    green = p.banner_head.property("level") == "ok"
    assert green == (wf.last_apply.outcome.name == "VERIFIED") == (wf.manager.verified_rgb is not None)
    assert (p.chips["verification"].property("level") == "ok") == green
    assert ("Verified" in p.banner_head.text()) == green


def test_green_verified_is_unreachable_for_every_non_verified_result(win):
    from src.hardware import SimFault
    seen = set()
    for fault in (None, SimFault.WRITE_TIMEOUT, SimFault.WRITE_BAD_ACK, SimFault.WRITE_DISCONNECT, SimFault.ACK_WITHOUT_APPLY,
                  SimFault.READBACK_MISMATCH):
        for cap in (100, 40, 30, 22):
            p = open_panel(win)
            p._on_reset()
            set_cap(p, cap)
            paint_writable_keys(win, (30 + cap % 7, 60, 90))
            p._on_connect_clicked()
            p.on_review()
            set_fault(p, fault)
            apply_now(p)
            manager_says_verified = p.workflow.manager.verified_rgb is not None and p.workflow.last_apply.verified
            green = p.banner_head.property("level") == "ok"
            assert green == manager_says_verified
            assert not green or (fault is None and cap >= 40)
            seen.add((fault, cap, green))
    assert any(g for _, _, g in seen) and any(not g for _, _, g in seen)
