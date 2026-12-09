"""End-to-end smoke test using the real device (if present) + full window.

Runs headless (offscreen) so it validates wiring and LCD rendering without
opening a visible window.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import mido
from PySide6.QtWidgets import QApplication

from app.bridge import Bridge
from app.config import AppConfig
from app.device import create_device
from app.display import DisplayController
from app.midi import MidiBridge
from app.ui.main_window import MainWindow


def main() -> int:
    config = AppConfig.load(Path("config/config.json"))
    midi = MidiBridge()
    device = create_device()
    device.start()
    bridge = Bridge(config, midi, device)
    display = DisplayController(device, config)

    app = QApplication(sys.argv)
    window = MainWindow(config, midi, device, bridge, display,
                        Path("config/config.json"))
    print(f"  device: {device.name} (mock={device.is_mock})")

    # Exercise the feedback path (transport sysex) regardless of device type.
    bridge._handle_feedback(mido.Message("sysex", data=[0x7D, 0x01, 127, 0, 0]))
    assert bridge.state.playing is True
    print("  [PASS] feedback parsing through the live bridge")

    # Selecting a control updates the mapping panel.
    window.device_view._select("knob_2")
    assert window.mapping_panel.title.text() == "Knob 2"
    print("  [PASS] control selection")

    window.close()
    device.close()
    print("INTEGRATION OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())