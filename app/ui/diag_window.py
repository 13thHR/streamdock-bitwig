"""Diagnostics window (``--diag``): see every byte the deck produces.

Logs, side by side with a timestamp:

* **decoded deck events** (buttons, knobs, swipes) together with what the
  current page maps them to,
* **raw HID packets** from the SDK (so unexpected hardware codes are visible
  even when the SDK decoder drops them),
* **outgoing OSC messages** (address, values, target host:port).

Everything is mirrored to ``bridge_diag.log`` next to the app/exe so it can be
shared for troubleshooting.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..bridge import Bridge
from ..config import AppConfig
from ..device import _BaseDevice
from ..display import DisplayController
from ..midi import MidiBridge
from ..osc import OscSender


class _LogSignal(QObject):
    """Marshals log lines from the SDK reader thread onto the GUI thread."""

    line = Signal(str)


class _RenderSignal(QObject):
    """Marshals deck re-renders from the SDK reader thread onto the GUI thread."""

    render = Signal()


class _LoggingOsc(OscSender):
    """OSC sender that logs every message before actually sending it."""

    def __init__(self, log):
        super().__init__()
        self._log = log

    def send(self, host: str, port: int, address: str, *values) -> bool:
        args = " ".join(str(v) for v in values)
        self._log(f"OUT   {address} {args}  -> {host}:{port}".rstrip())
        return super().send(host, port, address, *values)


class DiagWindow(QMainWindow):
    def __init__(self, config: AppConfig, midi: MidiBridge,
                 device: _BaseDevice, bridge: Bridge, log_path: Path,
                 display: DisplayController | None = None):
        super().__init__()
        self.config = config
        self.midi = midi
        self.device = device
        self.bridge = bridge
        self._log_path = Path(log_path)
        self._display = display

        self.setWindowTitle("StreamDock Diagnostics")
        self.resize(860, 560)

        self._signal = _LogSignal()
        self._signal.line.connect(self._append_line)
        self._render_signal = _RenderSignal()
        self._render_signal.render.connect(self._render_deck)
        self._file = None
        try:
            self._file = open(self._log_path, "w", encoding="utf-8")
        except OSError as exc:
            print(f"[diag] cannot open log file: {exc}", flush=True)

        self._build()
        self._wire()
        self._log_header()

    # ---- UI ------------------------------------------------------------
    def _build(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        top = QHBoxLayout()
        self._info = QLabel()
        top.addWidget(self._info, 1)
        clear = QPushButton("Clear")
        clear.clicked.connect(self._clear)
        top.addWidget(clear)
        root.addLayout(top)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setLineWrapMode(QPlainTextEdit.NoWrap)
        root.addWidget(self.log_view, 1)

        self.setStatusBar(self.statusBar())
        self.statusBar().showMessage(
            "Press LCD keys, touch-strip buttons, turn every knob and swipe — "
            f"everything is logged here and to {self._log_path.name}"
        )

    def _wire(self) -> None:
        # Attach the bridge (mappings + OSC listener), then wrap its pieces so
        # every event and outgoing message is visible.
        self.bridge.attach()
        self.bridge.osc = _LoggingOsc(self._log)

        orig = self.device.on_event

        def on_event(ev):
            self._log_event(ev)
            if orig is not None:
                orig(ev)

        self.device.on_event = on_event
        if hasattr(self.device, "set_raw_logger"):
            self.device.set_raw_logger(self._log_raw)
        # Log every decoded Moss -> controller message so we can see what
        # the extension reports (track selection, feedback bundles, ...).
        self.bridge.on_osc_in = self._log_osc_in

    def _log_osc_in(self, address: str, args) -> None:
        # Moss wraps every state burst in /update brackets; skipping them
        # keeps the log (and the UI thread) light during busy sessions.
        if not address or address == "/update":
            return
        shown = args if len(args) <= 4 else args[:4] + ["..."]
        self._log(f"IN   {address} {shown}")

        if self._display is not None:
            # Paint the deck so its labels are visible while testing, and
            # re-render on every bridge update (page swipe, Moss feedback).
            self.bridge.on_update = lambda: self._render_signal.render.emit()
            self._render_deck()

    def _render_deck(self) -> None:
        if self._display is None:
            return
        try:
            self._display.render_all(self.bridge.state)
        except Exception as exc:  # pragma: no cover - hardware dependent
            self._log(f"[diag] render failed: {exc}")

    # ---- logging ---------------------------------------------------------
    def _log_header(self) -> None:
        c = self.config
        deck = self.device.name + (" (MOCK — no hardware!)"
                                   if self.device.is_mock else "")
        self._info.setText(
            f"deck: {deck}   |   page: {c.page.name}   |   "
            f"moss_only: {c.moss_only}   |   "
            f"OSC out: {c.osc_host}:{c.osc_port}   "
            f"listen: {c.osc_listen_port}   max: {c.osc_max_value}"
        )
        self._log(f"=== diag start {datetime.now():%Y-%m-%d %H:%M:%S} ===")
        self._log(f"deck={deck} page={c.page.name} moss_only={c.moss_only}")
        self._log(f"osc_out={c.osc_host}:{c.osc_port} "
                  f"listen={c.osc_listen_port} max={c.osc_max_value}")
        if self.device.is_mock:
            self._log("WARNING: running on the MOCK device — close the main "
                      "app / check USB and restart --diag for real events")

    def _log(self, text: str) -> None:
        # Timestamp + file write happen in the GUI-thread slot below.
        self._signal.line.emit(text)

    def _append_line(self, text: str) -> None:
        stamped = f"{datetime.now():%H:%M:%S.%f}"[:-3] + "  " + text
        self.log_view.appendPlainText(stamped)
        if self._file is not None:
            try:
                self._file.write(stamped + "\n")
                self._file.flush()
            except OSError:
                pass

    def _log_event(self, ev) -> None:
        if ev.kind == "button":
            detail = (f"key={ev.key:<2} "
                      f"{'press  ' if ev.state == 1 else 'release'}")
            bm = self.config.buttons.get(f"key_{ev.key}")
            hint = ""
            if bm is not None:
                target = (f"{bm.osc_address} arg={bm.osc_arg}"
                          if bm.mode == "osc" else bm.mode)
                hint = f"   [{bm.label or '?'} -> {target}]"
            self._log(f"EVENT button  {detail}{hint}")
        elif ev.kind in ("knob_rotate", "knob_press"):
            detail = f"knob={ev.knob} "
            if ev.kind == "knob_rotate":
                detail += f"{ev.direction:<5}"
            else:
                detail += f"{'press  ' if ev.state == 1 else 'release'}"
            em = self.config.encoders.get(f"knob_{ev.knob}")
            hint = ""
            if em is not None:
                rng = em.current_range()
                label = rng.label if rng is not None and rng.label else em.label
                if em.mode == "osc":
                    addr = (rng.osc_address if rng is not None and rng.osc_address
                            else em.osc_address)
                    target = f"{addr} (val {em.value})"
                else:
                    target = f"{em.mode} cc{em.control}"
                hint = f"   [{label or '?'} -> {target}]"
            self._log(f"EVENT {ev.kind:<12} {detail}{hint}")
        elif ev.kind == "swipe":
            sm = self.config.swipes.get(f"swipe_{ev.direction}")
            mode = sm.mode if sm is not None else "?"
            self._log(f"EVENT swipe       {ev.direction}   [mode {mode}]")
        else:
            self._log(f"EVENT {ev.kind} {ev}")

    def _log_raw(self, data: bytes) -> None:
        # Skip write-ack packets (byte 9 == 0xFF): they carry no input info.
        if len(data) >= 11 and data[9] == 0xFF:
            return
        head = " ".join(f"{b:02x}" for b in data[:16])
        more = f" ... ({len(data)} bytes)" if len(data) > 16 else ""
        self._log(f"RAW   {head}{more}")

    def _clear(self) -> None:
        self.log_view.clear()
        self._log("=== log cleared ===")

    # ---- shutdown ----------------------------------------------------------
    def closeEvent(self, event) -> None:
        self._log("=== diag end ===")
        try:
            self.bridge.detach()
        finally:
            self.midi.close()
            self.device.close()
            if self._file is not None:
                self._file.close()
                self._file = None
        super().closeEvent(event)