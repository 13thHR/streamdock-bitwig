"""Editor panel for the currently-selected control.

Shows different editors for buttons (LCD keys, touch keys, swipes) and rotary
encoders (including the coarse / medium / fine refinement). Edits write straight
back into the :class:`~app.config.AppConfig` and emit :attr:`config_changed`.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..config import (
    AppConfig,
    ButtonMap,
    EncoderMap,
    ICON_CHOICES,
    LEVEL_COARSE,
    LEVEL_FINE,
    LEVEL_MEDIUM,
    LEVEL_NAMES,
)

ROLE_CHOICES = ["", "play", "stop", "rec", "loop", "overdub", "click"]


class ColorButton(QPushButton):
    """A button that opens a colour picker and shows the chosen colour."""

    color_changed = Signal(str)

    def __init__(self, color: str = "#3c3c46", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._color = color
        self.clicked.connect(self._pick)
        self._update()

    def _update(self) -> None:
        self.setText(self._color)
        self.setStyleSheet(
            f"background: {self._color}; color: #ffffff; "
            "border: 1px solid #777; border-radius: 4px; padding: 4px;"
        )

    def _pick(self) -> None:
        color = QColorDialog.getColor(QColor(self._color), self)
        if color.isValid():
            self._color = color.name()
            self._update()
            self.color_changed.emit(self._color)

    def get_color(self) -> str:
        return self._color

    def set_color(self, color: str) -> None:
        self._color = color
        self._update()


class MappingPanel(QWidget):
    config_changed = Signal()

    def __init__(self, config: AppConfig, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.config = config
        self._control_id: Optional[str] = None
        self._loading = False
        self._build()

    # ---- construction --------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        # The field descriptions and the control title are plain QLabels:
        # the main window's dark theme styles the inputs and group boxes
        # but leaves these on the default palette, i.e. black text that
        # disappears on the dark drawer. Mid-gray keeps them readable
        # without shouting like the group titles.
        self.setStyleSheet("QLabel { color: #9a9aa2; }")
        self.title = QLabel("Select a control on the deck")
        self.title.setStyleSheet("font-size: 15px; font-weight: bold;")
        root.addWidget(self.title)

        root.addWidget(self._build_osc_group())

        self._button_group = self._build_button_group()
        self._encoder_group = self._build_encoder_group()
        root.addWidget(self._button_group)
        root.addWidget(self._encoder_group)
        root.addStretch(1)

    def _build_osc_group(self) -> QGroupBox:
        """Global OSC endpoint settings (where 'osc' mode controls are sent)."""
        group = QGroupBox("DrivenByMoss OSC endpoint")
        form = QFormLayout(group)

        self.osc_host = QLineEdit()
        self.osc_host.textChanged.connect(self._on_osc_settings)
        self.osc_host.setToolTip(
            "Where the app SENDS OSC commands. Same machine as Bitwig → "
            "127.0.0.1.")
        form.addRow("Moss host", self.osc_host)

        self.osc_port = self._spin(0, 65535)
        self.osc_port.setToolTip(
            "Moss's \"Port to receive on\" setting. The app sends commands "
            "here — keep both sides equal.")
        form.addRow("Moss receive port", self.osc_port)

        self.osc_listen = self._spin(0, 65535)
        self.osc_listen.setToolTip(
            "Port the app LISTENS on for Moss state feedback (play/rec/…). "
            "Set Moss's \"Port to send to\" to this number.")
        form.addRow("App feedback port", self.osc_listen)

        self.osc_max = self._spin(1, 32767)
        self.osc_max.setToolTip(
            "Moss's \"Value resolution\" (Low = 128, Medium = 1024, High = "
            "16384). Encoder values are sent in the range 0 .. (value - 1), "
            "exactly what Moss accepts; anything above it is clamped with a "
            "\"Value must be <= range - 1\" warning.")
        form.addRow("Value max", self.osc_max)

        self.osc_port.valueChanged.connect(self._on_osc_settings)
        self.osc_listen.valueChanged.connect(self._on_osc_settings)
        self.osc_max.valueChanged.connect(self._on_osc_settings)

        self._loading = True
        self.osc_host.setText(self.config.osc_host)
        self.osc_port.setValue(self.config.osc_port)
        self.osc_listen.setValue(self.config.osc_listen_port)
        self.osc_max.setValue(self.config.osc_max_value)
        self._loading = False
        return group

    def _on_osc_settings(self) -> None:
        if self._loading:
            return
        self.config.osc_host = self.osc_host.text().strip() or "127.0.0.1"
        self.config.osc_port = self.osc_port.value()
        self.config.osc_listen_port = self.osc_listen.value()
        self.config.osc_max_value = self.osc_max.value()
        self.config_changed.emit()

    def _on_enc_mode_changed(self, mode: str) -> None:
        is_cc = mode == "cc"
        is_osc = mode == "osc"
        is_sim = mode == "sim"
        self.enc_cc.setEnabled(is_cc)
        self.coarse.setEnabled(is_cc)
        self.medium.setEnabled(is_cc)
        self.fine.setEnabled(is_cc)
        self.enc_osc.setEnabled(is_osc)
        self.enc_sim.setEnabled(is_sim)
        self.enc_label.setEnabled(is_sim)

    def _build_button_group(self) -> QGroupBox:
        group = QGroupBox("Button / key")
        form = QFormLayout(group)

        self.mode = QComboBox()
        self.mode.addItems(["note", "cc", "none", "page_prev", "page_next",
                            "range_prev", "range_next", "osc", "keys",
                            "bank_up", "bank_down"])
        self.mode.currentTextChanged.connect(self._on_mode_changed)
        form.addRow("Mode", self.mode)

        self.channel = self._spin(0, 15)
        form.addRow("MIDI channel", self.channel)

        self.note = self._spin(0, 127)
        self.note_row = form.rowCount()
        form.addRow("Note", self.note)

        self.velocity = self._spin(1, 127)
        form.addRow("Velocity", self.velocity)

        self.cc = self._spin(0, 127)
        form.addRow("CC number", self.cc)

        self.press_value = self._spin(0, 127)
        form.addRow("CC on press", self.press_value)

        self.release_value = self._spin(0, 127)
        form.addRow("CC on release", self.release_value)

        self.label_edit = QLineEdit()
        self.label_edit.textChanged.connect(self._on_change)
        form.addRow("Label", self.label_edit)

        self.color_btn = ColorButton()
        self.color_btn.color_changed.connect(self._on_change)
        form.addRow("Colour", self.color_btn)

        self.role = QComboBox()
        self.role.addItems(ROLE_CHOICES)
        self.role.currentTextChanged.connect(self._on_change)
        form.addRow("Role", self.role)

        self.icon = QComboBox()
        for choice in ICON_CHOICES:
            self.icon.addItem(choice.title() if choice else "—", choice)
        self.icon.currentIndexChanged.connect(self._on_change)
        form.addRow("Icon", self.icon)

        self.osc_addr = QLineEdit()
        self.osc_addr.textChanged.connect(self._on_change)
        form.addRow("OSC address", self.osc_addr)

        self.osc_arg = self._spin(-1, 127)
        form.addRow("OSC arg (-1 = none)", self.osc_arg)

        self.keys_edit = QLineEdit()
        self.keys_edit.setPlaceholderText("e.g. f  or  ctrl+shift+a")
        self.keys_edit.textChanged.connect(self._on_change)
        self.keys_edit.setToolTip(
            "Keyboard combo typed when the key is pressed (mode \"keys\"). "
            "Bitwig is brought to the front first; the combo is dropped if "
            "Bitwig isn't running. Assign the combo in Bitwig under "
            "Dashboard → Settings → Shortcuts.")
        form.addRow("Keyboard combo", self.keys_edit)

        for w in (self.channel, self.note, self.velocity, self.cc,
                  self.press_value, self.release_value, self.osc_arg):
            w.valueChanged.connect(self._on_change)
        return group

    def _build_encoder_group(self) -> QGroupBox:
        group = QGroupBox("Rotary encoder")
        form = QFormLayout(group)

        self.enc_mode = QComboBox()
        self.enc_mode.addItems(["cc", "osc", "sim", "none"])
        self.enc_mode.currentIndexChanged.connect(self._on_enc_mode_changed)
        self.enc_mode.currentIndexChanged.connect(self._on_change)
        form.addRow("Mode", self.enc_mode)

        self.enc_osc = QLineEdit()
        self.enc_osc.textChanged.connect(self._on_change)
        form.addRow("OSC address", self.enc_osc)

        self.enc_sim = QLineEdit()
        self.enc_sim.setPlaceholderText("ctrl_wheel / ctrl_alt_wheel / …")
        self.enc_sim.textChanged.connect(self._on_change)
        self.enc_sim.setToolTip(
            "Sim-mode function: modifier tokens joined by \"_\", action last "
            "(\"wheel\" or \"arrows\"). E.g. ctrl_wheel (zoom), shift_wheel "
            "(vertical scroll), ctrl_alt_wheel (resize tracks), alt_wheel "
            "(horizontal scroll). Modifiers may combine (ctrl_alt_wheel "
            "holds Ctrl and Alt). Turning the knob simulates that Bitwig "
            "shortcut instead of sending OSC/MIDI.")
        form.addRow("Sim function", self.enc_sim)

        self.enc_label = QLineEdit()
        self.enc_label.textChanged.connect(self._on_change)
        self.enc_label.setToolTip(
            "Description drawn on the pad above the knob (sim mode).")
        form.addRow("Pad description", self.enc_label)

        self.enc_channel = self._spin(0, 15)
        form.addRow("MIDI channel", self.enc_channel)

        self.enc_cc = self._spin(0, 127)
        form.addRow("CC number", self.enc_cc)

        self.coarse = self._spin(1, 127)
        form.addRow("Coarse step", self.coarse)

        self.medium = self._spin(1, 127)
        form.addRow("Medium step", self.medium)

        self.fine = self._spin(1, 127)
        form.addRow("Fine step", self.fine)

        self.enc_level = QComboBox()
        for lvl in (LEVEL_COARSE, LEVEL_MEDIUM, LEVEL_FINE):
            self.enc_level.addItem(LEVEL_NAMES[lvl], lvl)
        self.enc_level.currentIndexChanged.connect(self._on_change)
        form.addRow("Refinement", self.enc_level)

        self.enc_value = self._spin(0, 127)
        form.addRow("Current value", self.enc_value)

        self.invert = QCheckBox("Reverse direction")
        self.invert.toggled.connect(self._on_change)
        form.addRow(self.invert)

        for w in (self.enc_channel, self.enc_cc, self.coarse, self.medium,
                  self.fine, self.enc_value):
            w.valueChanged.connect(self._on_change)
        return group

    def _spin(self, lo: int, hi: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(lo, hi)
        return spin

    # ---- control selection --------------------------------------------
    def set_control(self, control_id: str) -> None:
        self._control_id = control_id
        self._load()

    def reload(self) -> None:
        """Re-load the currently-selected control (e.g. after a page switch)."""
        if self._control_id is not None:
            self._load()

    def _is_encoder(self) -> bool:
        return self._control_id is not None and self._control_id.startswith("knob")

    def _is_swipe(self) -> bool:
        return self._control_id is not None and self._control_id.startswith("swipe")

    def _button_store(self) -> dict:
        """The dict holding the currently-selected button / swipe mapping."""
        return self.config.swipes if self._is_swipe() else self.config.buttons

    def _load(self) -> None:
        if self._control_id is None:
            return
        self._loading = True
        try:
            if self._is_encoder():
                self.title.setText(self._control_id.replace("_", " ").title())
                self._button_group.setVisible(False)
                self._encoder_group.setVisible(True)
                em = self.config.encoders[self._control_id]
                self.enc_channel.setValue(em.channel)
                self.enc_cc.setValue(em.control)
                self.coarse.setValue(em.coarse)
                self.medium.setValue(em.medium)
                self.fine.setValue(em.fine)
                self.enc_level.setCurrentIndex(em.level - 1)
                self.enc_value.setValue(em.value)
                self.invert.setChecked(em.invert)
                self.enc_mode.setCurrentText(em.mode)
                self.enc_osc.setText(em.osc_address)
                self.enc_sim.setText(em.sim)
                self.enc_label.setText(em.label)
            else:
                self.title.setText(self._control_id.replace("_", " ").title())
                self._button_group.setVisible(True)
                self._encoder_group.setVisible(False)
                bm = self._button_store().get(self._control_id)
                if bm is None:
                    return
                self.mode.setCurrentText(bm.mode)
                self.channel.setValue(bm.channel)
                self.note.setValue(bm.note)
                self.velocity.setValue(bm.velocity)
                self.cc.setValue(bm.control)
                self.press_value.setValue(bm.press_value)
                self.release_value.setValue(bm.release_value)
                self.label_edit.setText(bm.label)
                self.color_btn.set_color(bm.color)
                self.role.setCurrentText(bm.role)
                self.icon.setCurrentIndex(
                    ICON_CHOICES.index(bm.icon)
                    if bm.icon in ICON_CHOICES else 0)
                self.osc_addr.setText(bm.osc_address)
                self.osc_arg.setValue(bm.osc_arg
                                      if bm.osc_arg is not None else -1)
                self.keys_edit.setText(bm.keys)
                self._on_mode_changed(bm.mode)
        finally:
            self._loading = False

    def _on_mode_changed(self, mode: str) -> None:
        is_note = mode == "note"
        is_cc = mode == "cc"
        is_osc = mode == "osc"
        is_keys = mode == "keys"
        self.note.setEnabled(is_note)
        self.velocity.setEnabled(is_note)
        self.cc.setEnabled(is_cc)
        self.press_value.setEnabled(is_cc)
        self.release_value.setEnabled(is_cc)
        self.osc_addr.setEnabled(is_osc)
        self.osc_arg.setEnabled(is_osc)
        self.keys_edit.setEnabled(is_keys)

    # ---- write back ----------------------------------------------------
    def _on_change(self) -> None:
        if self._loading or self._control_id is None:
            return
        if self._is_encoder():
            em = self.config.encoders.get(self._control_id)
            if em is None:
                return
            em.channel = self.enc_channel.value()
            em.control = self.enc_cc.value()
            em.coarse = self.coarse.value()
            em.medium = self.medium.value()
            em.fine = self.fine.value()
            em.level = self.enc_level.currentData() or LEVEL_MEDIUM
            em.value = self.enc_value.value()
            em.invert = self.invert.isChecked()
            em.mode = self.enc_mode.currentText()
            em.osc_address = self.enc_osc.text().strip()
            em.sim = self.enc_sim.text().strip()
            if em.mode == "sim":
                # Only sim mode uses the encoder's own label (as the pad
                # description); cc/osc labels come from the knob ranges.
                em.label = self.enc_label.text().strip()
        else:
            bm = self._button_store().get(self._control_id)
            if bm is None:
                return
            bm.mode = self.mode.currentText()
            bm.channel = self.channel.value()
            bm.note = self.note.value()
            bm.velocity = self.velocity.value()
            bm.control = self.cc.value()
            bm.press_value = self.press_value.value()
            bm.release_value = self.release_value.value()
            bm.label = self.label_edit.text()
            bm.color = self.color_btn.get_color()
            bm.role = self.role.currentText()
            bm.icon = self.icon.currentData() or ""
            bm.osc_address = self.osc_addr.text().strip()
            bm.osc_arg = (None if self.osc_arg.value() < 0
                          else self.osc_arg.value())
            bm.keys = self.keys_edit.text().strip()
        self.config_changed.emit()