"""Visual replica of the StreamDock N4 (the app's main view).

Laid out like the hardware: top row key_10..14, bottom row key_5..9, the
four touch-strip pads (key_1..4, wider than tall like the physical
176x112 strip keys), the swipe zones, and four drawn knob rings.
Clicking a control emits :attr:`control_selected` with its control id
(``key_5``, ``knob_1``, ``swipe_left``, ...).
"""
from __future__ import annotations

import math
from typing import Dict, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..config import AppConfig, LEVEL_NAMES
from ..display import key_face

LCD_BTN = 96
TOUCH_BTN = 120          # pads are wider than tall, like the hardware
TOUCH_BTN_H = 76
KNOB = 88

CHASSIS_BG = "#0d0d10"
CHASSIS_RIM = "#2a2a30"
ORANGE = "#ff610c"
ORANGE_HOVER = "#ff8a3d"
RIM_IDLE = "#55555f"
TEXT = "#eaeaf0"
TEXT_DIM = "#9a9aa2"


def pil_to_qpixmap(img) -> QPixmap:
    # Faces are RGBA (rounded corners are alpha-masked); Qt blends the
    # transparency over the chassis.
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    data = img.tobytes("raw", "RGBA")
    qimg = QImage(data, img.width, img.height, img.width * 4,
                  QImage.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())


class KnobRing(QWidget):
    """A drawn rotary knob: ring + pointer at the encoder's value."""

    clicked = Signal(str)

    def __init__(self, knob_id: str, config: AppConfig,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.knob_id = knob_id
        self.config = config
        self.selected = False
        self.setFixedSize(KNOB, KNOB)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(f"Knob {knob_id.split('_')[1]} - click to map")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.knob_id)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        em = self.config.encoders.get(self.knob_id)
        cx = self.width() / 2
        cy = cx - 5
        r = 26
        p.setBrush(QColor("#1c1c22"))
        p.setPen(QPen(QColor(ORANGE if self.selected else RIM_IDLE), 3))
        p.drawEllipse(QPointF(cx, cy), r, r)
        # Pointer at the encoder value (0..127 -> -135..+135 degrees).
        value = em.value if em is not None else 0
        ang = math.radians(-135 + 270 * (value / 127.0) - 90)
        p.setPen(QPen(QColor(TEXT), 3, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx, cy),
                   QPointF(cx + math.cos(ang) * (r - 7),
                           cy + math.sin(ang) * (r - 7)))
        # Knob number + refinement level under the ring.
        num = self.knob_id.split("_")[1]
        level = LEVEL_NAMES.get(em.level, "?") if em is not None else "?"
        font = p.font()
        font.setPointSizeF(8.5)
        p.setFont(font)
        p.setPen(QColor(TEXT_DIM))
        p.drawText(QRectF(0, self.height() - 19, self.width(), 17),
                   Qt.AlignCenter, f"{num} · {level}")
        p.end()


