"""KeyboardWidget: draws the visual layout and the software preview, and turns clicks into selection changes.

Geometry comes from the layout (key units) via gui.geometry; colours come from the PreviewController (engine); selection lives in the
EditorSession. The widget decides nothing about LEDs or hardware: it asks the device profile whether a key has an RGB mapping, and
only draws that fact (solid vs dashed outline, confidence dot). Every key is drawn, mapped or not; the knob is a separate element.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from src.app import EditorSession, PreviewController
from src.devices import Confidence

from . import theme
from .geometry import CASE_PAD, KEY_INSET, ViewTransform, fit_transform, hit_test, padded, rect_px


def _text_color(rgb) -> QColor:
    r, g, b = rgb
    return QColor("#0b0d10") if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else QColor("#f2f4f7")


class KeyboardWidget(QWidget):
    key_pressed = Signal(str)             # a click while `simulate_presses` is on: a SIMULATED press (preview only, nothing is read or sent)

    def __init__(self, session: EditorSession, preview: PreviewController, parent=None):
        super().__init__(parent)
        self.session, self.preview = session, preview
        self.simulate_presses = False         # off: clicks select keys; on: clicks report simulated presses instead
        self._colors: dict = {}
        self.setMouseTracking(True)
        self.setMinimumSize(560, 250)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setFocusPolicy(Qt.StrongFocus)
        self.refresh()

    def sizeHint(self) -> QSize:
        return QSize(1000, 430)

    # --- state -----------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        """Full refresh (structure, selection or scene changed): recompute every colour and repaint everything."""
        self._colors = self.preview.key_colors(self.session.display_scene)
        self.update()

    def refresh_colors(self) -> dict:
        """Animation refresh: recompute colours and schedule a repaint of ONLY the keys whose colour changed (a few small rectangles).
        Returns the new {key_id: rgb} so callers need not compute it twice."""
        new = self.preview.key_colors(self.session.display_scene)
        old, self._colors = self._colors, new
        for key_id, colour in new.items():
            if old.get(key_id) != colour:
                self.update(self.key_rect(key_id).adjusted(-4, -4, 4, 4).toAlignedRect())      # margin covers the selection outline
        return new

    @property
    def layout_(self):
        return self.session.profile.layout

    def transform(self) -> ViewTransform:
        return fit_transform(self.layout_.bounds, self.width(), self.height())

    def key_at(self, x: float, y: float):
        return hit_test(self.layout_.keys, self.transform(), x, y)

    def key_rect(self, key_id: str) -> QRectF:
        k = self.layout_.key(key_id)
        return QRectF(*rect_px(self.transform(), k.x, k.y, k.width, k.height, KEY_INSET))

    def displayed_color(self, key_id: str):
        """The preview colour of a key, or None if it has no RGB mapping (then it has no colour to show)."""
        return self._colors.get(self.session.profile.mapping(key_id).key_id) if self.session.profile.has_mapping(key_id) else None

    def tooltip_for(self, key_id: str) -> str:
        p = self.session.profile
        if not p.has_mapping(key_id):
            return f"{key_id}\nNo RGB mapping: visible only, not editable"
        m = p.mapping(key_id)
        level = {Confidence.PHYSICALLY_CONFIRMED: "physically confirmed (user-reported)", Confidence.CAPTURE_SUPPORTED: "capture-supported, not physically confirmed",
                 Confidence.UNVERIFIED: "unverified"}[m.confidence]
        return f"{m.key_id}\nLED {m.led_index}, buffer offset {m.buffer_offset}\n{level}"

    # --- painting --------------------------------------------------------------------------------------------
    def paintEvent(self, event) -> None:
        clip = QRectF(event.rect())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.fillRect(self.rect(), QColor(theme.BG))
        t = self.transform()
        x0, y0, x1, y1 = padded(self.layout_.bounds, CASE_PAD)
        (l, tp), (r, b) = t.to_px(x0, y0), t.to_px(x1, y1)
        p.setPen(QPen(QColor(theme.CASE_BORDER), 1.5))
        p.setBrush(QColor(theme.CASE))
        p.drawRoundedRect(QRectF(l, tp, r - l, b - tp), 0.3 * t.scale, 0.3 * t.scale)
        selected = set(self.session.selection)
        for k in self.layout_.keys:
            if clip.intersects(QRectF(*rect_px(t, k.x, k.y, k.width, k.height, KEY_INSET)).adjusted(-4, -4, 4, 4)):
                self._paint_key(p, t, k, k.key_id in selected)         # keys outside the dirty rectangle are not repainted
        for e in self.layout_.elements:
            self._paint_element(p, t, e)
        p.end()

    def _paint_key(self, p: QPainter, t: ViewTransform, k, selected: bool) -> None:
        rect = QRectF(*rect_px(t, k.x, k.y, k.width, k.height, KEY_INSET))
        radius = 0.11 * t.scale
        color = self.displayed_color(k.key_id)
        if color is None:                                                    # unmapped: flat, dim, dashed
            pen = QPen(QColor(theme.UNMAPPED_BORDER), 1.2, Qt.DashLine)
            fill, text = QColor(theme.UNMAPPED_FILL), QColor(theme.UNMAPPED_TEXT)
        else:                                                                # mapped: shows the LED colour, solid outline
            pen = QPen(QColor(theme.MAPPED_BORDER), 1.2)
            fill, text = QColor(*color), _text_color(color)
        p.setPen(pen)
        p.setBrush(fill)
        p.drawRoundedRect(rect, radius, radius)
        if color is not None:                                                # confidence dot (top-right)
            m = self.session.profile.mapping(k.key_id)
            dot = QColor(theme.OK if m.confidence is Confidence.PHYSICALLY_CONFIRMED else theme.WARN)
            d = 0.075 * t.scale
            p.setPen(Qt.NoPen)
            p.setBrush(dot)
            p.drawEllipse(QPointF(rect.right() - 0.17 * t.scale, rect.top() + 0.17 * t.scale), d, d)
        self._paint_label(p, rect, k.label or k.key_id, text, t.scale)
        if selected:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(theme.ACCENT), max(2.5, 0.07 * t.scale)))
            p.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), radius, radius)
            p.setPen(QPen(QColor("#ffffff"), 1.2))
            p.drawRoundedRect(rect.adjusted(2, 2, -2, -2), radius * 0.7, radius * 0.7)

    @staticmethod
    def _paint_label(p: QPainter, rect: QRectF, text: str, color: QColor, scale: float) -> None:
        font = QFont("Segoe UI")
        size = max(6.0, 0.27 * scale)
        font.setPixelSize(int(size))
        fm = QFontMetricsF(font)
        while size > 6 and fm.horizontalAdvance(text) > rect.width() * 0.88:      # shrink long legends to fit the key
            size -= 1
            font.setPixelSize(int(size))
            fm = QFontMetricsF(font)
        p.setFont(font)
        p.setPen(color)
        p.drawText(rect, Qt.AlignCenter, text)

    @staticmethod
    def _paint_element(p: QPainter, t: ViewTransform, e) -> None:
        rect = QRectF(*rect_px(t, e.x, e.y, e.width, e.height))
        if e.kind == "knob":
            g = QRadialGradient(rect.center() - QPointF(rect.width() * 0.15, rect.height() * 0.2), rect.width() * 0.7)
            g.setColorAt(0, QColor("#4a4e57"))
            g.setColorAt(1, QColor("#14161a"))
            p.setPen(QPen(QColor("#5b616c"), 1.5))
            p.setBrush(QBrush(g))
            p.drawEllipse(rect)
            c = rect.center()
            p.setPen(QPen(QColor("#9aa1ad"), max(1.5, 0.04 * t.scale), Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(c.x(), c.y() - rect.height() * 0.38), QPointF(c.x(), c.y() - rect.height() * 0.12))
        else:
            p.setPen(QPen(QColor(theme.UNMAPPED_BORDER), 1.2, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(rect, 0.1 * t.scale, 0.1 * t.scale)

    # --- mouse -----------------------------------------------------------------------------------------------
    def mousePressEvent(self, ev) -> None:
        if ev.button() != Qt.LeftButton:
            return
        pos = ev.position()
        additive = bool(ev.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier))
        hit = self.key_at(pos.x(), pos.y())
        if self.simulate_presses:
            if hit is not None:
                self.key_pressed.emit(hit)          # the selection is left alone while simulating
            return
        if hit is not None:
            self.session.select_key(hit, additive)
        elif not additive:
            self.session.clear_selection()

    def event(self, ev) -> bool:
        if ev.type() == QEvent.ToolTip:
            hit = self.key_at(ev.pos().x(), ev.pos().y())
            if hit is None:
                QToolTip.hideText()
            else:
                QToolTip.showText(ev.globalPos(), self.tooltip_for(hit), self)
            return True
        return super().event(ev)
