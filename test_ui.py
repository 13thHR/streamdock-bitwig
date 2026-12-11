"""Headless smoke test for the PySide6 UI (offscreen platform)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtWidgets import QApplication

from app.bridge import Bridge
from app.config import default_config
from app.device import MockDevice
from app.display import DisplayController, knob_readout_text
from app.midi import MidiBridge
from app.ui.main_window import MainWindow


def main() -> int:
    # Deterministic action names: never read the real Bitwig settings file.
    import app.bridge as _bridge_mod
    _bridge_mod.read_action_names = lambda: [""] * 20
    config = default_config()
    # Isolate from a live Moss: never bind the feedback port, so real
    # Bitwig responses can't race the test's injected state (the device
    # /track asserts read state the test controls exclusively).
    config.osc_listen_port = 0
    midi = MidiBridge()
    device = MockDevice()
    device.start()
    bridge = Bridge(config, midi, device)
    display = DisplayController(device, config)

    app = QApplication(sys.argv)
    window = MainWindow(config, midi, device, bridge, display,
                        Path("config/config.test.json"))
    print("  [PASS] MainWindow constructed")

    # Selecting a control drives the mapping panel.
    window.device_view._select("key_5")
    assert window.mapping_panel.title.text() == "Key 5", window.mapping_panel.title.text()
    print("  [PASS] selecting key_5 updates mapping panel")

    # Editing the label writes back to the config.
    window.mapping_panel.label_edit.setText("HelloBitwig")
    assert config.buttons["key_5"].label == "HelloBitwig", config.buttons["key_5"].label
    print("  [PASS] label edit writes to config")

    # "keys" mode: combo field enabled only in that mode, writes back.
    mp = window.mapping_panel
    modes = [mp.mode.itemText(i) for i in range(mp.mode.count())]
    assert "keys" in modes, modes
    mp.mode.setCurrentText("keys")
    assert mp.keys_edit.isEnabled()
    mp.keys_edit.setText("ctrl+shift+a")
    assert config.buttons["key_5"].mode == "keys"
    assert config.buttons["key_5"].keys == "ctrl+shift+a"
    mp.mode.setCurrentText("osc")
    assert not mp.keys_edit.isEnabled()
    print("  [PASS] keys mode + combo field write to config")

    # Encoder selection + level cycling through the UI path.
    window.device_view._select("knob_1")
    before = config.encoders["knob_1"].level
    device.simulate_knob_press(1)
    after = config.encoders["knob_1"].level
    assert after != before, (before, after)
    print(f"  [PASS] knob press cycles level {before} -> {after}")

    # Feedback parsing (transport sysex) updates state.
    bridge._handle_feedback(_sysex([0x7D, 0x01, 127, 0, 0]))
    assert bridge.state.playing is True
    print("  [PASS] transport feedback parsed")

    # Page-entry side effect: entering the Mixer page opens Bitwig's mix
    # layout; "/layout/mix" must leave as "/layout" + the value "mix".
    class _Recorder:
        def __init__(self):
            self.sent = []

        def send(self, host, port, address, *values):
            self.sent.append((address, values))
            return True

    rec = _Recorder()
    bridge.osc = rec
    mixer_idx = next(i for i, p in enumerate(config.pages)
                     if p.name == "Mixer")
    window._switch_page(mixer_idx)
    assert rec.sent and rec.sent[-1] == ("/layout", ("mix",)), rec.sent
    print("  [PASS] entering the Mixer page opens the mix layout")
    window._switch_page(0)
    count = len(rec.sent)
    window._switch_page(mixer_idx)
    assert len(rec.sent) == count + 1, rec.sent
    print("  [PASS] re-entering the Mixer page fires exactly once")

    # Volume pads show Moss's dB string instead of the raw 0-MAX number.
    em = config.pages[0].encoders["knob_1"]   # range 0 = Track Volume
    bridge.state.track_index = 1
    bridge.state.strs["/track/1/volumeStr"] = "-5.8 dB"
    assert knob_readout_text(em, bridge.state) == "-5.8 dB"
    print("  [PASS] volume pad read-out shows Moss's dB string")

    # Pan pads: Moss's panStr read-out + centre-referenced horizontal meter.
    # (Pan stayed on knob 2 of the mixer pages - only Send 1/2 moved.)
    from app.icons import render_knob_face
    pan = config.pages[0].encoders["knob_2"]   # range = Track Pan
    bridge.state.strs["/track/1/panStr"] = "-40.0 %"
    assert knob_readout_text(pan, bridge.state) == "-40.0 %"
    for v in (0, 64, 127):
        img = render_knob_face(label="Pan", value=v, horizontal=True,
                               text="-40.0 %")
        assert img.size[0] > 0 and img.size[1] > 0
    print("  [PASS] pan pad shows panStr + horizontal meter")

    # Master pairing: one swipe puts volume AND pan on the master targets
    # (index 1 on both knobs); the pan pad then reads /master/panStr.
    from app.display import knob_label
    vol = config.pages[0].encoders["knob_1"]
    vol.range_index = 1
    pan.range_index = 1
    bridge.state.strs["/master/panStr"] = "+12.0 %"
    assert knob_readout_text(pan, bridge.state) == "+12.0 %"
    assert knob_label(pan) == "Master Pan"
    vol.range_index = 0
    pan.range_index = 0
    print("  [PASS] master-pan pad reads /master/panStr when paired")

    # Strips page: two-track strip faces + the VU decay maths.
    import time as _time
    from app.display import _strip_pad_data, key_face, vu_display_level
    from app.icons import TOUCH_KEY_SIZE, render_track_strips_face
    strips_page = next(p for p in config.pages if p.name == "Strips")
    config.set_active_page(next(i for i, p in enumerate(config.pages)
                                if p.name == "Strips"))
    bridge.state.track_names[1] = "Drums"
    bridge.state.track_vu[1] = 0.8
    bridge.state.track_vu_ts[1] = _time.monotonic()
    bridge.state.track_colors[1] = (255, 97, 12)
    strips, active = _strip_pad_data(config, bridge.state, 1,
                                     _time.monotonic())
    assert strips[0]["name"] == "Drums"
    assert strips[0]["levels"][0] > 0.7   # fresh push: barely decayed
    assert strips[0]["color"] == (255, 97, 12)
    assert strips[0]["track"] == 1 and strips[1]["track"] == 2
    assert active == 0
    # Needle volumes: the knob-driven strip shows the live knob position,
    # the pair's other track shows its last known fader (None until Moss
    # pushes one).
    knob1 = config.encoders["knob_1"]
    assert strips[0]["volume"] == knob1.value / 127.0
    assert strips[1]["volume"] is None
    bridge.state.track_vols[2] = 100
    strips2, _ = _strip_pad_data(config, bridge.state, 1,
                                 _time.monotonic())
    assert abs(strips2[1]["volume"] - 100 / 127.0) < 1e-9
    img = render_track_strips_face(strips, active)
    assert img.size == TOUCH_KEY_SIZE
    face = key_face(config, "key_1", bridge.state)
    assert face is not None and face.size == TOUCH_KEY_SIZE
    # Decay: full within the grace, zero after the fall, between in time.
    now = _time.monotonic()
    assert vu_display_level(0.8, now, now) == 0.8
    assert vu_display_level(0.8, now - 1.0, now) == 0.0
    mid = vu_display_level(0.8, now - 0.35, now)
    assert 0.0 < mid < 0.8
    # Bank keys render the live range labels (config label untouched).
    bridge.state.bank_range = ("9-16", "17-24")
    assert key_face(config, "key_8", bridge.state) is not None
    assert key_face(config, "key_9", bridge.state) is not None
    assert config.buttons["key_8"].label == "1-8"
    bridge.state.bank_range = ("1-8", "9-16")
    config.set_active_page(0)
    print("  [PASS] strips face renders + VU decays over time")

    # Device param pads: Moss's real name + valueStr read-out + dial face.
    from app.display import knob_label
    from app.icons import render_dial_face
    dev_idx = next(i for i, p in enumerate(config.pages)
                   if p.name == "Device")
    dpm = config.pages[dev_idx].encoders["knob_1"]   # range 0 = param 1
    bridge.state.param_names[1] = "Filt Freq"
    bridge.state.strs["/device/param/1/valueStr"] = "70.5 Hz"
    assert knob_readout_text(dpm, bridge.state) == "70.5 Hz"
    assert knob_label(dpm, bridge.state) == "Filt Freq"
    bridge.state.param_exists[1] = False
    assert knob_readout_text(dpm, bridge.state) == "--"
    assert knob_label(dpm, bridge.state) == "Filt Freq"
    img = render_dial_face(label="Filt Freq", value=32, text="70.5 Hz")
    assert img.size == (176, 112), img.size
    # The dial must visibly react to the value and to the dim flag.
    i_low = render_dial_face(label="X", value=0)
    i_high = render_dial_face(label="X", value=127)
    i_lit = render_dial_face(label="X", value=64)
    i_dim = render_dial_face(label="X", value=64, dim=True)
    assert i_low.tobytes() != i_high.tobytes()
    assert i_lit.tobytes() != i_dim.tobytes()
    print("  [PASS] device param pads show name + valueStr + dial face")

    # Bipolar (pitch-like) params: the dial draws centre-referenced,
    # matched on Moss's parameter name.
    from app.display import dial_centered
    bridge.state.param_exists[1] = True
    bridge.state.param_names[1] = "Filt Freq"
    assert dial_centered(bridge.state, 1) is False
    bridge.state.param_names[1] = "Pitch"
    assert dial_centered(bridge.state, 1) is True
    bridge.state.param_names[1] = "Detune"
    assert dial_centered(bridge.state, 1) is True
    assert dial_centered(None, 1) is False
    c64 = render_dial_face(label="X", value=64, text="0 st", centered=True)
    u64 = render_dial_face(label="X", value=64, text="0 st")
    c32 = render_dial_face(label="X", value=32, text="-12 st", centered=True)
    assert c64.tobytes() != u64.tobytes()   # centre: no arc vs half-ring arc
    assert c64.tobytes() != c32.tobytes()   # arc side follows the rotation
    print("  [PASS] pitch-param dial draws centre-referenced")

    # Switch-type params (boolean valueStr) get the toggle face.
    from app.display import knob_pad_face
    from app.icons import render_switch_face
    bridge.state.param_switches[1] = True
    bridge.state.param_names[1] = "Keytrack"
    dpm.value = 127
    face = knob_pad_face(dpm, bridge.state)
    assert face.tobytes() == render_switch_face(label="Keytrack", on=True,
                                                text="ON").tobytes()
    dpm.value = 0
    face = knob_pad_face(dpm, bridge.state)
    assert face.tobytes() == render_switch_face(label="Keytrack", on=False,
                                                text="OFF").tobytes()
    print("  [PASS] switch params draw the toggle face")

    # Menu-type params (option-name valueStr) get the dropdown face.
    from app.display import knob_pad_face
    from app.icons import render_menu_face
    bridge.state.param_switches[1] = False
    bridge.state.param_menus[1] = True
    bridge.state.strs["/device/param/1/valueStr"] = "Saw"
    dpm.value = 64
    face = knob_pad_face(dpm, bridge.state)
    assert face.tobytes() == render_menu_face(
        label="Keytrack", text="Saw").tobytes()
    bridge.state.param_exists[1] = False
    face = knob_pad_face(dpm, bridge.state)
    assert face.tobytes() == render_menu_face(
        label="Keytrack", text="--", dim=True).tobytes()
    bridge.state.param_exists[1] = True
    bridge.state.param_menus[1] = False
    print("  [PASS] menu params draw the dropdown face")

    # Bipolar params latch the centre-referenced dial from device data.
    bridge.state.param_centered[1] = True
    bridge.state.param_names[1] = "LFO %"
    bridge.state.strs["/device/param/1/valueStr"] = "0.00 st"
    dpm.value = 64
    face = knob_pad_face(dpm, bridge.state)
    assert face.tobytes() == render_dial_face(
        label="LFO %", value=64, text="0.00 st", centered=True).tobytes()
    bridge.state.param_centered[1] = False
    print("  [PASS] bipolar params draw the 12-o'clock dial")

    # The unknown-unit placeholder is stripped from the pad read-out.
    bridge.state.strs["/device/param/1/valueStr"] = "26 ?"
    assert knob_readout_text(dpm, bridge.state) == "26"
    print("  [PASS] unknown-unit read-out shows the bare value")

    # The Device page Indicator key shows device + param-page names.
    from app.config import ButtonMap
    from app.display import button_face
    from app.icons import render_text_face
    bridge.state.device_name = "Ladder"
    bridge.state.device_page_name = "LFO"
    indicator = ButtonMap(label="Indicator", role="deviceinfo")
    face = button_face(indicator, 7, bridge.state)
    assert face.tobytes() == render_text_face("Ladder", "LFO").tobytes()
    assert face.tobytes() != render_text_face("", "").tobytes()
    # Device name (neon green) centred in the upper half, page name
    # (orange) in the lower half, with clear space between.
    from app.icons import BITWIG_GREEN as _GREEN
    from app.icons import BITWIG_ORANGE as _ORANGE
    img = render_text_face("Ladder", "LFO")
    px = img.load()
    iw, ih = img.size
    green = tuple(int(_GREEN[i:i + 2], 16) for i in (1, 3, 5))
    orange = tuple(int(_ORANGE[i:i + 2], 16) for i in (1, 3, 5))
    g_rows = [y for y in range(ih)
              if any(px[x, y] == green for x in range(iw))]
    o_rows = [y for y in range(ih)
              if any(px[x, y] == orange for x in range(iw))]
    assert g_rows and o_rows, "one of the two lines is missing"
    assert max(g_rows) < ih // 2, "device name not in the upper half"
    assert min(o_rows) >= ih // 2, "page name not in the lower half"
    assert min(o_rows) - max(g_rows) >= 5, "lines too close together"
    print("  [PASS] indicator: device green upper, page orange lower")

    # The Device On/Off rim follows the device's enabled state.
    bridge.state.device_enabled = True
    dev_btn = ButtonMap(label="Device On/Off", role="device")
    on_face = button_face(dev_btn, 7, bridge.state)
    bridge.state.device_enabled = False
    off_face = button_face(dev_btn, 7, bridge.state)
    assert on_face.tobytes() != off_face.tobytes(), "rim did not change"
    print("  [PASS] device on/off rim follows enabled state")

    # Bank ▲/▼ keys: the triangles become vector arrows above "Bank"
    # (no tofu), and the up/down faces must differ.
    from app.icons import render_key as _rk
    up_face = _rk("Bank ▲")
    down_face = _rk("Bank ▼")
    assert up_face.tobytes() == _rk("Bank", icon="up").tobytes(), \
        "up arrow not extracted from the label"
    assert up_face.tobytes() != down_face.tobytes(), "up/down faces identical"
    bpx = up_face.load()
    bw, bh = up_face.size
    assert any(bpx[x, y] == orange for y in range(bh) for x in range(bw)), \
        "no orange arrow pixels on the bank face"
    print("  [PASS] bank keys: vector up/down arrows render")

    # --- N4-replica chrome: subpage strip + mapping drawer ---
    window.config.set_active_page(next(
        i for i, p in enumerate(window.config.pages) if p.name == "Custom"))
    window._on_page_changed()
    assert len(window._subpage_buttons) == 4, \
        "Custom page must show four subpage boxes"
    window._on_subpage_clicked(2)
    assert window.bridge.state.custom_subpage == 2
    assert window.config.buttons["key_10"].label == "Action 13"
    window.config.set_active_page(0)
    window._on_page_changed()
    assert len(window._subpage_buttons) == 1, \
        "plain pages show a single box"
    window.mapping_dock.setVisible(False)
    assert window.mapping_dock.isHidden(), "drawer can be closed"
    window.device_view._select("key_6")
    assert not window.mapping_dock.isHidden(), \
        "selecting a control opens the mapping drawer"
    print("  [PASS] subpage strip + mapping drawer")

    # --- Regression: a knob-bank flip must re-push the pads ---
    # Flipping the bank swaps each knob's label/mode without moving its
    # value; the pad re-push snapshot has to notice that, or the pads stay
    # stale until the next page switch (the bug this guards).
    nav_idx = next(i for i, p in enumerate(window.config.pages)
                   if p.name == "Navigation")
    window.config.set_active_page(nav_idx)
    window._last_active_page = nav_idx        # keep _on_bridge_update from re-switching
    snap0 = window._encoder_snapshot()
    window.bridge._select_knob_bank(1)        # Layout Mix -> mixer (OSC) bank
    snap1 = window._encoder_snapshot()
    assert snap0 != snap1, "bank flip must change the encoder snapshot"
    assert window.config.encoders["knob_1"].label == "Track Volume"
    assert window.config.encoders["knob_1"].mode == "osc"
    window.bridge._select_knob_bank(0)        # back to the arranger (sim) bank
    assert window.config.encoders["knob_1"].label == "Zoom"
    window.config.set_active_page(0)
    print("  [PASS] knob-bank flip changes the pad snapshot (re-push)")

    window.close()
    print("UI TEST OK")
    return 0


def _sysex(payload):
    import mido
    return mido.Message("sysex", data=payload)


if __name__ == "__main__":
    raise SystemExit(main())