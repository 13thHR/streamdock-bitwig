"""Logic test for the bridge: mappings + encoder refinement -> MIDI.

Runs headless against a MockDevice and a capturing MidiBridge, so it needs no
hardware and no MIDI ports.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.bridge import Bridge, _MENU_STEP
from app.config import (
    apply_moss_only, default_config, LEVEL_COARSE, LEVEL_FINE, LEVEL_MEDIUM)
from app.device import MockDevice
from app.midi import MidiBridge


class CapturingMidi(MidiBridge):
    def __init__(self):
        super().__init__()
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)


def check(label, cond):
    status = "PASS" if cond else "FAIL"
    print(f"  [{status}] {label}")
    return cond


def main() -> int:
    ok = True
    # Deterministic action names: never read the real Bitwig settings file
    # (the Custom-page tests below swap in their own readers).
    import app.bridge as _bridge_mod
    _bridge_mod.read_action_names = lambda: [""] * 20
    # This suite tests the classic MIDI path: switch the (Moss-only by
    # default) starter config back to its MIDI mappings.
    config = default_config()
    assert apply_moss_only(config, False)
    assert not config.moss_only and config.buttons["key_5"].mode == "note"
    midi = CapturingMidi()
    device = MockDevice()
    bridge = Bridge(config, midi, device)
    bridge.attach()

    # --- button (note mode) ---
    device.simulate_button(5, True)
    device.simulate_button(5, False)
    ok &= check("button press -> note_on",
                midi.sent[-2].type == "note_on" and midi.sent[-2].note == 36)
    ok &= check("button release -> note_off",
                midi.sent[-1].type == "note_off" and midi.sent[-1].note == 36)

    # --- encoder refinement ---
    em = config.encoders["knob_1"]
    start_value = em.value
    ok &= check("encoder starts at Medium", em.level == LEVEL_MEDIUM)
    step_medium = em.step
    midi.sent.clear()
    device.simulate_knob_rotate(1, "right")
    ok &= check("rotate CW at Medium adds medium step",
                em.value == start_value + step_medium)
    ok &= check("rotate sends CC", midi.sent[-1].type == "control_change"
                and midi.sent[-1].value == em.value)

    # press cycles Medium -> Fine
    device.simulate_knob_press(1)
    ok &= check("press cycles to Fine", em.level == LEVEL_FINE)
    before = em.value
    device.simulate_knob_rotate(1, "right")
    ok &= check("rotate at Fine adds fine step (1)", em.value == before + 1)

    # press cycles Fine -> Coarse
    device.simulate_knob_press(1)
    ok &= check("press cycles to Coarse", em.level == LEVEL_COARSE)
    before = em.value
    device.simulate_knob_rotate(1, "right")
    ok &= check("rotate at Coarse adds coarse step",
                em.value == before + em.coarse)

    # clamp at 127
    em.value = 126
    device.simulate_knob_rotate(1, "right")
    ok &= check("value clamps at 127", em.value == 127)
    em.value = 1
    device.simulate_knob_rotate(1, "left")
    ok &= check("value clamps at 0", em.value == 0)

    # --- swipe (defaults to knob-range cycling) ---
    start_page = config.active_page
    start_ranges = [em.range_index for em in config.encoders.values()]
    midi.sent.clear()
    device.simulate_swipe("right")
    ok &= check("swipe right -> every knob advances a range, no page change",
                config.active_page == start_page
                and all(em.range_index
                        == (start_ranges[i] + 1) % len(em.ranges)
                        for i, em in enumerate(config.encoders.values())
                        if em.ranges)
                and len(midi.sent) == 0)
    device.simulate_swipe("left")
    ok &= check("swipe left -> every knob returns to its range",
                [em.range_index for em in config.encoders.values()] == start_ranges)
    # knob press cycles refinement, never the range
    level_before = config.encoders["knob_1"].level
    device.simulate_knob_press(1)
    ok &= check("knob press cycles level, not range",
                config.encoders["knob_1"].level != level_before
                and config.encoders["knob_1"].range_index == start_ranges[0])

    # page navigation still works when a key is set to a page mode
    config.buttons["key_1"].mode = "page_next"
    device.simulate_button(1, True)
    ok &= check("page-mode key switches page", config.active_page == 1)
    config.set_active_page(start_page)
    config.buttons["key_1"].mode = "note"  # restore

    # a swipe can still emit MIDI when switched to note mode
    config.swipes["swipe_right"].mode = "note"
    config.swipes["swipe_right"].note = 47
    midi.sent.clear()
    device.simulate_swipe("right")
    ok &= check("note-mode swipe sends note_on+note_off",
                len(midi.sent) == 2 and midi.sent[0].type == "note_on"
                and midi.sent[1].type == "note_off")
    config.swipes["swipe_right"].mode = "range_next"  # restore default

    # --- cc-mode button ---
    config.buttons["key_1"].mode = "cc"
    config.buttons["key_1"].control = 30
    midi.sent.clear()
    device.simulate_button(1, True)
    device.simulate_button(1, False)
    ok &= check("cc button press sends press_value",
                midi.sent[0].type == "control_change"
                and midi.sent[0].control == 30
                and midi.sent[0].value == config.buttons["key_1"].press_value)
    ok &= check("cc button release sends release_value",
                midi.sent[1].value == config.buttons["key_1"].release_value)

    # --- moss_only bypasses the MIDI path ---
    config.moss_only = True
    midi.sent.clear()
    device.simulate_button(5, True)
    device.simulate_button(5, False)
    device.simulate_knob_rotate(1, "right")
    ok &= check("moss_only: note/cc buttons + encoders send no MIDI",
                len(midi.sent) == 0)
    config.moss_only = False
    midi.sent.clear()
    device.simulate_button(5, True)
    device.simulate_button(5, False)
    ok &= check("midi mode restored after toggle back",
                len(midi.sent) == 2)

    # --- OSC mode: rotation follows the active range ---
    class OscRecorder:
        def __init__(self):
            self.sent = []

        def send(self, host, port, address, value=None):
            self.sent.append((address, value))

    from app.device import ControlEvent

    osc_config = default_config()          # moss_only=True starter config
    osc_device = MockDevice()
    osc_bridge = Bridge(osc_config, CapturingMidi(), osc_device)
    osc_bridge.attach()
    recorder = OscRecorder()
    osc_bridge.osc = recorder
    knob = osc_config.encoders["knob_1"]
    knob.value = 64
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("osc rotation sends the active range address",
                recorder.sent[-1][0] == knob.ranges[0].osc_address)
    osc_device.simulate_swipe("right")     # advance every knob's range
    knob.value = 64
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("after strip swipe, rotation sends the next range address",
                recorder.sent[-1][0] == knob.ranges[1].osc_address
                and knob.range_index == 1)

    # --- send knobs: enable disabled sends, write live ones directly ---
    # A disabled send ignores bare volume writes: enable it explicitly
    # (value 1) first. The valueless /activated message is a TOGGLE, so
    # gating on vol == 0 (a send's normal fresh state) would flip
    # already-enabled sends off and blink them instead of moving the
    # level. Enabled or unknown state takes the bare write.
    # The sends live on their dedicated page now (knob 1 = Send 1);
    # the mixer pages' old send knobs became the spectrum zone.
    sends_idx = next(i for i, p in enumerate(osc_config.pages)
                     if p.name == "Sends")
    saved_page_before_sends = osc_config.active_page
    osc_config.set_active_page(sends_idx)
    send_knob = osc_config.encoders["knob_1"]   # Sends page knob 1 = Send 1
    send_knob.range_index = 0
    send_knob.value = 64
    _saved_idx = osc_bridge.state.track_index
    osc_bridge.state.track_index = 3            # -> /track/3/send/1/...
    recorder.sent.clear()
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("send rotation, unknown state: volume only",
                len(recorder.sent) == 1
                and recorder.sent[0][0] == "/track/3/send/1/volume")
    # Moss per-send feedback is stored keyed by (track, send).
    osc_bridge._handle_osc_message("/track/3/send/1/activated", [1])
    osc_bridge._handle_osc_message("/track/3/send/1/volume", [0])
    ok &= check("send feedback stored per (track, send)",
                osc_bridge.state.sends.get((3, 1)) == {"act": 1, "vol": 0})
    recorder.sent.clear()
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("enabled send at vol 0: bare volume write, no toggle",
                len(recorder.sent) == 1
                and recorder.sent[0][0] == "/track/3/send/1/volume")
    # Disabled send: the enable toggle goes out immediately; the volume
    # write follows a beat later (Bitwig commits the enabled flip only
    # after the command burst carrying the toggle has been processed).
    # A valueless toggle would flip an already-enabled send off, so the
    # gate reads the activation feedback, never the volume.
    import app.bridge as _bm
    osc_bridge._handle_osc_message("/track/3/send/1/activated", [0])
    recorder.sent.clear()
    _saved_delay = _bm._SEND_WAKE_DELAY
    _bm._SEND_WAKE_DELAY = 0.05
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("disabled send: enable goes out immediately",
                len(recorder.sent) == 1
                and recorder.sent[0] == ("/track/3/send/1/activated", 1))
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("second rotation in flight: no re-toggle",
                len(recorder.sent) == 2
                and recorder.sent[1][0] == "/track/3/send/1/volume")
    time.sleep(0.2)
    ok &= check("disabled send: volume write lands a beat later",
                len(recorder.sent) == 3
                and recorder.sent[2][0] == "/track/3/send/1/volume")
    _bm._SEND_WAKE_DELAY = _saved_delay
    osc_bridge._handle_osc_message("/track/3/send/1/activated", [1])
    osc_bridge._handle_osc_message("/track/3/send/1/volume", [4])
    recorder.sent.clear()
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("send with level: volume only, no toggle",
                len(recorder.sent) == 1
                and recorder.sent[0][0] == "/track/3/send/1/volume")
    osc_bridge.state.track_index = _saved_idx
    osc_config.set_active_page(saved_page_before_sends)

    # --- device params: slide reveal, dead slots, names, needle sync ---
    dev_idx = next(i for i, p in enumerate(osc_config.pages)
                   if p.name == "Device")
    osc_config.set_active_page(dev_idx)
    ok &= check("device knobs pair params 1-4 with 5-8",
                all([r.osc_address
                     for r in osc_config.encoders[f"knob_{k}"].ranges]
                    == [f"/device/param/{k}/value",
                        f"/device/param/{k + 4}/value"]
                    for k in (1, 2, 3, 4)))
    osc_bridge._cycle_ranges(True)
    ok &= check("slide moves device knobs to params 5-8",
                all(osc_config.encoders[f"knob_{k}"].range_index == 1
                    for k in (1, 2, 3, 4)))
    # Dead slots are skipped while cycling; unknown state never skips.
    for k in (1, 2, 3, 4):
        osc_config.encoders[f"knob_{k}"].range_index = 0
    osc_bridge.state.param_exists[6] = False
    osc_bridge._cycle_ranges(True)
    ok &= check("dead param slot is skipped while cycling",
                osc_config.encoders["knob_1"].range_index == 1
                and osc_config.encoders["knob_2"].range_index == 0)
    osc_bridge.state.param_exists[6] = True
    osc_bridge._cycle_ranges(True)
    ok &= check("live slot takes the cycle once it exists",
                osc_config.encoders["knob_2"].range_index == 1)
    # --- swipe-layer drift: the dead-slot skip moves knobs unevenly, so
    # they end up on different layers and the strips read out of panel
    # order (the "zigzag"). Every context change must re-sync them. ---
    for k in (1, 2, 3, 4):
        osc_config.encoders[f"knob_{k}"].range_index = 0
    osc_bridge.state.param_exists[7] = False
    osc_bridge.state.param_exists[8] = False
    osc_bridge._cycle_ranges(True)
    ok &= check("dead slots drift the knobs onto different layers",
                osc_config.encoders["knob_1"].range_index == 1
                and osc_config.encoders["knob_2"].range_index == 1
                and osc_config.encoders["knob_3"].range_index == 0
                and osc_config.encoders["knob_4"].range_index == 0)
    osc_bridge.state.param_values[2] = 33
    osc_config.encoders["knob_2"].value = 0
    saved_name = osc_bridge.state.device_name
    osc_bridge._handle_osc_message("/device/name", ["Drift-Check"])
    ok &= check("device change re-syncs every knob to layer 1",
                all(osc_config.encoders[f"knob_{k}"].range_index == 0
                    for k in (1, 2, 3, 4)))
    ok &= check("device change re-seed values the re-synced knob",
                osc_config.encoders["knob_2"].value == 33)
    osc_bridge.state.device_name = saved_name
    for k in (1, 2, 3, 4):
        osc_config.encoders[f"knob_{k}"].range_index = 0
    osc_bridge._cycle_ranges(True)
    saved_page = osc_bridge.state.device_page_name
    osc_bridge.state.device_page_name = "Perform"
    osc_bridge._handle_osc_message("/device/page/selected/name", ["Main"])
    ok &= check("param-page change re-syncs every knob to layer 1",
                all(osc_config.encoders[f"knob_{k}"].range_index == 0
                    for k in (1, 2, 3, 4)))
    osc_bridge.state.device_page_name = saved_page
    osc_bridge.state.param_exists.pop(7, None)
    osc_bridge.state.param_exists.pop(8, None)
    osc_bridge.state.param_values.pop(2, None)
    for k in (1, 2, 3, 4):
        osc_config.encoders[f"knob_{k}"].range_index = 0
    # Names / valueStr / exists are captured from Moss feedback.
    osc_bridge._handle_osc_message("/device/param/1/name", ["Filt Freq"])
    osc_bridge._handle_osc_message("/device/param/1/valueStr", ["70.5 Hz"])
    osc_bridge._handle_osc_message("/device/param/1/exists", [1])
    ok &= check("param name/valueStr/exists captured",
                osc_bridge.state.param_names.get(1) == "Filt Freq"
                and osc_bridge.state.strs.get(
                    "/device/param/1/valueStr") == "70.5 Hz"
                and osc_bridge.state.param_exists.get(1) is True)
    # Needle sync: our own (delayed) echo is ignored, external changes land.
    for k in (1, 2, 3, 4):
        osc_config.encoders[f"knob_{k}"].range_index = 0
    osc_config.encoders["knob_1"].value = 64
    recorder.sent.clear()
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    wrote = recorder.sent[-1][1]
    ok &= check("param rotation writes /device/param/1/value",
                recorder.sent[-1][0] == "/device/param/1/value")
    after_turn = osc_config.encoders["knob_1"].value
    osc_bridge._handle_osc_message("/device/param/1/value", [wrote])
    ok &= check("own param echo leaves the needle alone",
                osc_config.encoders["knob_1"].value == after_turn)
    osc_bridge._handle_osc_message("/device/param/1/value", [10])
    ok &= check("external param change syncs the needle",
                osc_config.encoders["knob_1"].value == 10)
    # A param-page switch re-refreshes so the exists flags stay fresh.
    osc_bridge.state.device_page_name = "Filter"
    recorder.sent.clear()
    osc_bridge._handle_osc_message("/device/page/selected/name", ["Main"])
    ok &= check("param page change re-refreshes for exists flags",
                recorder.sent == [("/refresh", None)])
    # Slide-seeding: a knob landing on a slot takes the slot's known value.
    osc_bridge.state.param_values[7] = 40
    osc_config.encoders["knob_3"].range_index = 0
    osc_config.encoders["knob_3"].value = 99
    osc_bridge._cycle_ranges(True)
    ok &= check("slide seeds the knob from the slot's known value",
                osc_config.encoders["knob_3"].range_index == 1
                and osc_config.encoders["knob_3"].value == 40)

    # --- switch-type params (boolean valueStr -> toggle behaviour) ---
    osc_bridge._handle_osc_message("/device/param/1/valueStr", ["On"])
    ok &= check("boolean valueStr marks the param a switch",
                osc_bridge.state.param_switches.get(1) is True)
    osc_config.encoders["knob_1"].range_index = 0   # param 1
    osc_config.encoders["knob_1"].value = 0
    recorder.sent.clear()
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("switch rotation clockwise sets On (absolute)",
                recorder.sent[-1] == ("/device/param/1/value", 127)
                and osc_config.encoders["knob_1"].value == 127)
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="left"))
    ok &= check("switch rotation counter-clockwise sets Off",
                recorder.sent[-1] == ("/device/param/1/value", 0)
                and osc_config.encoders["knob_1"].value == 0)
    level_before = osc_config.encoders["knob_1"].level
    osc_device.simulate_knob_press(1)
    ok &= check("switch press toggles On, level untouched",
                recorder.sent[-1] == ("/device/param/1/value", 127)
                and osc_config.encoders["knob_1"].value == 127
                and osc_config.encoders["knob_1"].level == level_before)
    osc_device.simulate_knob_press(1)
    ok &= check("switch press toggles Off",
                recorder.sent[-1] == ("/device/param/1/value", 0))
    osc_bridge._handle_osc_message("/device/param/1/valueStr", ["53.5 %"])
    ok &= check("numeric valueStr unmarks the switch",
                osc_bridge.state.param_switches.get(1) is False)

    # --- menu-type params (option-name valueStr -> stepped turns) ---
    osc_bridge._handle_osc_message("/device/param/1/valueStr", ["Saw"])
    ok &= check("option-name valueStr marks the param a menu",
                osc_bridge.state.param_menus.get(1) is True
                and osc_bridge.state.param_switches.get(1) is False)
    osc_bridge._handle_osc_message("/device/param/1/valueStr", ["On"])
    ok &= check("boolean valueStr wins over menu",
                osc_bridge.state.param_menus.get(1) is False
                and osc_bridge.state.param_switches.get(1) is True)
    osc_bridge._handle_osc_message("/device/param/1/valueStr", ["Saw"])
    osc_config.encoders["knob_1"].range_index = 0   # param 1
    osc_config.encoders["knob_1"].value = 40
    recorder.sent.clear()
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("menu rotation steps one option",
                osc_config.encoders["knob_1"].value == 40 + _MENU_STEP
                and recorder.sent[-1] == ("/device/param/1/value",
                                          40 + _MENU_STEP))
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="left"))
    ok &= check("menu rotation counter-steps",
                osc_config.encoders["knob_1"].value == 40
                and recorder.sent[-1] == ("/device/param/1/value", 40))
    osc_config.encoders["knob_1"].value = 120
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("menu rotation clamps at max",
                osc_config.encoders["knob_1"].value == 127)
    level_before = osc_config.encoders["knob_1"].level
    recorder.sent.clear()
    osc_device.simulate_knob_press(1)
    ok &= check("menu press advances one option",
                recorder.sent[-1] == ("/device/param/1/value", 127)
                and osc_config.encoders["knob_1"].level == level_before)
    osc_bridge._handle_osc_message("/device/param/1/valueStr", ["Sine"])
    ok &= check("menu stays a menu across option changes",
                osc_bridge.state.param_menus.get(1) is True)
    osc_bridge._handle_osc_message("/device/param/1/valueStr", ["+0.5 dB"])
    ok &= check("signed numeric read-out is not a menu",
                osc_bridge.state.param_menus.get(1) is False)

    # --- bipolar (centre-referenced) detection from device read-outs ---
    osc_bridge._handle_osc_message("/device/param/2/valueStr", ["+45.00 st"])
    ok &= check("semitone read-out latches centre-referenced",
                osc_bridge.state.param_centered.get(2) is True)
    osc_bridge._handle_osc_message("/device/param/3/valueStr", ["-9.9 dB"])
    osc_bridge._handle_osc_message("/device/param/3/value", [69])
    ok &= check("dB read-out stays a plain dial",
                osc_bridge.state.param_centered.get(3, False) is False)
    osc_bridge._handle_osc_message("/device/param/4/valueStr", ["0.00 Hz"])
    osc_bridge._handle_osc_message("/device/param/4/value", [64])
    ok &= check("zero parked mid-range latches centre-referenced",
                osc_bridge.state.param_centered.get(4) is True)
    osc_bridge._handle_osc_message("/device/param/5/valueStr", ["0.00 ms"])
    osc_bridge._handle_osc_message("/device/param/5/value", [0])
    ok &= check("zero at the bottom stays a plain dial",
                osc_bridge.state.param_centered.get(5, False) is False)
    osc_bridge._handle_osc_message("/device/param/6/valueStr", ["0.50 Hz"])
    osc_bridge._handle_osc_message("/device/param/6/value", [72])
    ok &= check("non-zero mid-range read-out stays plain",
                osc_bridge.state.param_centered.get(6, False) is False)
    # Any signed read-out whose sign agrees with the side of centre the
    # value sits on is +/-: pre/post amounts, routing, env/LFO/EF mods.
    # Large dB values are levels, not amounts (Mix), and a sign on the
    # wrong side is a level too (Gain).
    osc_bridge._handle_osc_message("/device/param/7/valueStr", ["-0.22 Hz"])
    ok &= check("signed Hz read-out latches centre-referenced",
                osc_bridge.state.param_centered.get(7) is True)
    osc_bridge._handle_osc_message("/device/param/8/valueStr", ["-21.8 dB"])
    osc_bridge._handle_osc_message("/device/param/8/value", [55])
    ok &= check("large signed dB stays a plain dial",
                osc_bridge.state.param_centered.get(8, False) is False)
    osc_bridge._handle_osc_message("/device/param/3/valueStr", ["+1.7 dB"])
    osc_bridge._handle_osc_message("/device/param/3/value", [68])
    ok &= check("small signed dB right of centre latches (Pre)",
                osc_bridge.state.param_centered.get(3) is True)
    osc_bridge._handle_osc_message("/device/param/8/valueStr", ["-1.3 dB"])
    osc_bridge._handle_osc_message("/device/param/8/value", [60])
    ok &= check("small signed dB left of centre latches (Post)",
                osc_bridge.state.param_centered.get(8) is True)
    # Moss's unknown-unit format ("26 ?") is the LFO-phase signature -
    # no sign, no zero; the format alone signals bipolar, at any value.
    osc_bridge._handle_osc_message("/device/param/5/value", [68])
    osc_bridge._handle_osc_message("/device/param/5/valueStr", ["26 ?"])
    ok &= check("unknown-unit read-out latches centre-referenced",
                osc_bridge.state.param_centered.get(5) is True)
    osc_bridge._handle_osc_message("/device/param/6/value", [90])
    osc_bridge._handle_osc_message("/device/param/6/valueStr", ["9 ?"])
    ok &= check("unknown-unit read-out latches off-centre too",
                osc_bridge.state.param_centered.get(6) is True)
    # Moss pushes read-out and value in varying order: a stale value
    # must not block the latch once the consistent value lands.
    osc_bridge.state.param_centered.pop(7, None)
    osc_bridge.state.param_values[7] = 70      # stale, wrong side
    osc_bridge._handle_osc_message("/device/param/7/valueStr", ["-0.22 Hz"])
    ok &= check("signed read-out waits while the value is stale",
                osc_bridge.state.param_centered.get(7, False) is False)
    osc_bridge._handle_osc_message("/device/param/7/value", [60])
    ok &= check("consistent value landing later latches",
                osc_bridge.state.param_centered.get(7) is True)
    # The zero band is wider than dead centre.
    osc_bridge.state.param_centered.pop(6, None)
    osc_bridge.state.strs["/device/param/6/valueStr"] = ""
    osc_bridge._handle_osc_message("/device/param/6/value", [50])
    ok &= check("no read-out: no latch",
                osc_bridge.state.param_centered.get(6, False) is False)
    osc_bridge._handle_osc_message("/device/param/6/valueStr", ["0.00 st"])
    ok &= check("zero read-out off dead centre still latches",
                osc_bridge.state.param_centered.get(6) is True)
    osc_bridge.state.device_page_name = "LFO"
    osc_bridge._handle_osc_message("/device/page/selected/name", ["ADSR"])
    ok &= check("page change clears centred latches",
                not osc_bridge.state.param_centered)

    # --- device on/off rim: /device/bypass 1 = bypassed -> rim off ---
    osc_bridge._handle_osc_message("/device/bypass", [1])
    ok &= check("bypassed device: on/off rim off",
                osc_bridge.state.device_enabled is False)
    osc_bridge._handle_osc_message("/device/bypass", [0])
    ok &= check("active device: on/off rim on",
                osc_bridge.state.device_enabled is True)

    # --- track switching re-seeds the channel-strip indicators ---
    # Snapshot first: the later stepping / channel-strip assertions in
    # this file expect the pre-block track state.
    _saved_track = (
        osc_bridge.state.track_index,
        osc_bridge.state.track_mute,
        osc_bridge.state.track_solo,
        osc_bridge.state.track_recarm,
        osc_bridge.state.track_monitor,
        dict(osc_bridge.state.track_attrs),
    )
    osc_bridge.state.track_index = 3
    osc_bridge._handle_osc_message("/track/3/mute", [1])
    osc_bridge._handle_osc_message("/track/3/solo", [0])
    ok &= check("tracked track attrs apply + remember",
                osc_bridge.state.track_mute is True
                and osc_bridge.state.track_attrs[(3, "mute")] is True)
    recorder.sent.clear()
    osc_bridge._handle_osc_message("/track/4/selected", [1])
    ok &= check("switch to an unseen track requests a refresh",
                ("/refresh", None) in recorder.sent)
    osc_bridge._handle_osc_message("/track/selected/mute", [0])
    osc_bridge._handle_osc_message("/track/selected/solo", [1])
    ok &= check("selected-mirror attrs update the indicators",
                osc_bridge.state.track_mute is False
                and osc_bridge.state.track_solo is True)
    osc_bridge._handle_osc_message("/track/3/selected", [1])
    ok &= check("returning track re-seeds remembered attrs",
                osc_bridge.state.track_mute is True
                and osc_bridge.state.track_solo is False)
    (osc_bridge.state.track_index,
     osc_bridge.state.track_mute,
     osc_bridge.state.track_solo,
     osc_bridge.state.track_recarm,
     osc_bridge.state.track_monitor,
     osc_bridge.state.track_attrs) = _saved_track

    # --- mixer needles follow manual Bitwig moves (volume/pan feedback) ---
    saved_mx_page = osc_config.active_page
    mx_idx = next(i for i, p in enumerate(osc_config.pages)
                  if p.name == "Mixer")
    osc_config.set_active_page(mx_idx)
    saved_mx_track = osc_bridge.state.track_index
    saved_k1_val = osc_config.encoders["knob_1"].value
    osc_bridge.state.track_index = 3
    osc_config.encoders["knob_1"].range_index = 0
    osc_bridge._handle_osc_message("/track/3/volume", [100])
    ok &= check("manual track volume move syncs the knob needle",
                osc_config.encoders["knob_1"].value == 100)
    # Pan stayed on the mixer page (knob 2) - only the sends moved.
    saved_k2_val = osc_config.encoders["knob_2"].value
    osc_config.encoders["knob_2"].range_index = 0
    osc_bridge._handle_osc_message("/track/selected/pan", [40])
    ok &= check("selected-mirror pan move syncs the needle",
                osc_config.encoders["knob_2"].value == 40)
    osc_bridge._handle_osc_message("/track/5/volume", [10])
    ok &= check("another track's volume leaves the needle alone",
                osc_config.encoders["knob_1"].value == 100)
    osc_config.encoders["knob_1"].range_index = 1
    osc_bridge._handle_osc_message("/master/volume", [77])
    ok &= check("master volume move syncs the master knob",
                osc_config.encoders["knob_1"].value == 77)
    # The pan knob pairs with it: index 1 = Master Pan, same sync path.
    osc_config.encoders["knob_2"].range_index = 1
    osc_bridge._handle_osc_message("/master/pan", [30])
    ok &= check("master pan move syncs the paired pan knob",
                osc_config.encoders["knob_2"].value == 30)
    osc_config.encoders["knob_2"].range_index = 0
    osc_config.encoders["knob_1"].range_index = 0
    osc_bridge._mixer_last_write["/track/3/volume"] = 120
    osc_config.encoders["knob_1"].value = 0
    osc_bridge._handle_osc_message("/track/3/volume", [120])
    ok &= check("own volume write's echo does not drag the needle",
                osc_config.encoders["knob_1"].value == 0)
    osc_bridge._handle_osc_message("/track/5/selected", [1])
    ok &= check("track selection re-points the needles and drops guards",
                osc_bridge.state.track_index == 5
                and not osc_bridge._mixer_last_write)
    osc_bridge._handle_osc_message("/track/5/volume", [88])
    ok &= check("new track's volume syncs after the switch",
                osc_config.encoders["knob_1"].value == 88)
    osc_bridge.state.track_index = saved_mx_track
    osc_bridge._mixer_last_write.clear()
    osc_config.encoders["knob_1"].value = saved_k1_val
    osc_config.encoders["knob_2"].value = saved_k2_val
    # --- spectrum-zone knobs are inert (rotate + press send nothing) ---
    k3 = osc_config.encoders["knob_3"]   # Mixer zone knob: no ranges
    recorder.sent.clear()
    for mode in ("none", "osc"):
        k3.mode = mode
        osc_bridge._on_knob_rotate(
            ControlEvent("knob_rotate", knob=3, direction="right"))
        osc_bridge._on_knob_press(
            ControlEvent("knob_press", knob=3, state=1))
    ok &= check("spectrum-zone knobs send nothing", recorder.sent == [])
    osc_config.set_active_page(saved_mx_page)

    # --- first seed must NOT wipe latches the startup flush already set ---
    # Moss sends the valueStrs before the page-name message; clearing on
    # the first seed would erase the latches with no /refresh to re-set them.
    osc_bridge.state.device_page_name = ""
    osc_bridge.state.param_centered.clear()
    osc_bridge._handle_osc_message("/device/param/2/value", [64])
    osc_bridge._handle_osc_message("/device/param/2/valueStr", ["+0.47 st"])
    ok &= check("latch set by the flush before the page name",
                osc_bridge.state.param_centered.get(2) is True)
    osc_bridge._handle_osc_message("/device/page/selected/name", ["LFO"])
    ok &= check("first-seed page name keeps the flush's latches",
                osc_bridge.state.param_centered.get(2) is True)
    osc_bridge.state.device_name = ""
    osc_bridge._handle_osc_message("/device/name", ["Ladder"])
    ok &= check("first-seed device name keeps the flush's latches",
                osc_bridge.state.param_centered.get(2) is True)

    # --- device switch re-seeds: name change refreshes, last writes drop ---
    osc_bridge.state.device_name = "Phase-4"
    osc_bridge._param_last_write[1] = 55
    recorder.sent.clear()
    osc_bridge._handle_osc_message("/device/name", ["Phase-4"])
    ok &= check("same device name: nothing fires", recorder.sent == [])
    osc_bridge._handle_osc_message("/device/name", ["Oscilloscope"])
    ok &= check("device change re-refreshes for a full re-seed",
                recorder.sent == [("/refresh", None)])
    ok &= check("device change drops stale last writes",
                not osc_bridge._param_last_write)
    osc_bridge._param_last_write[2] = 77
    osc_bridge.state.device_page_name = "Common"
    osc_bridge._handle_osc_message("/device/page/selected/name", ["XY"])
    ok &= check("param page change drops stale last writes",
                not osc_bridge._param_last_write)

    # --- track stepping: bank-relative with a deck-side counter ---
    osc_config.set_active_page(1)  # Track page: key_8/9 = Track -/+
    recorder.sent.clear()
    osc_device.simulate_button(9, True)
    ok &= check("track step sends /track/+ and advances the counter",
                recorder.sent[-1][0] == "/track/+"
                and osc_bridge.state.track_index == 2)
    osc_bridge._handle_osc_message("/track/3/selected", [1])
    ok &= check("moss selection feedback sets the tracked index",
                osc_bridge.state.track_index == 3)
    osc_device.simulate_button(9, True)
    ok &= check("track step advances the counter to 4",
                recorder.sent[-1][0] == "/track/+"
                and osc_bridge.state.track_index == 4)
    osc_device.simulate_button(8, True)
    ok &= check("track step back returns the counter to 3",
                recorder.sent[-1][0] == "/track/-"
                and osc_bridge.state.track_index == 3)

    # --- /track/selected/... rewrites to the tracked track index ---
    osc_bridge.state.track_index = 3
    recorder.sent.clear()
    osc_device.simulate_button(7, True)   # Track page key_7 = Mute
    ok &= check("track-relative keys address the tracked track",
                recorder.sent[-1][0] == "/track/3/mute")
    track_knob = osc_config.pages[1].encoders["knob_1"]
    track_knob.value = 64
    osc_bridge._on_knob_rotate(
        ControlEvent("knob_rotate", knob=1, direction="right"))
    ok &= check("track-relative knob range addresses the tracked track",
                recorder.sent[-1][0] == "/track/3/volume")
    osc_bridge.state.track_index = 0
    recorder.sent.clear()
    osc_device.simulate_button(7, True)   # Track page key_7 = Mute
    ok &= check("no tracked index -> /track/selected/ passes through",
                recorder.sent[-1][0] == "/track/selected/mute")

    # --- channel-strip feedback lights only the tracked track ---
    osc_bridge.state.track_index = 3
    osc_bridge._handle_osc_message("/track/1/mute", [1])
    ok &= check("other track's mute feedback ignored",
                not osc_bridge.state.track_mute)
    osc_bridge._handle_osc_message("/track/3/mute", [1])
    ok &= check("tracked track's mute feedback lights Mute",
                osc_bridge.state.track_mute)
    osc_bridge._handle_osc_message("/track/3/recarm", [1])
    ok &= check("tracked track's recarm feedback lights Arm",
                osc_bridge.state.track_recarm)

    # --- Custom page: Moss's 20 actions spread over 4 subpages ---
    custom_idx = next(i for i, p in enumerate(osc_config.pages)
                      if p.name == "Custom")
    osc_config.set_active_page(custom_idx)
    ok &= check("subpage 0: actions 1-6 + bank keys",
                osc_config.buttons["key_10"].label == "Action 1"
                and osc_config.buttons["key_7"].label == "Action 6"
                and osc_config.buttons["key_8"].mode == "bank_up"
                and osc_config.buttons["key_9"].mode == "bank_down")
    # Display names: the settings-file reader feeds the labels; manual
    # config names win per slot; blanks fall back to "Action N".
    import app.bridge as _bm
    _saved_reader = _bm.read_action_names
    try:
        _bm.read_action_names = lambda: ["Prefs A", "Prefs B"] + [""] * 18
        osc_bridge.refresh_action_names()
        ok &= check("settings-file names feed the labels",
                    osc_config.buttons["key_10"].label == "Prefs A"
                    and osc_config.buttons["key_11"].label == "Prefs B"
                    and osc_config.buttons["key_12"].label == "Action 3")
        osc_config.custom_action_names = ["Manual A"]
        osc_bridge.refresh_action_names()
        ok &= check("manual names win over settings-file names",
                    osc_config.buttons["key_10"].label == "Manual A"
                    and osc_config.buttons["key_11"].label == "Prefs B")
    finally:
        osc_config.custom_action_names = []
        _bm.read_action_names = _saved_reader
        osc_bridge.refresh_action_names()
    recorder.sent.clear()
    osc_device.simulate_button(10, True)  # Action 1 key (top-left)
    ok &= check("action key sends /action/1 (number in the address path)",
                recorder.sent[-1] == ("/action/1", None))
    osc_device.simulate_button(9, True)   # Bank ▼ -> subpage 1
    ok &= check("bank down advances the subpage",
                osc_bridge.state.custom_subpage == 1
                and osc_config.buttons["key_10"].label == "Action 7"
                and osc_config.buttons["key_7"].label == "Action 12")
    recorder.sent.clear()
    osc_device.simulate_button(10, True)
    ok &= check("subpage 1 action key sends /action/7",
                recorder.sent[-1] == ("/action/7", None))
    recorder.sent.clear()
    osc_device.simulate_button(9, True)   # subpage 2
    osc_device.simulate_button(9, True)   # subpage 3
    ok &= check("last subpage: actions 19-20, slots past 20 blank",
                osc_bridge.state.custom_subpage == 3
                and osc_config.buttons["key_10"].label == "Action 19"
                and osc_config.buttons["key_11"].label == "Action 20"
                and osc_config.buttons["key_12"].label == ""
                and osc_config.buttons["key_12"].osc_address == "")
    osc_bridge.state.custom_subpage = 0
    osc_bridge._apply_custom_subpage()
    recorder.sent.clear()
    osc_device.simulate_button(8, True)   # Bank ▲ wraps to the last subpage
    ok &= check("bank up wraps + sends nothing over OSC",
                osc_bridge.state.custom_subpage == 3
                and recorder.sent == [])

    # --- moss_actions: Bitwig prefs parsing on synthetic bytes ---
    import tempfile
    from app.moss_actions import read_action_names as _ran

    def _pref_rec(sid: str, val: str) -> bytes:
        s, v = sid.encode(), val.encode()
        return (b"\x13\xde\x08\x00\x00\x00" + bytes([len(s)]) + s
                + b"\x00\x16"
                + b"\x13\xe2\x08\x00\x00\x00" + bytes([len(v)]) + v)

    fake = (_pref_rec("Action 1: Category", "Editing")
            + _pref_rec("Action 1: Editing Actions", "Redo")
            + _pref_rec("Action 2: Category", "Zooming")
            + _pref_rec("Action 3: Category", "Editing")
            + _pref_rec("Action 3: Editing Actions", "Cut")
            + _pref_rec("Pad Brightness", "90%"))
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "6.1.10.prefs"
        fp.write_bytes(fake)
        got = _ran(fp)
    ok &= check("prefs parser: category picks the action list",
                got[0] == "Redo" and got[1] == "" and got[2] == "Cut"
                and all(n == "" for n in got[3:]))

    # --- Stop All chains /stop: clips AND transport come to rest ---
    osc_config.set_active_page(next(i for i, p in enumerate(osc_config.pages)
                                    if p.name == "Clips"))
    recorder.sent.clear()
    osc_device.simulate_button(7, True)   # Clips key_7 = Stop All
    ok &= check("stop all sends /clip/stopall then /stop",
                recorder.sent[-2:] == [("/clip/stopall", None),
                                       ("/stop", None)])

    # --- formatted feedback feeds the pad read-outs ---
    osc_bridge._handle_osc_message("/track/3/volumeStr", ["-5.8 dB"])
    ok &= check("volumeStr feedback is stored for the pads",
                osc_bridge.state.strs.get("/track/3/volumeStr") == "-5.8 dB")

    # --- Spectrum Tap plugin feed: wire format + routing ---
    from app.osc import decode_message, encode_message
    wire = encode_message("/spectrum/levels", [0.5] * 16)
    addr, args = decode_message(wire)
    ok &= check("plugin OSC wire format decodes",
                addr == "/spectrum/levels" and len(args) == 16
                and abs(args[0] - 0.5) < 1e-6)

    class _FakeSpec:
        def __init__(self):
            self.fed = []

        def feed_external(self, levels):
            self.fed.append(list(levels))

    fake_spec = _FakeSpec()
    osc_bridge.spectrum = fake_spec
    osc_bridge._handle_osc_message("/spectrum/levels", [0.5] * 16)
    ok &= check("plugin feed routes into the spectrum engine",
                fake_spec.fed == [[0.5] * 16])
    # The plugin taps BEFORE Bitwig's master fader: the bridge rescales the
    # levels by the fader's linear gain from Moss's volumeStr read-out.
    osc_bridge._handle_osc_message("/master/volumeStr", ["-20.0 dB"])
    osc_bridge._handle_osc_message("/spectrum/levels", [0.8, 0.4] + [0.0] * 14)
    ok &= check("plugin levels follow the master fader gain (x0.1)",
                abs(fake_spec.fed[-1][0] - 0.08) < 1e-9
                and abs(fake_spec.fed[-1][1] - 0.04) < 1e-9)
    osc_bridge._handle_osc_message("/master/volumeStr", ["-inf dB"])
    osc_bridge._handle_osc_message("/spectrum/levels", [0.5] * 16)
    ok &= check("fader at -inf zeroes the feed",
                fake_spec.fed[-1] == [0.0] * 16)
    osc_bridge.state.strs.pop("/master/volumeStr", None)
    osc_bridge._handle_osc_message("/spectrum/levels", [0.5] * 16)
    ok &= check("no fader read-out yet -> unity gain",
                fake_spec.fed[-1] == [0.5] * 16)
    osc_bridge.spectrum = None

    # --- Strips page: VU storage, names, pair-toggle, VU enable ---
    strips_idx = next(i for i, p in enumerate(osc_config.pages)
                      if p.name == "Strips")
    osc_config.set_active_page(strips_idx)
    sk1 = osc_config.pages[strips_idx].encoders["knob_1"]
    ok &= check("strips knob 1 owns the track 1/2 pair",
                [r.osc_address for r in sk1.ranges]
                == ["/track/1/volume", "/track/2/volume"]
                and sk1.press_cycles_ranges)
    # VU feedback: normalised + stamped; names / exists / volumes stored.
    osc_bridge._handle_osc_message("/track/1/vu", [64])
    osc_bridge._handle_osc_message("/track/2/vu", [127])
    osc_bridge._handle_osc_message("/track/1/name", ["Drums"])
    osc_bridge._handle_osc_message("/track/3/exists", [0])
    osc_bridge._handle_osc_message("/track/2/volume", [100])
    ok &= check("VU levels normalise to 0..1 with a timestamp",
                abs(osc_bridge.state.track_vu[1] - 64 / 127) < 1e-9
                and osc_bridge.state.track_vu[2] == 1.0
                and osc_bridge.state.track_vu_ts.get(1, 0) > 0)
    ok &= check("track names / exists / volumes are remembered",
                osc_bridge.state.track_names.get(1) == "Drums"
                and osc_bridge.state.track_exists.get(3) is False
                and osc_bridge.state.track_vols.get(2) == 100)
    # Colours: Moss's "rgb(r,g,b)" format, numbered + selected-mirror.
    saved_ti = osc_bridge.state.track_index
    osc_bridge._handle_osc_message("/track/1/color", ["rgb(255, 97, 12)"])
    osc_bridge.state.track_index = 4
    osc_bridge._handle_osc_message("/track/selected/color",
                                   ["rgb(10, 20, 30)"])
    osc_bridge._handle_osc_message("/track/selected/vu", [64])
    ok &= check("track colours parse (numbered + selected mirror)",
                osc_bridge.state.track_colors.get(1) == (255, 97, 12)
                and osc_bridge.state.track_colors.get(4) == (10, 20, 30))
    ok &= check("selected-mirror VU lands on the tracked track",
                abs(osc_bridge.state.track_vu.get(4, 0.0) - 64 / 127) < 1e-9)
    osc_bridge.state.track_index = saved_ti
    # Bank keys: press fires Moss's bank-page scroll followed by a
    # /refresh (the new bank's state lands immediately); the position
    # pushes keep the range labels live.
    recorder.sent.clear()
    osc_device.simulate_button(8, True)
    osc_device.simulate_button(9, True)
    ok &= check("bank keys page the track bank by 8",
                recorder.sent[-4:] == [("/track/bank/page/-", None),
                                       ("/refresh", None),
                                       ("/track/bank/page/+", None),
                                       ("/refresh", None)])
    # The bank re-points /track/{1-8} at other tracks: a press drops the
    # value-based write guards, so a collision cannot be mistaken for
    # our own echo and freeze the needle.
    osc_bridge._mixer_last_write["/track/1/volume"] = 67
    osc_device.simulate_button(9, True)
    ok &= check("bank key press drops the mixer write guards",
                not osc_bridge._mixer_last_write)
    for n, p in enumerate(range(0, 8), start=1):
        osc_bridge._handle_osc_message(f"/track/{n}/position", [p])
    ok &= check("bank labels read the first block",
                osc_bridge.state.bank_range == ("1-8", "9-16"))
    # A scroll made in Bitwig itself (position pushes, no key press)
    # drops the guards the same way.
    osc_bridge._mixer_last_write["/track/1/volume"] = 67
    for n, p in enumerate(range(8, 16), start=1):
        osc_bridge._handle_osc_message(f"/track/{n}/position", [p])
    ok &= check("a bank scroll drops the mixer write guards too",
                not osc_bridge._mixer_last_write)
    ok &= check("bank labels follow the position pushes",
                osc_bridge.state.bank_range == ("9-16", "17-24"))
    for n, p in enumerate(range(16, 24), start=1):
        osc_bridge._handle_osc_message(f"/track/{n}/position", [p])
    osc_bridge._handle_osc_message("/track/8/exists", [0])
    ok &= check("a partial last bank reads its real end",
                osc_bridge.state.bank_range == ("17-23", "25-32"))
    osc_bridge._handle_osc_message("/track/8/exists", [1])
    # Diagnostic trail: bank presses and volume pushes leave a line each
    # (the after-the-fact debug trail for live Strips sessions).
    import tempfile
    from pathlib import Path as _Path
    with tempfile.TemporaryDirectory() as td:
        osc_bridge.diag_path = _Path(td) / "diag.log"
        osc_device.simulate_button(8, True)
        osc_bridge._handle_osc_message("/track/1/volume", [55])
        text = osc_bridge.diag_path.read_text(encoding="utf-8")
        osc_bridge.diag_path = None
    ok &= check("diagnostic trail logs bank presses + volume pushes",
                "KEY-OSC /track/bank/page/-" in text
                and "VOL /track/1/volume 55" in text)
    # Master attribute pushes light the Strips page's channel-strip rims.
    osc_bridge._handle_osc_message("/master/mute", [1])
    osc_bridge._handle_osc_message("/master/solo", [1])
    ok &= check("master mute/solo feedback is stored",
                osc_bridge.state.master_mute is True
                and osc_bridge.state.master_solo is True)
    osc_bridge._handle_osc_message("/master/mute", [0])
    osc_bridge._handle_osc_message("/master/solo", [0])
    ok &= check("master feedback clears",
                osc_bridge.state.master_mute is False
                and osc_bridge.state.master_solo is False)
    # Rotation writes the absolute track address of the active pair member.
    recorder.sent.clear()
    sk1.range_index = 0
    sk1.value = 64
    osc_device.simulate_knob_rotate(1, "right")
    ok &= check("strips rotation writes the active track's volume",
                recorder.sent[-1][0] == "/track/1/volume")
    # Press toggles the pair member AND parks on its known fader value.
    sk1.value = 10
    osc_device.simulate_knob_press(1)
    ok &= check("press toggles the pair and re-seeds the fader position",
                sk1.range_index == 1 and sk1.value == 100)
    osc_device.simulate_knob_press(1)
    ok &= check("press toggles back to the first pair member",
                sk1.range_index == 0)
    # Page entry re-enables Moss's VU notifications (Moss restarts forget).
    recorder.sent.clear()
    osc_bridge.on_page_entered("Strips")
    ok &= check("entering the Strips page re-enables VU",
                ("/track/vu", 1) in recorder.sent)
    osc_bridge.on_page_entered("Mixer")   # other pages: no VU traffic
    n_vu = sum(1 for a, _v in recorder.sent if a == "/track/vu")
    ok &= check("other pages send no VU enable", n_vu == 1)
    # Startup: a fresh bridge enables VU right after attaching.
    boot_bridge = Bridge(default_config(), CapturingMidi(), MockDevice())
    boot_rec = OscRecorder()
    boot_bridge.osc = boot_rec
    boot_bridge.attach()
    ok &= check("startup enables Moss VU notifications",
                ("/track/vu", 1) in boot_rec.sent)
    boot_bridge.detach()
    osc_config.set_active_page(mx_idx)

    # --- Navigation knob banks: Layout Mix/Mixer -> mixer, Arrange -> arranger.
    # Pressing only rewrites the knob fields + fires the key's OSC command
    # (no knob rotation, so no simulated input is emitted). ---
    nav_idx = next(i for i, p in enumerate(osc_config.pages)
                   if p.name == "Navigation")
    osc_config.set_active_page(nav_idx)
    nav = osc_config.pages[nav_idx]
    ok &= check("Navigation knobs start on the arranger (sim) bank",
                nav.encoders["knob_1"].mode == "sim"
                and nav.encoders["knob_1"].label == "Zoom")
    recorder.sent.clear()
    osc_device.simulate_button(5, True)      # Layout Mix
    osc_device.simulate_button(5, False)
    ok &= check("Layout Mix still fires /layout/mix",
                ("/layout", "mix") in recorder.sent)
    ok &= check("Layout Mix flips the knobs to the mixer (OSC) bank",
                nav.encoders["knob_1"].mode == "osc"
                and nav.encoders["knob_1"].osc_address
                == "/track/selected/volume"
                and nav.encoders["knob_1"].label == "Track Volume"
                and nav.encoders["knob_4"].label == "Crossfade"
                and nav.encoders["knob_4"].osc_address == "/crossfade")
    recorder.sent.clear()
    osc_device.simulate_button(6, True)      # Layout Arrange
    osc_device.simulate_button(6, False)
    ok &= check("Layout Arrange still fires /layout/arrange",
                ("/layout", "arrange") in recorder.sent)
    ok &= check("Layout Arrange flips the knobs back to arranger (sim)",
                nav.encoders["knob_1"].mode == "sim"
                and nav.encoders["knob_1"].sim == "ctrl_wheel"
                and nav.encoders["knob_1"].label == "Zoom")

    print("ALL PASS" if ok else "SOME FAILURES")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())