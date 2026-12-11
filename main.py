"""Entry point for the StreamDock N4 -> Bitwig Studio MIDI bridge.

Usage:
    python main.py            # use the real deck if present, else a mock
    python main.py --mock     # force the mock device (no hardware needed)
"""
from __future__ import annotations

import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    # Standalone (PyInstaller) build: keep the config next to the executable
    # instead of inside the temporary bootstrap folder.
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _icon_file():
    """Path to the app icon (bundled when frozen), or None if unavailable."""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS",
                           Path(sys.executable).resolve().parent))
    else:
        base = ROOT
    path = base / "assets" / "app.ico"
    return path if path.exists() else None


def _run_check() -> int:
    """Diagnostics for troubleshooting the standalone build (``--check``).

    Prints (and logs to ``bridge_check.log`` next to the app) whether the
    bundled StreamDock SDK, its DLL folder and every runtime dependency are
    importable, plus the detected MIDI ports.
    """
    lines = [
        f"frozen: {getattr(sys, 'frozen', False)}",
        f"root: {ROOT}",
    ]
    from app.sdk_setup import SDK_SRC, TRANSPORT_DIR, load_sdk, sdk_available
    lines.append(f"sdk src: {SDK_SRC} exists={sdk_available()}")
    lines.append(f"transport dll dir: {TRANSPORT_DIR}"
                 f" exists={TRANSPORT_DIR.is_dir()}")
    try:
        load_sdk()
        lines.append("sdk import: OK")
    except Exception as exc:
        lines.append(f"sdk import: FAILED: {exc}")
    for mod in ("wmi", "pythoncom", "pywintypes", "rtmidi", "mido",
                "PIL", "PySide6"):
        try:
            __import__(mod)
            lines.append(f"import {mod}: OK")
        except Exception as exc:
            lines.append(f"import {mod}: FAILED: {exc}")
    from app.midi import MidiBridge
    lines.append(f"midi out ports: {MidiBridge.output_ports()}")
    lines.append(f"midi in ports: {MidiBridge.input_ports()}")
    try:
        from app.device import StreamDockDevice
        dev = StreamDockDevice.find_and_open()
        lines.append(f"deck: {dev.name if dev is not None else 'NOT FOUND'}")
        if dev is not None:
            dev.close()
    except Exception as exc:
        lines.append(f"deck: FAILED: {exc}")
    text = "\n".join(lines)
    try:
        (ROOT / "bridge_check.log").write_text(text, encoding="utf-8")
    except OSError:
        pass
    if sys.stdout is not None:
        print(text)
    return 0


def _run_diag() -> int:
    """Hardware/protocol diagnostics window (``--diag``).

    Shows every deck event, raw HID packet and outgoing OSC message live,
    mirroring everything to ``bridge_diag.log`` next to the app.
    """
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from app.bridge import Bridge
    from app.config import AppConfig
    from app.device import create_device
    from app.display import DisplayController
    from app.midi import MidiBridge
    from app.ui.diag_window import DiagWindow

    config_path = ROOT / "config" / "config.json"
    config = AppConfig.load(config_path)

    midi = MidiBridge()
    device = create_device()
    device.start()
    bridge = Bridge(config, midi, device)
    display = DisplayController(device, config)

    app = QApplication(sys.argv)
    icon = _icon_file()
    if icon is not None:
        app.setWindowIcon(QIcon(str(icon)))
    window = DiagWindow(config, midi, device, bridge,
                        ROOT / "bridge_diag.log", display=display)
    window.show()
    return app.exec()


_SINGLE_INSTANCE_MUTEX = "Local\\StreamDockBitwigBridgeSingleInstance"


def _already_running() -> bool:
    """True when another bridge instance holds the single-instance mutex.

    A second instance fights the first over the deck (exclusive USB HID)
    and the OSC feedback port, and every control event reaches Bitwig
    twice - so only one may run. The PyInstaller onefile bootloader never
    executes this code (only its child does), so one launch equals one
    mutex holder.
    """
    import ctypes
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW(None, False, _SINGLE_INSTANCE_MUTEX)
    return kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def _report_duplicate() -> None:
    """Tell the user a second launch was refused, instead of running."""
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        app = QApplication(sys.argv)
        QMessageBox.critical(
            None, "Bridge already running",
            "StreamDock Bitwig Bridge is already running.\n\n"
            "Close the other window first: two instances fight over the "
            "deck and send every control twice.")
    except Exception:
        print("StreamDock Bitwig Bridge is already running.", flush=True)


def main() -> int:
    if "--check" in sys.argv:
        return _run_check()
    if _already_running():
        _report_duplicate()
        return 1
    if "--diag" in sys.argv:
        return _run_diag()
    force_mock = "--mock" in sys.argv

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from app.bridge import Bridge
    from app.config import AppConfig
    from app.device import create_device
    from app.display import DisplayController
    from app.midi import MidiBridge
    from app.spectrum import SpectrumEngine
    from app.ui.main_window import MainWindow

    config_path = ROOT / "config" / "config.json"
    config = AppConfig.load(config_path)

    midi = MidiBridge()
    device = create_device(prefer_mock=force_mock)
    device.start()
    bridge = Bridge(config, midi, device)
    # Small always-on trail of Strips events (bank presses, volume pushes,
    # needle syncs) for after-the-fact debugging; truncated per session.
    bridge.diag_path = ROOT / "strips_diag.log"
    # The spectrum engine feeds the LED meters on the send-zone pads; it
    # fails safe (silent zeros) when there is no loopback device.
    spectrum = SpectrumEngine(
        device_pin=getattr(config, "spectrum_device", ""))
    spectrum.start()
    bridge.spectrum = spectrum
    display = DisplayController(device, config, spectrum=spectrum)

    app = QApplication(sys.argv)
    icon = _icon_file()
    if icon is not None:
        app.setWindowIcon(QIcon(str(icon)))
    window = MainWindow(config, midi, device, bridge, display, config_path)
    window.show()
    try:
        return app.exec()
    finally:
        spectrum.stop()


if __name__ == "__main__":
    raise SystemExit(main())