class DeviceView(QWidget):
    control_selected = Signal(str)

    def __init__(self, config: AppConfig, state=None,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.config = config
        # Live feedback state (by reference): the pad read-outs show Moss's
        # dB strings from it, so the preview matches the hardware.
        self.state = state
        # Optional SpectrumEngine (the main window wires it in): the
        # spectrum-zone pads mirror the LED meters, just like the deck.
        self.spectrum = None
        self._selected: Optional[str] = None
        self._key_buttons: Dict[str, QPushButton] = {}
        self._knob_rings: Dict[str, KnobRing] = {}
        self._build()
        self.refresh()

    # ---- construction --------------------------------------------------
    def _build(self) -> None:
        # The chassis: a dark rounded frame around the hardware layout.
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(
            f"DeviceView {{ background: {CHASSIS_BG}; "
            f"border: 2px solid {CHASSIS_RIM}; border-radius: 16px; }}")
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(14)

        # LCD grid: 2 rows x 5 cols. On the physical N4 the top row is
        # key_10..key_14 and the bottom row is key_5..key_9 (the SDK groups
        # input codes 0x01-0x05 onto KEY_10..14 and 0x06-0x0A onto KEY_5..9),
        # so lay the preview out to match the deck.
        grid = QGridLayout()
        grid.setSpacing(8)
        lcd_order = ([f"key_{i}" for i in range(10, 15)]
                     + [f"key_{i}" for i in range(5, 10)])
        for idx, key_id in enumerate(lcd_order):
            row, col = divmod(idx, 5)
            grid.addWidget(self._make_key_button(key_id), row, col)
        grid_row = QHBoxLayout()
        grid_row.addStretch(1)
        grid_row.addLayout(grid)
        grid_row.addStretch(1)
        root.addLayout(grid_row)
        root.addStretch(1)

        # Touch strip: the four pads (wide, like the hardware strip keys),
        # flanked by the swipe zones (the strip gesture).
        touch = QHBoxLayout()
        touch.setSpacing(8)
        touch.addStretch(1)
        touch.addWidget(self._make_text_button("swipe_left", "<  Swipe"))
        touch.addSpacing(6)
        for i in range(1, 5):
            touch.addWidget(self._make_key_button(f"key_{i}"))
        touch.addSpacing(6)
        touch.addWidget(self._make_text_button("swipe_right", "Swipe  >"))
        touch.addStretch(1)
        root.addLayout(touch)
        root.addStretch(1)

        # Knob rings.
        enc = QHBoxLayout()
        enc.setSpacing(10)
        enc.addStretch(1)
        for i in range(1, 5):
            ring = KnobRing(f"knob_{i}", self.config)
            ring.clicked.connect(self._select)
            self._knob_rings[f"knob_{i}"] = ring
            enc.addWidget(ring)
        enc.addStretch(1)
        root.addLayout(enc)
        root.addStretch(1)

    def _make_key_button(self, key_id: str) -> QPushButton:
        btn = QPushButton()
        touch = key_id in ("key_1", "key_2", "key_3", "key_4")
        btn.setFixedSize(TOUCH_BTN if touch else LCD_BTN,
                         TOUCH_BTN_H if touch else LCD_BTN)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setStyleSheet(self._button_style(False))
        btn.clicked.connect(lambda _=False, k=key_id: self._select(k))
        self._key_buttons[key_id] = btn
        return btn

    def _make_text_button(self, control_id: str, text: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setFixedSize(84, 40)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setStyleSheet(self._button_style(False))
        btn.clicked.connect(lambda _=False, c=control_id: self._select(c))
        self._key_buttons[control_id] = btn
        return btn

    @staticmethod
    def _button_style(selected: bool) -> str:
        rim = ORANGE if selected else CHASSIS_RIM
        return (
            f"QPushButton {{ border: 2px solid {rim}; border-radius: 12px; "
            f"background: #000000; color: {TEXT}; padding: 0px; }}"
            f"QPushButton:hover {{ border-color: {ORANGE_HOVER}; }}"
        )

    # ---- selection -----------------------------------------------------
    def _select(self, control_id: str) -> None:
        self._selected = control_id
        self._apply_selection_styles()
        self.control_selected.emit(control_id)

    def _apply_selection_styles(self) -> None:
        for cid, btn in self._key_buttons.items():
            btn.setStyleSheet(self._button_style(cid == self._selected))
        for cid, ring in self._knob_rings.items():
            ring.selected = cid == self._selected
            ring.update()

    def select(self, control_id: str) -> None:
        self._selected = control_id
        self._apply_selection_styles()

    # ---- refresh -------------------------------------------------------
    def refresh(self) -> None:
        """Re-render every key face / knob ring from the config."""
        for key_id, btn in self._key_buttons.items():
            if key_id.startswith("swipe"):
                continue
            if key_id.startswith("key"):
                image = key_face(self.config, key_id, self.state,
                                 spectrum=self.spectrum)
                if image is None:
                    continue
                btn.setIcon(QIcon(pil_to_qpixmap(image)))
                btn.setIconSize(btn.size())
                btn.setText("")
        self.update_encoder_labels()

    def refresh_pads(self) -> None:
        """Re-render just the four pad icons (knob read-outs)."""
        for i in (1, 2, 3, 4):
            key_id = f"key_{i}"
            btn = self._key_buttons.get(key_id)
            if btn is None:
                continue
            image = key_face(self.config, key_id, self.state)
            if image is None:
                continue
            btn.setIcon(QIcon(pil_to_qpixmap(image)))
            btn.setIconSize(btn.size())
            btn.setText("")

    def update_encoder_labels(self) -> None:
        """Repaint the knob rings (the pointer tracks the live value)."""
        for ring in self._knob_rings.values():
            ring.update()