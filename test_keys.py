"""Logic tests for the "keys" mode: combo parsing + bridge dispatch.

Headless and hardware-free: the real SendInput path is patched out (and the
dispatch test never reaches the OS), so no keystroke is ever typed during a
test run.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app.bridge as bridge_mod
from app.bridge import Bridge
from app.config import ButtonMap, Page, default_config
from app.device import MockDevice
from app.keystrokes import parse_combo
from app.midi import MidiBridge


def check(label, cond):
    status = "PASS" if cond else "FAIL"
    print(f"  [{status}] {label}")
    return cond


def main() -> int:
    ok = True

    # --- combo parsing ---
    ok &= check("single letter", parse_combo("a") == [0x41])
    ok &= check("case-insensitive", parse_combo("A") == [0x41])
    ok &= check("modifiers in any order",
                parse_combo("shift+ctrl+a") == parse_combo("ctrl+shift+a"))
    ok &= check("function key", parse_combo("f5") == [0x74])
    ok &= check("named keys", parse_combo("ctrl+enter") == [0x11, 0x0D])
    ok &= check("punctuation words",
                parse_combo("ctrl+comma") == [0x11, 0xBC]
                and parse_combo("plus") == [0xBB])
    ok &= check("digits", parse_combo("3") == [0x33])
    ok &= check("unknown token rejected", parse_combo("ctrl+banana") is None)
    ok &= check("empty rejected", parse_combo("") is None
                and parse_combo("++") is None)
    ok &= check("modifier-only rejected", parse_combo("ctrl+shift") is None)

    # --- config round-trip ---
    page = Page(name="T", buttons={"key_1": ButtonMap(
        mode="keys", keys="ctrl+shift+a", label="X")})
    back = Page.from_dict(page.to_dict())
    ok &= check("keys field survives round-trip",
                back.buttons["key_1"].keys == "ctrl+shift+a"
                and back.buttons["key_1"].mode == "keys")

    # --- bridge dispatch (SendInput patched out, nothing is typed) ---
    bridge_mod.read_action_names = lambda: [""] * 20
    typed = []
    bridge_mod.send_combo = lambda combo: bool(typed.append(combo))
    config = default_config()
    midi = MidiBridge()
    device = MockDevice()
    bridge = Bridge(config, midi, device)
    bridge.attach()
    key = config.buttons["key_6"]          # Stop on the Transport page
    key.mode = "keys"
    key.keys = "a"
    device.simulate_button(6, True)
    device.simulate_button(6, False)
    ok &= check("press types the combo", typed == ["a"])
    key.keys = "ctrl+shift+n"
    device.simulate_button(6, True)
    ok &= check("release edge does not retype",
                typed == ["a", "ctrl+shift+n"])
    key.keys = ""
    device.simulate_button(6, True)
    ok &= check("empty combo is a no-op",
                typed == ["a", "ctrl+shift+n"])

    print("ALL PASS" if ok else "FAILURES")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
