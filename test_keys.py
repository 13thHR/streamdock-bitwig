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

    # --- send_sim: spec parsing + dispatch (SendInput patched out) ---
    import app.keystrokes as ks
    ks._focus_bitwig = lambda label: True
    wheels, keys = [], []
    ks._send_wheel = (lambda mods, positive:
                      wheels.append((tuple(mods), positive)))
    ks._send_vk_sequence = lambda codes: keys.append(tuple(codes))
    ok &= check("sim ctrl_wheel clockwise = wheel up",
                ks.send_sim("ctrl_wheel", True) and wheels == [((0x11,), True)])
    wheels.clear()
    ks.send_sim("shift_wheel", False)
    ok &= check("sim shift_wheel counter-clockwise = wheel down",
                wheels == [((0x10,), False)])
    keys.clear()
    ks.send_sim("alt_arrows", True)
    ok &= check("sim alt_arrows clockwise = Alt+Up", keys == [(0x12, 0x26)])
    keys.clear()
    ks.send_sim("ctrl_arrows", False)
    ok &= check("sim ctrl_arrows counter-clockwise = Ctrl+Down",
                keys == [(0x11, 0x28)])
    wheels.clear()
    ks.send_sim("ctrl_alt_wheel", True)
    ok &= check("sim ctrl_alt_wheel holds both modifiers (wheel up)",
                wheels == [((0x11, 0x12), True)])
    wheels.clear()
    ks.send_sim("alt_wheel", False)
    ok &= check("sim alt_wheel = Alt + wheel down",
                wheels == [((0x12,), False)])
    ok &= check("sim bad/empty spec rejected",
                ks.send_sim("banana", True) is False
                and ks.send_sim("", True) is False
                and ks.send_sim("ctrl_banana", True) is False)

    # --- config: sim knobs on Editing + Navigation, translation-safe ---
    cfg2 = default_config()
    ed = cfg2.pages[4]
    ok &= check("Editing knobs are sim with the arranger functions",
                [ed.encoders[f"knob_{i}"].mode for i in (1, 2, 3, 4)]
                == ["sim"] * 4
                and [ed.encoders[f"knob_{i}"].sim for i in (1, 2, 3, 4)]
                == ["ctrl_wheel", "shift_wheel", "ctrl_alt_wheel", "alt_wheel"]
                and [ed.encoders[f"knob_{i}"].label for i in (1, 2, 3, 4)]
                == ["Zoom", "Vert Scroll", "Resize Tracks", "Horiz Scroll"])
    ok &= check("Navigation knobs are sim too",
                cfg2.pages[5].encoders["knob_1"].mode == "sim"
                and cfg2.pages[5].encoders["knob_1"].sim == "ctrl_wheel")
    ok &= check("sim knobs survive OSC translation untouched",
                all(cfg2.pages[4].encoders[f"knob_{i}"].mode == "sim"
                    and not cfg2.pages[4].encoders[f"knob_{i}"].osc_address
                    for i in (1, 2, 3, 4)))
    ok &= check("Transport knob_1 stays osc with ranges",
                cfg2.pages[0].encoders["knob_1"].mode == "osc"
                and bool(cfg2.pages[0].encoders["knob_1"].ranges))

    from app.config import EncoderMap
    em2 = EncoderMap(mode="sim", sim="ctrl_wheel", label="Zoom")
    back2 = Page.from_dict(Page(name="T",
                                encoders={"knob_1": em2}).to_dict())
    ok &= check("EncoderMap sim round-trip",
                back2.encoders["knob_1"].mode == "sim"
                and back2.encoders["knob_1"].sim == "ctrl_wheel"
                and back2.encoders["knob_1"].label == "Zoom")

    # --- bridge dispatch: sim knob rotation -> send_sim(spec, clockwise) ---
    sim_calls = []
    bridge_mod.send_sim = lambda spec, cw: bool(sim_calls.append((spec, cw)))
    k1 = config.encoders["knob_1"]          # active page (Transport) knob_1
    old_mode, old_sim = k1.mode, k1.sim
    k1.mode, k1.sim = "sim", "ctrl_wheel"
    device.simulate_knob_rotate(1, "right")
    ok &= check("sim knob clockwise -> send_sim(spec, True)",
                sim_calls == [("ctrl_wheel", True)])
    sim_calls.clear()
    device.simulate_knob_rotate(1, "left")
    ok &= check("sim knob counter-clockwise -> send_sim(spec, False)",
                sim_calls == [("ctrl_wheel", False)])
    k1.mode, k1.sim = old_mode, old_sim

    print("ALL PASS" if ok else "FAILURES")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
