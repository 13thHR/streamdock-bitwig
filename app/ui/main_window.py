"""Main application window: deck view + mapping editor + port controls."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..bridge import Bridge
from ..config import AppConfig, apply_moss_only, page_enter_osc
from ..device import _BaseDevice
from ..display import DisplayController
from ..midi import MidiBridge
from .device_view import DeviceView
from .mapping_panel import MappingPanel


class _UpdateBridge(QObject):
    """Marshals bridge updates from worker threads onto the GUI thread."""

    updated = Signal()


class MainWindow(QMainWindow):
    def __init__(
        self,
        config: AppConfig,
        midi: MidiBridge,
        device: _BaseDevice,
        bridge: Bridge,
        display: DisplayController,
        config_path: Path,
    ):
        super().__init__()
        self.config = config
        self.midi = midi
        self.device = device
        self.bridge = bridge
        self.display = display
        self.config_path = Path(config_path)
        self._last_transport = None
        self._last_active_page = self.config.active_page
        self._last_device_info = ("", "")
        self._last_encoder_snapshot = self._encoder_snapshot()
        self._page_buttons = []
        # Coalesce pad redraws: a burst of detents / feedback messages must
        # not push one image set per event (USB + Qt congestion = lag).
        self._pad_timer = QTimer(self)
        self._pad_timer.setSingleShot(True)
        self._pad_timer.setInterval(60)
        self._pad_timer.timeout.connect(self._flush_pads)
        # The spectrum zone's LED meters refresh on their own cadence; the
        # pad dirty-check filters what actually changed since the last tick.
        self._spectrum_timer = QTimer(self)
        self._spectrum_timer.setInterval(90)
        self._spectrum_timer.timeout.connect(self._flush_pads)
        # Bitwig flushes its settings file mid-session; re-read Moss's
        # action names periodically so the Custom page stays in sync.
        self._names_timer = QTimer(self)
        self._names_timer.setInterval(60_000)
        self._names_timer.timeout.connect(self.bridge.refresh_action_names)
        self._names_timer.start()
        # Only write the config back on close when something actually changed;
        # an idle instance must never overwrite the file with stale state.
        self._dirty = False

        self.setWindowTitle("StreamDock N4 → Bitwig")
        self.resize(1080, 780)
        # Dark theme so the N4 chassis reads like hardware.
        pal = self.palette()
        pal.setColor(QPalette.Window, QColor("#17171b"))
        pal.setColor(QPalette.WindowText, QColor("#eaeaf0"))
        pal.setColor(QPalette.Button, QColor("#2b2b31"))
        pal.setColor(QPalette.ButtonText, QColor("#eaeaf0"))
        pal.setColor(QPalette.Base, QColor("#101014"))
        pal.setColor(QPalette.Text, QColor("#eaeaf0"))
        self.setPalette(pal)
        # The native Windows style would paint light-grey input boxes
        # behind the light palette text (unreadable); style the editor
        # fields — the DrivenByMoss endpoint group included — dark.
        self.setStyleSheet(
            "QLineEdit, QSpinBox, QComboBox { background: #101014; "
            "color: #eaeaf0; border: 1px solid #3a3a42; border-radius: 4px; "
            "padding: 2px 4px; }"
            "QComboBox QAbstractItemView { background: #101014; "
            "color: #eaeaf0; selection-background-color: #ff610c; "
            "selection-color: #000000; }"
            "QGroupBox { color: #eaeaf0; border: 1px solid #3a3a42; "
            "border-radius: 6px; margin-top: 10px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; "
            "padding: 0 4px; }"
            "QCheckBox { color: #eaeaf0; }"
        )

        self._build()
        self._wire()
        self._apply_moss_only(self.config.moss_only, save=False)
        self._full_refresh()
        self._update_spectrum_timer()

    # ---- UI construction ----------------------------------------------
    def _build(self) -> None:
        central = QWidget()
        central.setObjectName("root")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        root.addWidget(self._build_top_bar())
        root.addWidget(self._build_page_bar())

        # The N4 replica fills the window; the mapping editor lives in a
        # side drawer toggled from the top bar.
        root.addWidget(self._build_device_view(), 1)
        root.addLayout(self._build_subpage_bar())

        self._build_mapping_dock()

        self.setStatusBar(self.statusBar())
        self._update_device_label()
        self.statusBar().showMessage("Ready")
        self._update_subpage_bar()

    def _build_top_bar(self) -> QWidget:
        bar = QWidget()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)

        self.device_label = QLabel()
        lay.addWidget(self.device_label)
        lay.addSpacing(16)

        self.moss_only_btn = QPushButton("Moss only")
        self.moss_only_btn.setCheckable(True)
        self.moss_only_btn.setChecked(self.config.moss_only)
        self.moss_only_btn.setToolTip(
            "Deck speaks DrivenByMoss OSC exclusively (no loopMIDI needed)."
        )
        self.moss_only_btn.toggled.connect(self._on_moss_only_toggled)
        lay.addWidget(self.moss_only_btn)

        # MIDI port pickers — hidden while the deck is Moss-only.
        self._midi_label_out = QLabel("MIDI out:")
        self.out_combo = QComboBox()
        self.out_combo.setMinimumWidth(180)
        self.out_combo.currentTextChanged.connect(self._on_out_port)
        self._midi_label_in = QLabel("MIDI in:")
        self.in_combo = QComboBox()
        self.in_combo.setMinimumWidth(180)
        self.in_combo.currentTextChanged.connect(self._on_in_port)
        self._refresh_btn = QPushButton("Refresh ports")
        self._refresh_btn.clicked.connect(self._refresh_ports)
        for w in (self._midi_label_out, self.out_combo, self._midi_label_in,
                  self.in_combo, self._refresh_btn):
            lay.addWidget(w)

        lay.addStretch(1)

        self._mapping_btn = QPushButton("Mapping")
        self._mapping_btn.setCheckable(True)
        self._mapping_btn.setToolTip(
            "Show/hide the mapping editor drawer.")
        self._mapping_btn.toggled.connect(self._toggle_mapping_dock)
        lay.addWidget(self._mapping_btn)

        save = QPushButton("Save")
        save.clicked.connect(self._save)
        lay.addWidget(save)
        return bar

    # ---- Moss-only mode ---------------------------------------------
    def _on_moss_only_toggled(self, enabled: bool) -> None:
        if apply_moss_only(self.config, enabled):
            self._dirty = True
        self._apply_moss_only(enabled, save=True)

    def _apply_moss_only(self, enabled: bool, save: bool) -> None:
        """Show/hide the MIDI port row and refresh everything on a mode flip."""
        self.moss_only_btn.blockSignals(True)
        self.moss_only_btn.setChecked(enabled)
        self.moss_only_btn.setText("Moss only" if enabled else "MIDI + Moss")
        self.moss_only_btn.blockSignals(False)
        for w in (self._midi_label_out, self.out_combo, self._midi_label_in,
                  self.in_combo, self._refresh_btn):
            w.setVisible(not enabled)
        if enabled:
            # Close the MIDI ports so loopMIDI is not touched at all.
            self.midi.close()
        else:
            self._refresh_ports()
            self._open_saved_ports()
        if save:
            self._dirty = True
            self._on_page_changed()
            self._save(silent=True)

    # ---- pages -----------------------------------------------------------
    def _build_page_bar(self) -> QWidget:
        """A row of page tabs; clicking one switches the active page."""
        bar = QWidget()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(QLabel("Page:"))
        self._page_buttons = []
        for i, page in enumerate(self.config.pages):
            btn = QPushButton(page.name)
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setChecked(i == self.config.active_page)
            btn.clicked.connect(lambda _=False, idx=i: self._switch_page(idx))
            lay.addWidget(btn)
            self._page_buttons.append(btn)
        lay.addStretch(1)
        hint = QLabel("swipe \u25c0 \u25b6 on the deck to change page")
        hint.setStyleSheet("color: #8a8a92;")
        lay.addWidget(hint)
        self._style_page_buttons()
        return bar

    def _style_page_buttons(self) -> None:
        active_style = (
            "QPushButton { background: #ff610c; color: #000000; border: none; "
            "border-radius: 4px; padding: 4px 14px; font-weight: bold; }"
        )
        idle_style = (
            "QPushButton { background: #2b2b31; color: #ff610c; "
            "border: 1px solid #55555f; border-radius: 4px; padding: 4px 14px; }"
            "QPushButton:hover { border-color: #ff610c; }"
        )
        for i, btn in enumerate(self._page_buttons):
            btn.setStyleSheet(active_style if i == self.config.active_page
                              else idle_style)

    def _switch_page(self, index: int) -> None:
        if index == self.config.active_page:
            return
        self.config.set_active_page(index)
        self._dirty = True
        self._on_page_changed()
        self._save(silent=True)

    def _on_page_changed(self) -> None:
        """Refresh everything that depends on the active page."""
        self._last_active_page = self.config.active_page
        # Entering a page re-syncs its device-param knobs to their first
        # live range: a stale swipe layer must not survive a page change.
        self.bridge.resync_knob_layers()
        self._update_spectrum_timer()
        self._style_page_buttons()
        # Custom page: re-read Moss's action names from Bitwig's settings
        # file before rendering, so the keys show the current labels.
        if self.config.page.name == "Custom":
            self.bridge.refresh_action_names()
        self.device_view.refresh()
        self.display.render_all(self.bridge.state)
        self.mapping_panel.reload()
        self.statusBar().showMessage(f"Page: {self.config.page.name}")
        # Page-entry side effect (e.g. entering the Mixer page opens
        # Bitwig's mix layout — idempotent, unlike the /panel/mixer toggle).
        enter = page_enter_osc(self.config.page.name)
        if enter:
            self.bridge.send_osc(enter)
        # Bridge-side entry effects (Strips: re-enable VU, park the knobs).
        self.bridge.on_page_entered(self.config.page.name)
        self._update_subpage_bar()

    def _build_device_view(self) -> QWidget:
        self.device_view = DeviceView(self.config, self.bridge.state)
        self.device_view.spectrum = getattr(self.display, "spectrum", None)
        return self.device_view

    def _build_mapping_panel(self) -> QWidget:
        self.mapping_panel = MappingPanel(self.config)
        return self.mapping_panel

    def _build_mapping_dock(self) -> None:
        """The mapping editor in a side drawer (toggle in the top bar)."""
        self.mapping_dock = QDockWidget("Mapping", self)
        self.mapping_dock.setWidget(self._build_mapping_panel())
        self.mapping_dock.setAllowedAreas(Qt.RightDockWidgetArea)
        self.addDockWidget(Qt.RightDockWidgetArea, self.mapping_dock)
        self.mapping_dock.setVisible(False)
        self.mapping_dock.visibilityChanged.connect(
            lambda v: self._mapping_btn.setChecked(v))

    def _toggle_mapping_dock(self, enabled: bool) -> None:
        self.mapping_dock.setVisible(enabled)
        if enabled:
            self.mapping_dock.raise_()

    # ---- subpage strip ---------------------------------------------------
    def _build_subpage_bar(self) -> QHBoxLayout:
        """Numbered boxes for the active page's subpages (the Custom page
        splits its 20 Moss actions into four banks of six)."""
        lay = QHBoxLayout()
        lay.addStretch(1)
        self._subpage_label = QLabel("Subpage:")
        lay.addWidget(self._subpage_label)
        self._subpage_lay = QHBoxLayout()
        self._subpage_lay.setSpacing(6)
        lay.addLayout(self._subpage_lay)
        lay.addStretch(1)
        self._subpage_buttons = []
        return lay

    def _update_subpage_bar(self) -> None:
        """(Re)build the numbered boxes for the active page's subpages."""
        count = self.bridge.page_subpage_count(self.config.page.name)
        active = (self.bridge.state.custom_subpage
                  if self.config.page.name == "Custom" else 0)
        if len(self._subpage_buttons) != count:
            while self._subpage_lay.count():
                item = self._subpage_lay.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    # takeAt only drops the layout item; unparent now or
                    # the old box keeps painting at its last spot until
                    # deleteLater fires.
                    widget.setParent(None)
                    widget.deleteLater()
            self._subpage_buttons = []
            for i in range(count):
                btn = QPushButton(str(i + 1))
                btn.setCheckable(True)
                btn.setFixedSize(42, 30)
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(
                    lambda _=False, idx=i: self._on_subpage_clicked(idx))
                self._subpage_lay.addWidget(btn)
                self._subpage_buttons.append(btn)
        active_style = (
            "QPushButton { background: #ff610c; color: #000000; "
            "border: none; border-radius: 6px; font-weight: bold; }")
        idle_style = (
            "QPushButton { background: #2b2b31; color: #ff610c; "
            "border: 1px solid #55555f; border-radius: 6px; }"
            "QPushButton:hover { border-color: #ff610c; }")
        for i, btn in enumerate(self._subpage_buttons):
            btn.setChecked(i == active)
            btn.setStyleSheet(active_style if i == active else idle_style)
            btn.setEnabled(count > 1)

    def _on_subpage_clicked(self, index: int) -> None:
        """A subpage box click moves the deck's Custom-page bank too."""
        if self.config.page.name != "Custom":
            return
        self.bridge.set_custom_subpage(index)

    # ---- wiring --------------------------------------------------------
    def _wire(self) -> None:
        self.device_view.control_selected.connect(self._on_control_selected)
        self.mapping_panel.config_changed.connect(self._on_config_changed)
        self._update_signal = _UpdateBridge()
        self._update_signal.updated.connect(self._on_bridge_update)
        self.bridge.on_update = lambda: self._update_signal.updated.emit()
        self.bridge.attach()

    def _on_control_selected(self, control_id: str) -> None:
        """A deck-view click loads the control — open the drawer if shut."""
        self.mapping_panel.set_control(control_id)
        if self.mapping_dock.isHidden():
            self.mapping_dock.setVisible(True)

    # ---- ports ---------------------------------------------------------
    def _refresh_ports(self) -> None:
        for combo in (self.out_combo, self.in_combo):
            combo.blockSignals(True)
            combo.clear()
        self.out_combo.addItems(MidiBridge.output_ports())
        self.in_combo.addItems(MidiBridge.input_ports())
        if self.config.midi_out_port:
            idx = self.out_combo.findText(self.config.midi_out_port)
            if idx >= 0:
                self.out_combo.setCurrentIndex(idx)
        if self.config.midi_in_port:
            idx = self.in_combo.findText(self.config.midi_in_port)
            if idx >= 0:
                self.in_combo.setCurrentIndex(idx)
        for combo in (self.out_combo, self.in_combo):
            combo.blockSignals(False)

    def _open_saved_ports(self) -> None:
        if self.config.midi_out_port:
            self.midi.open_output(self.config.midi_out_port)
        if self.config.midi_in_port:
            self.midi.open_input(self.config.midi_in_port)

    def _on_out_port(self, name: str) -> None:
        if not name:
            return
        self.config.midi_out_port = name
        self._dirty = True
        ok = self.midi.open_output(name)
        self.statusBar().showMessage(
            f"MIDI out → {name}: {'open' if ok else 'FAILED'}"
        )

    def _on_in_port(self, name: str) -> None:
        if not name:
            return
        self.config.midi_in_port = name
        self._dirty = True
        ok = self.midi.open_input(name)
        self.statusBar().showMessage(
            f"MIDI in ← {name}: {'open' if ok else 'FAILED'}"
        )

    # ---- updates -------------------------------------------------------
    def _on_config_changed(self) -> None:
        self._dirty = True
        self._full_refresh()
        self._save(silent=True)

    def _encoder_snapshot(self):
        """(label, mode, value, range) per knob — changes mean the pads must
        be redrawn. Label and mode are included because a knob-bank flip
        (e.g. Navigation's Layout Mix / Arrange) swaps the pad's function and
        face without moving any value, so a value-only snapshot missed it and
        the pads stayed stale until the next page switch."""
        return tuple((em.label, em.mode, em.value, em.range_index)
                     for em in self.config.encoders.values())

    def _on_bridge_update(self) -> None:
        # A swipe / page-mode key may have changed the active page.
        if self.config.active_page != self._last_active_page:
            self._on_page_changed()
        # The Indicator key shows the Moss device + param-page names:
        # re-push it when either changes (no full redraw needed).
        device_info = (
            self.bridge.state.device_name,
            self.bridge.state.device_page_name,
        )
        if device_info != self._last_device_info:
            self._last_device_info = device_info
            self.display.render_device_info(self.bridge.state)
        self.device_view.update_encoder_labels()
        # Knob rotation changes the pads' live read-out; re-push just those,
        # coalesced (a burst of detents must not queue image pushes).
        snapshot = self._encoder_snapshot()
        if snapshot != self._last_encoder_snapshot:
            self._last_encoder_snapshot = snapshot
            self._pad_timer.start()
        # States that change a key face: the "lit" rims (transport + channel
        # strip + metronome/overdub + device on/off) and the Custom page's
        # action subpage + action names. A change in ANY of them re-renders
        # the keys.
        lit = (
            self.bridge.state.playing,
            self.bridge.state.recording,
            self.bridge.state.looping,
            self.bridge.state.overdubbing,
            self.bridge.state.clicking,
            self.bridge.state.track_mute,
            self.bridge.state.track_solo,
            self.bridge.state.track_recarm,
            self.bridge.state.track_monitor,
            self.bridge.state.master_mute,
            self.bridge.state.master_solo,
            self.bridge.state.master_recarm,
            self.bridge.state.master_monitor,
            self.bridge.state.device_enabled,
            self.bridge.state.custom_subpage,
            tuple(self.bridge.state.action_names),
            # Strips bank keys: the range numbers change when the track
            # bank scrolls (Moss position pushes) — re-render the keys.
            self.bridge.state.bank_range,
        )
        self._update_transport_status()
        if lit != self._last_transport:
            self._last_transport = lit
            self._full_refresh()

    def _update_transport_status(self) -> None:
        s = self.bridge.state
        parts = []
        if s.playing:
            parts.append("▶ Playing")
        if s.recording:
            parts.append("● Recording")
        if s.looping:
            parts.append("↻ Looping")
        tlabel = f"#{s.track_index}" if s.track_index else ""
        if s.track_name:
            tlabel = f"{tlabel} {s.track_name}".strip()
        if tlabel:
            parts.append(f"Track: {tlabel}")
        if parts:
            self.statusBar().showMessage("    ".join(parts))

    def _update_device_label(self) -> None:
        if self.device.is_mock:
            self.device_label.setText("⚠ Mock device (no hardware)")
            self.device_label.setStyleSheet("color: #d0a020;")
        else:
            self.device_label.setText(f"● {self.device.name}")
            self.device_label.setStyleSheet("color: #40c060;")

    def _flush_pads(self) -> None:
        self.display.render_pads(self.bridge.state)
        self.device_view.refresh_pads()

    def _update_spectrum_timer(self) -> None:
        """Run the LED-meter refresh while a spectrum or strips page is
        live (the strips' VU bars decay on the same cadence)."""
        if self.config.page.spectrum_keys or self.config.page.track_strip_keys:
            if not self._spectrum_timer.isActive():
                self._spectrum_timer.start()
        else:
            self._spectrum_timer.stop()

    def _full_refresh(self) -> None:
        self.device_view.refresh()
        self.display.render_all(self.bridge.state)
        self._update_subpage_bar()
        self._last_encoder_snapshot = self._encoder_snapshot()

    # ---- persistence ---------------------------------------------------
    def _save(self, silent: bool = False) -> None:
        try:
            self.config.save(self.config_path)
            if not silent:
                self.statusBar().showMessage(f"Saved {self.config_path.name}")
        except Exception as exc:
            self.statusBar().showMessage(f"Save failed: {exc}")

    def closeEvent(self, event) -> None:
        if self._dirty:
            self._save(silent=True)
        self.bridge.detach()
        self.midi.close()
        self.device.close()
        super().closeEvent(event)