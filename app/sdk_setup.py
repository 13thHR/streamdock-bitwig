"""Bootstrap the vendored Mirabox StreamDock Device SDK.

The SDK is not pip-installed; it lives in ``vendor/StreamDock-Device-SDK``.
This module puts its ``src`` directory on ``sys.path`` and makes the bundled
``transport.dll`` (plus the MSVCP140 / VCRUNTIME140 runtimes that ship beside
it) loadable *before* the SDK is imported for the first time.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Tuple

if getattr(sys, "frozen", False):
    # Frozen build (PyInstaller): the SDK tree is bundled as data under
    # "StreamDockSDK" and extracted next to the bootstrap at startup.
    _BASE = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    SDK_SRC = _BASE / "StreamDockSDK"
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    SDK_SRC = (PROJECT_ROOT / "vendor" / "StreamDock-Device-SDK"
               / "Python-SDK" / "src")
TRANSPORT_DIR = SDK_SRC / "StreamDock" / "Transport" / "TransportDLL"

_configured = False


def _configure() -> None:
    """One-time path + DLL setup so ``import StreamDock`` works."""
    global _configured
    if _configured:
        return
    if not SDK_SRC.is_dir():
        raise RuntimeError(
            f"StreamDock SDK not found at {SDK_SRC}.\n"
            "Clone MiraboxSpace/StreamDock-Device-SDK into the vendor/ folder "
            "(standalone builds bundle it under StreamDockSDK/)."
        )

    # transport.dll loads MSVCP140.dll / VCRUNTIME140*.dll from its own folder;
    # Windows will not find them unless that folder is on the DLL search path.
    if TRANSPORT_DIR.is_dir():
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(str(TRANSPORT_DIR))
            except OSError:
                pass
        os.environ["PATH"] = (
            str(TRANSPORT_DIR) + os.pathsep + os.environ.get("PATH", "")
        )

    src = str(SDK_SRC)
    if src not in sys.path:
        sys.path.insert(0, src)
    _configured = True


def load_sdk() -> Tuple[object, object]:
    """Import and return ``(DeviceManager, InputTypes)`` from the SDK."""
    _configure()
    from StreamDock.DeviceManager import DeviceManager  # type: ignore
    from StreamDock import InputTypes  # type: ignore
    return DeviceManager, InputTypes


def sdk_available() -> bool:
    """True if the vendored SDK directory is present."""
    return SDK_SRC.is_dir()