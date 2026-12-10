"""DevicePanel: the SIMULATED device-management panel (H3). Nothing here touches a real keyboard.

This is the ONLY GUI module that imports the hardware layer, and it does so through `DeviceWorkflow` (Qt-free, simulation only). The panel
keeps no device state of its own: status, plans and results all come from the workflow, which drives `DeviceManager`. It is created lazily
(first time the user opens it), so starting LayerLight loads no hardware module and performs no device operation.

Authorization: the panel never builds a grant. It shows a confirmation dialog containing the exact phrase and, only if the user confirms
(or types the exact `SEND <digest>`), passes that phrase to the workflow, which asks the `Authorizer`. Cancelling sends nothing.
Plans: the frame is captured at Review time with a (scene, preview mode) token. Any scene edit or preview-mode change calls
`on_source_changed`, which drops the plan; the workflow also re-checks the token when applying.
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QProgressBar, QPushButton,
                               QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from src.app import EditorSession, PreviewController
from src.hardware import (APPLY_PACKETS, CAP_CHOICES, ConnectionState, DEVICE_NAME, READ_PACKETS, DeviceWorkflow, MappingStatus, RowKind, SimFault)

from . import theme
from .dialogs import Dialogs

_LIVE = (ConnectionState.DETECTED, ConnectionState.SYNCED, ConnectionState.UNKNOWN)      # states from which a (simulated) read is possible
COLUMNS = ("Key", "Mapping", "Device", "Scene", "Will write", "Verdict")


class SceneToken:
    """Identity of what a plan was made from: the exact (immutable) scene object and the preview mode. Equal only if both are the same."""
    __slots__ = ("scene", "mode")

    def __init__(self, scene, mode: str):
        self.scene, self.mode = scene, mode

    def __eq__(self, other) -> bool:
        return isinstance(other, SceneToken) and self.scene is other.scene and self.mode == other.mode

    def __hash__(self) -> int:
        return hash((id(self.scene), self.mode))


def hex_text(rgb) -> str:
    return "#%02X%02X%02X" % tuple(rgb)


def set_level(widget: QWidget, level: str) -> None:
    widget.setProperty("level", level)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _heading(text: str) -> QLabel:
    h = QLabel(text)
    h.setObjectName("heading")
    return h


def _chip() -> QLabel:
    c = QLabel("")
    c.setObjectName("chip")
    c.setProperty("level", "idle")
    return c


class DevicePanel(QWidget):
    def __init__(self, session: EditorSession, preview: PreviewController, dialogs: Dialogs, workflow: DeviceWorkflow | None = None, parent=None):
        super().__init__(parent)
        self.session, self.preview, self.dialogs = session, preview, dialogs
        self.workflow = workflow or DeviceWorkflow(session.profile)
        self._message = ""
        self._banner = None
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(8)
        self.sim_banner = QLabel(f"SIMULATED DEVICE: {DEVICE_NAME}. No physical keyboard is connected, enumerated or accessed.")
        self.sim_banner.setObjectName("simbanner")
        root.addWidget(self.sim_banner)
        cols = QHBoxLayout()
        cols.setSpacing(14)
        root.addLayout(cols, 1)
        status = self._build_status()
        status.setFixedWidth(280)                              # fixed side columns: wrapped labels must not inflate them
        cols.addWidget(status)
        cols.addWidget(self._build_differences(), 1)           # the table gets all remaining width
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 6, 0)
        rl.setSpacing(12)
        rl.addWidget(self._build_apply())
        rl.addWidget(self._build_simulation())                 # visually separate (dashed amber frame) from the real actions
        rl.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        right.setObjectName("root")                              # the theme's dark background (a bare QWidget would be light)
        scroll.viewport().setObjectName("root")
        scroll.setObjectName("root")
        scroll.setWidget(right)
        scroll.setFixedWidth(400)
        cols.addWidget(scroll)
        self._wire()
        self.refresh()

    # ------------------------------------------------------------------------------------------------------ construction
    def _build_status(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(_heading("DEVICE"))
        self.name = QLabel(DEVICE_NAME)
        self.name.setStyleSheet("font-weight: 600;")
        lay.addWidget(self.name)
        self.chips = {}
        for key, label in (("connection", "Connection"), ("sync", "Synchronization"), ("verification", "Verification")):
            row = QHBoxLayout()
            cap = QLabel(label)
            cap.setObjectName("muted")
            cap.setMinimumWidth(100)
            self.chips[key] = _chip()
            row.addWidget(cap)
            row.addWidget(self.chips[key], 1)
            lay.addLayout(row)
        self.last_read = QLabel("")
        self.last_read.setObjectName("muted")
        self.last_read.setWordWrap(True)
        lay.addWidget(self.last_read)
        btns = QHBoxLayout()
        self.connect_btn, self.read_btn = QPushButton("Connect"), QPushButton("Read Device")
        btns.addWidget(self.connect_btn)
        btns.addWidget(self.read_btn)
        lay.addLayout(btns)
        self.packets = QProgressBar()
        self.packets.setTextVisible(False)
        self.packets.setFixedHeight(6)
        self.packets_label = QLabel("")
        self.packets_label.setObjectName("muted")
        self.packets_label.setWordWrap(True)
        lay.addWidget(self.packets)
        lay.addWidget(self.packets_label)
        lay.addStretch(1)
        return w

    def _build_differences(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(_heading("DIFFERENCES: DEVICE vs SCENE"))
        self.empty = QLabel("")
        self.empty.setObjectName("muted")
        self.empty.setWordWrap(True)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setMinimumHeight(150)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.Stretch)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.footer = QLabel("")
        self.footer.setObjectName("muted")
        self.footer.setWordWrap(True)
        lay.addWidget(self.empty)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.footer)
        return w

    def _build_apply(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(_heading("APPLY & RESULT"))
        self.review_btn = QPushButton("Review changes")
        self.apply_btn = QPushButton("Apply to simulated device…")
        self.apply_btn.setObjectName("primary")
        row = QHBoxLayout()
        row.addWidget(self.review_btn)
        row.addWidget(self.apply_btn)
        lay.addLayout(row)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        self.plan_note = QLabel("")
        self.plan_note.setObjectName("muted")
        self.plan_note.setWordWrap(True)
        self.banner_head = QLabel("")
        self.banner_head.setObjectName("banner")
        self.banner_head.setWordWrap(True)
        self.banner_head.setStyleSheet("font-weight: 600;")
        self.banner_detail = QLabel("")
        self.banner_detail.setObjectName("muted")
        self.banner_detail.setWordWrap(True)
        self.message = QLabel("")
        self.message.setObjectName("muted")
        self.message.setWordWrap(True)
        for x in (self.summary, self.plan_note, self.banner_head, self.banner_detail, self.message):
            lay.addWidget(x)
        lay.addStretch(1)
        return w

    def _build_simulation(self) -> QWidget:
        box = QFrame()
        box.setObjectName("simbox")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.addWidget(_heading("SIMULATION CONTROLS (not a real device feature)"))
        note = QLabel(f"Test aids for the simulator only. Every action opens its OWN session with an exact packet budget: Read Device "
                      f"{READ_PACKETS}, Review {READ_PACKETS}, Apply {APPLY_PACKETS} (freshness read + write + verifying read, in one "
                      f"session). Nothing is carried over from earlier actions. A simulated success is NOT proof that the real keyboard "
                      f"path works: the real transport has not been enabled or tested.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addWidget(QLabel("Simulated transport limit (most packets any one session may carry)"))
        self.cap_box = QComboBox()
        for c in CAP_CHOICES:
            self.cap_box.addItem(f"{c} packets" + ("  (no extra limit)" if c == 100 else "  (today's real default cap: enough, 33 needed)" if c == 40
                                                   else f"  (too small for an apply: {APPLY_PACKETS} needed)"), c)
        self.cap_box.setCurrentIndex(self.cap_box.findData(self.workflow.cap))
        lay.addWidget(self.cap_box)
        lay.addWidget(QLabel("Inject a fault (one shot)"))
        self.fault_box = QComboBox()
        self.fault_box.addItem("None", None)
        for f in SimFault:
            self.fault_box.addItem(f.value, f)
        lay.addWidget(self.fault_box)
        row = QHBoxLayout()
        self.unplug_btn, self.plug_btn, self.reset_btn = QPushButton("Unplug"), QPushButton("Plug in"), QPushButton("Reset simulation")
        for b in (self.unplug_btn, self.plug_btn, self.reset_btn):
            row.addWidget(b)
        lay.addLayout(row)
        lay.addStretch(1)
        return box

    def _wire(self) -> None:
        self.connect_btn.clicked.connect(self._on_connect_clicked)
        self.read_btn.clicked.connect(self.on_read)
        self.review_btn.clicked.connect(self.on_review)
        self.apply_btn.clicked.connect(self.on_apply)
        self.cap_box.activated.connect(lambda _i: self._set_cap())
        self.fault_box.activated.connect(lambda _i: self._arm())
        self.unplug_btn.clicked.connect(lambda: self._sim(self.workflow.unplug, "Simulated keyboard unplugged. The next operation will see a confirmed disconnect."))
        self.plug_btn.clicked.connect(lambda: self._sim(self.workflow.replug, "Simulated keyboard plugged in. Connect to detect it."))
        self.reset_btn.clicked.connect(self._on_reset)

    # ------------------------------------------------------------------------------------------------------ source of the plan
    def _token(self) -> SceneToken:
        return SceneToken(self.session.display_scene, self.preview.mode)

    def _capture(self):
        """(frame, source label, token): an immutable engine Frame of what the preview shows now, in the current preview mode."""
        scene = self.session.display_scene
        return self.preview.frame(scene), ("Composite" if self.preview.mode == "composite" else "Base only"), SceneToken(scene, self.preview.mode)

    def on_source_changed(self) -> None:
        """The scene or the preview mode may have changed (called by the window). A changed source discards the plan."""
        if self.workflow.invalidate_if_changed(self._token()):
            self._banner = None
            self.refresh()

    # ------------------------------------------------------------------------------------------------------ actions
    def _say(self, text: str) -> None:
        self._message = text
        self.refresh()

    def _sim(self, fn, text: str) -> None:
        fn()
        self._say(text)

    def _on_connect_clicked(self) -> None:
        self._banner = None
        res = self.workflow.disconnect() if self.workflow.status().state in _LIVE else self.workflow.connect()
        self._say(res.message)

    def on_read(self) -> None:
        phrase = self.workflow.read_phrase
        if not self.dialogs.confirm_device_action(
                "Read simulated device",
                "This performs a SIMULATED device read (11 packets: AA 10, AA 14 x2, AA 22 x7, AA 11) on the simulated keyboard, in its own "
                "11-packet session that is closed afterwards. No physical keyboard is involved.", phrase):
            self._say("Read cancelled: nothing was read.")
            return
        self._banner = None
        self._say(self.workflow.read_device(phrase).message)

    def on_review(self) -> None:
        phrase = self.workflow.read_phrase
        if not self.dialogs.confirm_device_action(
                "Review changes",
                "Review performs a fresh authorized read of the SIMULATED device (11 packets, its own session, closed afterwards) and "
                "prepares an apply plan from a snapshot of the current scene. Nothing is written.", phrase):
            self._say("Review cancelled: nothing was read and no plan was made.")
            return
        frame, source, token = self._capture()
        self._banner = None
        self._say(self.workflow.review(frame, phrase, source=source, token=token).message)

    def on_apply(self) -> None:
        view = self.workflow.review_view
        expected = self.workflow.apply_phrase()
        if view is None or expected is None:
            self._say("Nothing to apply: review the changes first.")
            return
        lines = [f"Apply to the SIMULATED keyboard. Plan digest: {view.digest}", "",
                 f"{view.source} snapshot captured at {time.strftime('%H:%M:%S', time.localtime(view.captured_at))}.", "Keys that will change:"]
        for r in view.rows:
            if r.kind is RowKind.WILL_CHANGE:
                lines.append(f"    {r.key_id}: {hex_text(r.current)} -> {hex_text(r.target)}")
        lines += ["", f"Apply opens its own session with a budget of {view.apply_budget} packets: freshness read (11), write (11: AA 10, "
                      f"AA 14 x2, AA 23 x7, AA 11), verifying read (11). Before the write's first packet the session is checked: if it "
                      f"cannot carry the write AND its verification, nothing is written.",
                  "Apply needs TWO READ grants and ONE WRITE grant; they are requested only after you type the phrase below."]
        if view.cap_too_small:
            lines.append(f"WARNING: the simulated transport limit ({view.cap}) is below the {view.apply_budget} packets an apply needs: "
                         f"expect the apply to be REFUSED before any AA 23 is sent.")
        typed = self.dialogs.ask_typed_phrase("Apply to simulated device", "\n".join(lines), expected)
        if typed is None:
            self._say("Apply cancelled: nothing was sent.")
            return
        result = self.workflow.apply(typed, self._token())
        self._banner = result
        self._message = ""
        self.refresh()

    def _set_cap(self) -> None:
        self.workflow.set_cap(self.cap_box.currentData())
        self._say("Simulated transport limit changed. It applies to every session opened from now on (simulation only).")

    def _arm(self) -> None:
        self.workflow.arm_fault(self.fault_box.currentData())
        self._say("Fault armed for the next matching operation." if self.fault_box.currentData() else "No fault armed.")

    def _on_reset(self) -> None:
        self.workflow.reset_simulation()
        self._banner = None
        self.fault_box.setCurrentIndex(0)
        self.cap_box.setCurrentIndex(self.cap_box.findData(self.workflow.cap))
        self._say("Simulation reset: a brand-new synthetic keyboard. This is not a hardware restore.")

    # ------------------------------------------------------------------------------------------------------ display
    def refresh(self) -> None:
        wf, st = self.workflow, self.workflow.status()
        for key, text, level in (("connection", st.connection, st.connection_level), ("sync", st.sync, st.sync_level),
                                 ("verification", st.verification, st.verification_level)):
            self.chips[key].setText(text)
            set_level(self.chips[key], level)
        self.last_read.setText(f"Last read: {st.last_read}")
        self.connect_btn.setText("Disconnect" if st.state in _LIVE else "Connect")
        live = st.state in _LIVE
        self.read_btn.setEnabled(live)
        self.review_btn.setEnabled(live)
        view = wf.review_view
        self.apply_btn.setEnabled(view is not None and view.changes_anything)
        self.packets.setMaximum(max(1, st.session_budget))
        self.packets.setValue(min(st.session_packets, max(1, st.session_budget)))
        self.packets_label.setText(
            (f"Last session: {st.session_kind}, {st.session_packets} of {st.session_budget} budgeted packets sent (transport granted "
             f"{st.session_limit}). It is closed; the next action opens a new one." if st.session_kind
             else f"No session yet. Budgets: Read {READ_PACKETS}, Review {READ_PACKETS}, Apply {APPLY_PACKETS}; each action opens its own.")
            + f" Simulated transport limit: {st.cap}.")
        self.cap_box.setCurrentIndex(self.cap_box.findData(st.cap))
        self.fault_box.setCurrentIndex(self.fault_box.findData(st.armed_fault))
        self._fill_differences(view)
        self._fill_apply(view, st)

    def _fill_apply(self, view, st) -> None:
        if view is None:
            self.summary.setText("")
        else:
            n = view.will_change
            text = (f"{view.source} snapshot captured at {time.strftime('%H:%M:%S', time.localtime(view.captured_at))}. "
                    + (f"{n} key{'s' if n != 1 else ''} would change ({', '.join(view.changed_keys)}). Digest {view.digest}."
                       if n else "Nothing to apply: the writable keys already match."))
            if view.cap_too_small and n:
                text += (f" Simulated transport limit {view.cap} is below the {view.apply_budget} packets an apply needs: it would be "
                         f"refused before any AA 23.")
            self.summary.setText(text)
        self.plan_note.setText(st.plan_note)
        b = self._banner
        if b is None:
            self.banner_head.setText("")
            self.banner_head.setVisible(False)
            self.banner_detail.setText("")
        else:
            self.banner_head.setVisible(True)
            self.banner_head.setText(b.headline)
            set_level(self.banner_head, {"ok": "ok", "warn": "warn", "bad": "bad"}.get(b.severity, "idle"))
            self.banner_detail.setText(b.detail)
        self.message.setText(self._message)

    def _fill_differences(self, view) -> None:
        wf = self.workflow
        self.table.setRowCount(0)
        if view is not None:
            for r in view.rows:
                verdict = r.kind.value if not (r.kind is RowKind.NOT_WRITABLE and r.proposed == r.current) else "not writable (policy), already equal"
                self._add_row(r.key_id, "confirmed" if r.mapping is MappingStatus.CONFIRMED else "capture-supported", r.current, r.proposed,
                              r.target if r.writable else None, verdict, bold=r.kind is RowKind.WILL_CHANGE)
            self.empty.setText("")
            self.empty.setVisible(False)
            self.footer.setText(f"{view.unmapped_preserved} of {view.unmapped_total} unmapped LEDs are preserved from the fresh read (never edited). "
                                "Only Esc, A and S are write-eligible; every other mapped key is shown but never written.")
            return
        colors = wf.device_colors
        if colors is None:
            self.empty.setVisible(True)
            self.empty.setText("Nothing to compare yet. Connect, then Read Device or Review changes (both are explicit, authorized simulated reads).")
            self.footer.setText("Unmapped LEDs are always preserved from a fresh read; nothing is invented for unknown LEDs.")
            return
        self.empty.setVisible(True)
        self.empty.setText("Device colours as last read. Press Review changes to see what the current scene would write.")
        scene = self.preview.key_colors(self.session.display_scene)
        for m in sorted(wf.profile.mappings, key=lambda m: m.led_index):
            self._add_row(m.key_id, "confirmed" if m.physically_confirmed else "capture-supported", colors[m.key_id], scene.get(m.key_id), None,
                          "review to compare")
        self.footer.setText("Unmapped LEDs are always preserved from a fresh read; nothing is invented for unknown LEDs.")

    def _add_row(self, key, mapping, device, scene, target, verdict, bold=False) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        cells = [(key, None), (mapping, None), (hex_text(device), device), (hex_text(scene) if scene else "-", scene),
                 (hex_text(target) if target else "-", target), (verdict, None)]
        for col, (text, colour) in enumerate(cells):
            item = QTableWidgetItem(text)
            if colour is not None:
                item.setBackground(QColor(*colour))
                item.setForeground(QColor("#000000" if sum(colour) > 380 else "#ffffff"))
            elif bold and col in (0, 5):
                f = item.font()
                f.setBold(True)
                item.setFont(f)
                item.setForeground(QColor(theme.ACCENT))
            item.setTextAlignment(Qt.AlignCenter if colour is not None else Qt.AlignVCenter | Qt.AlignLeft)
            self.table.setItem(row, col, item)

    def shutdown(self) -> None:
        self.workflow.close()
