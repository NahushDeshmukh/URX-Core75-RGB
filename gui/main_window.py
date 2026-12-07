"""MainWindow: wires the panels to one EditorSession. Left: scenes. Centre: keyboard + preview. Right: selection, colour, layers.

This window never opens a device and sends nothing: the preview is software only (engine -> colours on screen).
Animation: a PreviewDriver (the only timer) feeds elapsed time into the PreviewController; a tick repaints only the keys whose colour
changed. Structural refreshes (`_refresh`) happen on edits, never per frame. Closing the window stops the timer.
"""
from __future__ import annotations

import random

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QDockWidget, QHBoxLayout, QLabel, QMainWindow, QScrollArea, QSplitter, QVBoxLayout, QWidget)

from src.app import EditorError, EditorSession, PreviewController

from . import theme
from .color_picker import ColorPicker
from .dialogs import Dialogs
from .effect_panel import EffectPanel
from .key_info import KeyInfo
from .keyboard_widget import KeyboardWidget
from .layer_panel import LayerPanel
from .scene_panel import ScenePanel
from .preview_driver import PreviewDriver
from .scene_toolbar import SceneToolbar
from .transport_bar import BURST_KEYS, TransportBar


class MainWindow(QMainWindow):
    def __init__(self, session: EditorSession, preview: PreviewController | None = None, dialogs: Dialogs | None = None):
        super().__init__()
        self.session = session
        self.preview = preview or PreviewController(session.profile)
        self.dialogs = dialogs or Dialogs(self)
        self.setStyleSheet(theme.STYLESHEET)
        self.resize(1560, 860)

        self.keyboard = KeyboardWidget(session, self.preview)
        self.scenes = ScenePanel(session, self.dialogs, self.confirm_discard)
        self.info = KeyInfo(session)
        self.picker = ColorPicker(session)
        self.layers = LayerPanel(session)
        self.effects = EffectPanel(session, self.dialogs)
        self.preview.attach(session)                       # a new or loaded scene restarts the animation at phase 0
        self.driver = PreviewDriver(session, self.preview, self._on_frame, parent=self)
        self.transport = TransportBar(self.preview, self.driver, self._on_frame)
        self.driver.on_state = self.transport.refresh          # Play/Pause label and status follow the timer, also when it stops by itself
        self._rng = random.Random()                        # only picks keys for "Random burst"; replaceable in tests
        self.keyboard.key_pressed.connect(self._on_simulated_press)
        self.transport.simulate.toggled.connect(self._on_simulate_toggled)
        self.transport.press_selected.clicked.connect(self._press_selected)
        self.transport.burst.clicked.connect(self._random_burst)
        self.toolbar = SceneToolbar(session, self.preview, self.save, self._refresh)
        self.addToolBar(self.toolbar)
        self.device_panel = None                           # created on first use: opening LayerLight loads no hardware module
        self.device_dock = None
        self.act_device = QAction("Device (simulated)", self)
        self.act_device.setCheckable(True)
        self.act_device.setToolTip("Simulated device panel: read, review and apply against a SIMULATED keyboard. No physical keyboard is used.")
        self.act_device.toggled.connect(self._toggle_device_panel)
        self.toolbar.addSeparator()
        self.toolbar.addAction(self.act_device)

        left = QWidget()
        left.setObjectName("sidebar")
        QVBoxLayout(left).addWidget(self.scenes)
        left.layout().setContentsMargins(0, 0, 0, 0)

        centre = QWidget()
        centre.setObjectName("root")
        cl = QVBoxLayout(centre)
        cl.setContentsMargins(14, 14, 14, 8)
        cl.addWidget(self.keyboard, 1)
        cl.addWidget(self.transport)
        legend = QLabel(f'<span style="color:{theme.OK}">●</span> physically confirmed &nbsp;&nbsp; '
                        f'<span style="color:{theme.WARN}">●</span> capture-supported &nbsp;&nbsp; '
                        f'<span style="color:{theme.MUTED}">▭</span> dashed = no RGB mapping (visible, not editable) '
                        f'&nbsp;&nbsp; Ctrl-click: multi-select')
        legend.setObjectName("muted")
        cl.addWidget(legend)

        right = QWidget()
        right.setObjectName("sidebar")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 14, 14, 14)
        rl.setSpacing(16)
        for w in (self.info, self.picker, self.layers, self.effects):
            rl.addWidget(w)
        rl.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(right)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setObjectName("sidebar")

        split = QSplitter(Qt.Horizontal)
        for w, width in ((left, 230), (centre, 900), (scroll, 410)):
            split.addWidget(w)
        split.setStretchFactor(1, 1)
        split.setSizes([230, 900, 410])
        split.setChildrenCollapsible(False)
        self.setCentralWidget(split)

        self.picker.message.connect(self.statusBar().showMessage)
        session.subscribe(self._refresh)
        session.subscribe_transient(self._on_transient)
        self._refresh()
        self.statusBar().showMessage("Software preview only: nothing is sent to the keyboard.")

    # --- refresh from state -----------------------------------------------------------------------------------
    def _refresh(self) -> None:
        self.keyboard.refresh()
        self.info.refresh(self.preview.key_colors(self.session.display_scene))
        self.picker.refresh()
        self.layers.refresh()
        self.effects.refresh()
        self.toolbar.refresh()
        self.scenes.refresh()
        self.driver.sync()
        self.transport.refresh()
        self._device_source_changed()
        mark = "*" if self.session.is_dirty else ""
        self.setWindowTitle(f"{self.session.scene.name}{mark} — LayerLight")

    def _on_frame(self) -> None:
        """One animation frame (or a reset/drag preview): repaint only changed keys and refresh the cheap read-outs."""
        colors = self.keyboard.refresh_colors()
        if self.session.selection:
            self.info.refresh(colors)
        self.transport.update_time()

    # --- simulated key presses (preview only) ------------------------------------------------------------------
    def _on_simulate_toggled(self, on: bool) -> None:
        self.keyboard.simulate_presses = on
        self.statusBar().showMessage("Simulating key presses: clicks press keys instead of selecting them. Preview only." if on else
                                     "Software preview only: nothing is sent to the keyboard.")

    def _rejection_text(self, reasons: set) -> str:
        if "masked" in reasons and "unmapped" not in reasons:
            return "That key is outside the key mask of the Key press flash layer, so it ignores presses."
        if "unmapped" in reasons and "masked" not in reasons:
            return "That key has no RGB mapping, so it cannot be pressed in the preview."
        return "Those keys have no RGB mapping or are outside the Key press flash layer's mask, so they ignore presses."

    def _report_presses(self, pressed: int, asked: int, rejections: set = frozenset()) -> None:
        if pressed:
            self.transport.refresh()
        elif not self.preview.can_press(self.session.display_scene):
            self.statusBar().showMessage("No enabled Key press flash layer: add one (Add effect) to see simulated presses.")
        elif asked:
            self.statusBar().showMessage(self._rejection_text(rejections))

    def _reasons(self, keys) -> set:
        scene = self.session.display_scene
        return {r for r in (self.preview.press_rejection(scene, k) for k in keys) if r is not None}

    def _on_simulated_press(self, key_id: str) -> None:
        self._report_presses(self.driver.press_many([key_id]), 1, self._reasons([key_id]))

    def _press_selected(self) -> None:
        keys = list(self.session.selection)
        if not keys:
            self.statusBar().showMessage("Select one or more keys first.")
            return
        self._report_presses(self.driver.press_many(keys), len(keys), self._reasons(keys))

    def _random_burst(self) -> None:
        profile = self.session.profile
        pool = [m.key_id for m in profile.mappings]
        keys = self._rng.sample(pool, min(BURST_KEYS, len(pool)))
        self._report_presses(self.driver.press_many(keys), len(keys), self._reasons(keys))

    def _on_transient(self) -> None:
        """A slider drag changed the candidate scene (no undo entry, no panel rebuild)."""
        self._on_frame()
        self.driver.sync()
        self.transport.refresh()
        self._device_source_changed()

    # --- simulated device panel (lazy) ------------------------------------------------------------------------
    def _toggle_device_panel(self, on: bool) -> None:
        if on and self.device_dock is None:
            from .device_panel import DevicePanel          # imported only now: this is the first (and only) place hardware code is loaded
            self.device_panel = DevicePanel(self.session, self.preview, self.dialogs)
            self.device_dock = QDockWidget("Device (simulated)", self)
            self.device_dock.setObjectName("deviceDock")
            self.device_dock.setFeatures(QDockWidget.DockWidgetClosable)
            self.device_dock.setWidget(self.device_panel)
            self.addDockWidget(Qt.BottomDockWidgetArea, self.device_dock)
            self.resizeDocks([self.device_dock], [400], Qt.Vertical)
            self.device_dock.visibilityChanged.connect(self._device_dock_visibility)
        if self.device_dock is not None:
            self.device_dock.setVisible(on)

    def _device_dock_visibility(self, visible: bool) -> None:
        """The user closed the dock with its X: untick the toolbar toggle (ignored while the whole window is hidden)."""
        if self.isVisible() and self.act_device.isChecked() != bool(visible):
            self.act_device.setChecked(bool(visible))

    def _device_source_changed(self) -> None:
        if self.device_panel is not None:
            self.device_panel.on_source_changed()

    # --- actions ----------------------------------------------------------------------------------------------
    def save(self) -> bool:
        try:
            self.session.save()
        except EditorError as e:
            self.dialogs.error(str(e))
            return False
        self.statusBar().showMessage(f"Saved '{self.session.scene.name}'")
        return True

    def confirm_discard(self) -> bool:
        """True if the open scene may be replaced: nothing unsaved, or the user chose Save (and it worked) or Discard."""
        if not self.session.is_dirty or not self._has_content():
            return True
        choice = self.dialogs.ask_unsaved(f"Save changes to '{self.session.scene.name}'?")
        if choice == "save":
            return self.save()
        return choice == "discard"

    def _has_content(self) -> bool:
        """An untouched new scene (no history, never saved) has nothing worth asking about."""
        return self.session.is_persisted or self.session.can_undo or self.session.can_redo

    def closeEvent(self, ev) -> None:
        if self.confirm_discard():
            self.driver.shutdown()                         # the preview timer never runs again
            if self.device_panel is not None:
                self.device_panel.shutdown()
            ev.accept()
        else:
            ev.ignore()
