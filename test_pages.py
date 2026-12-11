"""Tests for the page system: defaults, independence, navigation, page modes,
legacy-config migration, and the Moss-only translation toggle.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.bridge import Bridge
from app.config import (AppConfig, _NAV_KNOB_BANKS, apply_moss_only,
                        default_config)
from app.device import MockDevice
from app.midi import MidiBridge


def check(label, cond):
    status = "PASS" if cond else "FAIL"
    print(f"  [{status}] {label}")
    return bool(cond)


class CapturingMidi(MidiBridge):
    def __init__(self):
        super().__init__()
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)


def main() -> int:
    ok = True

    # --- defaults ---
    config = default_config()
    ok &= check("default config has 11 pages", len(config.pages) == 11)
    ok &= check("page names",
                [p.name for p in config.pages]
                == ["Transport", "Track", "Device", "Clips", "Editing",
                    "Navigation", "Mixer", "Sends", "Strips", "Project",
                    "Custom"])
    ok &= check("touch pads are pure knob read-outs",
                all(pg.buttons["key_1"].mode == "none"
                    for pg in config.pages))
    ok &= check("buttons proxy the active page",
                config.buttons["key_5"].label == "Play")
    ok &= check("transport keys carry DAW icons",
                config.buttons["key_5"].icon == "play"
                and config.buttons["key_6"].icon == "stop"
                and config.buttons["key_7"].icon == "record")
    ok &= check("Play and Stop are separate keys",
                config.buttons["key_5"].note == 36
                and config.buttons["key_6"].note == 37)
    ok &= check("swipes default to knob-range cycling",
                config.swipes["swipe_left"].mode == "range_prev"
                and config.swipes["swipe_right"].mode == "range_next")
    ok &= check("deck navigation keys replace the strip for pages",
                config.buttons["key_13"].mode == "page_prev"
                and config.buttons["key_14"].mode == "page_next")
    ok &= check("starter knobs carry ranges",
                len(config.encoders["knob_1"].ranges) >= 2
                and config.encoders["knob_1"].current_range() is not None)
    # Device + Custom pages pair params 1-4 with 5-8: a strip swipe reveals
    # the rest of the device page's parameters on the same four knobs.
    ok &= check("device knobs pair params 1-4 with 5-8",
                all([r.osc_address
                     for r in next(p for p in config.pages
                                   if p.name == nm
                                   ).encoders[f"knob_{k}"].ranges]
                    == [f"/device/param/{k}/value",
                        f"/device/param/{k + 4}/value"]
                    for nm in ("Device", "Custom")
                    for k in (1, 2, 3, 4)))

    # --- Sends page + spectrum zone ---
    sends = next(p for p in config.pages if p.name == "Sends")
    ok &= check("Sends page carries just Send 1 + Send 2",
                [[r.osc_address for r in sends.encoders[f"knob_{k}"].ranges]
                 for k in (1, 2)]
                == [["/track/selected/send/1/volume"],
                    ["/track/selected/send/2/volume"]]
                and not sends.encoders["knob_3"].ranges
                and not sends.encoders["knob_4"].ranges)
    ok &= check("mixer-family pages zone the freed knobs 3-4",
                all(p.spectrum_keys == [3, 4] for p in config.pages
                    if p.name in ("Transport", "Track", "Mixer", "Project")))
    ok &= check("zone knobs are inert",
                all(p.encoders[f"knob_{k}"].mode == "none"
                    for p in config.pages for k in p.spectrum_keys))
    ok &= check("knob 2 pairs Track/Master Pan on the mixer pages",
                all([r.osc_address for r in p.encoders["knob_2"].ranges]
                    == ["/track/selected/pan", "/master/pan"]
                    for p in config.pages
                    if p.name in ("Transport", "Track", "Mixer", "Project")))
    ok &= check("Clips zones the freed knobs 2-3, Crossfade stays",
                next(p for p in config.pages
                     if p.name == "Clips").spectrum_keys == [2, 3]
                and [r.osc_address
                     for r in next(p for p in config.pages
                                   if p.name == "Clips"
                                   ).encoders["knob_1"].ranges]
                == ["/crossfade"])
    ok &= check("Sends page continues the spectrum on knobs 3-4",
                sends.spectrum_keys == [3, 4])
    ok &= check("no send ranges left outside the Sends page",
                not any("/send/" in (r.osc_address or "")
                        for p in config.pages if p.name != "Sends"
                        for em in p.encoders.values()
                        for r in em.ranges))
    ok &= check("Navigation mixer bank carries no sends",
                not any("send" in addr
                        for _label, _mode, addr in _NAV_KNOB_BANKS[1]))

    # --- migration: a saved pre-restructure config gets restructured ---
    legacy = default_config().to_dict()
    legacy["pages"] = [p for p in legacy["pages"]
                       if p["name"] not in ("Sends", "Strips")]
    for pg in legacy["pages"]:
        pg["spectrum_keys"] = []
        pg["track_strip_keys"] = []
    mix = next(p for p in legacy["pages"] if p["name"] == "Mixer")
    mix["encoders"]["knob_2"]["ranges"] = [
        {"label": "Track Pan", "osc_address": "/track/selected/pan",
         "cc": None},
        {"label": "Send 1", "osc_address": "/track/selected/send/1/volume",
         "cc": None}]
    mix["encoders"]["knob_3"]["ranges"] = [
        {"label": "Send 1", "osc_address": "/track/selected/send/1/volume",
         "cc": None},
        {"label": "Send 2", "osc_address": "/track/selected/send/2/volume",
         "cc": None}]
    mix["encoders"]["knob_4"]["ranges"] = [
        {"label": "Send 2", "osc_address": "/track/selected/send/2/volume",
         "cc": None}]
    clips = next(p for p in legacy["pages"] if p["name"] == "Clips")
    clips["encoders"]["knob_1"]["ranges"] = [
        {"label": "Crossfade", "osc_address": "/crossfade", "cc": None},
        {"label": "Send 1", "osc_address": "/track/selected/send/1/volume",
         "cc": None}]
    clips["encoders"]["knob_2"]["ranges"] = [
        {"label": "Send 1", "osc_address": "/track/selected/send/1/volume",
         "cc": None},
        {"label": "Send 2", "osc_address": "/track/selected/send/2/volume",
         "cc": None}]
    clips["encoders"]["knob_3"]["ranges"] = [
        {"label": "Send 2", "osc_address": "/track/selected/send/2/volume",
         "cc": None}]
    migrated = AppConfig.from_dict(legacy)
    ok &= check("migration re-inserts Sends after Mixer",
                [p.name for p in migrated.pages]
                == ["Transport", "Track", "Device", "Clips", "Editing",
                    "Navigation", "Mixer", "Sends", "Strips", "Project",
                    "Custom"])
    ok &= check("migrated pages speak OSC in a Moss-only deck",
                next(p for p in migrated.pages
                     if p.name == "Sends").encoders["knob_1"].mode == "osc"
                and next(p for p in migrated.pages
                         if p.name == "Strips").encoders["knob_1"].mode
                == "osc")
    mmix = next(p for p in migrated.pages if p.name == "Mixer")
    ok &= check("migration zones only the fully-freed knobs (3-4)",
                mmix.spectrum_keys == [3, 4]
                and all(mmix.encoders[f"knob_{k}"].mode == "none"
                        and not mmix.encoders[f"knob_{k}"].ranges
                        for k in (3, 4)))
    ok &= check("migration keeps the non-send range on a shared knob",
                [r.osc_address for r in mmix.encoders["knob_2"].ranges]
                == ["/track/selected/pan", "/master/pan"]
                and mmix.encoders["knob_2"].mode != "none"
                and mmix.encoders["knob_2"].osc_address
                == "/track/selected/pan")
    mclips = next(p for p in migrated.pages if p.name == "Clips")
    ok &= check("migration keeps Crossfade on the Clips knob",
                [r.osc_address for r in mclips.encoders["knob_1"].ranges]
                == ["/crossfade"] and mclips.spectrum_keys == [2, 3])
    ok &= check("migration leaves non-send knobs alone",
                [r.osc_address for r in mmix.encoders["knob_1"].ranges]
                == ["/track/selected/volume", "/master/volume"])
    again = AppConfig.from_dict(migrated.to_dict())
    ok &= check("migration is idempotent",
                [p.name for p in again.pages]
                == [p.name for p in migrated.pages]
                and next(p for p in again.pages
                         if p.name == "Mixer").spectrum_keys == [3, 4])

    # --- migration: Master Pan pairs the pan knob with the volume knob ---
    old_shape = default_config().to_dict()
    for pg in old_shape["pages"]:
        if pg["name"] in ("Transport", "Track", "Mixer", "Project"):
            # undo the pairing: knob 2 back to Track Pan alone, and the
            # volume knob left sitting on Master Volume (index 1)
            pg["encoders"]["knob_2"]["ranges"] = [
                {"label": "Track Pan", "osc_address": "/track/selected/pan",
                 "cc": None}]
            pg["encoders"]["knob_1"]["range_index"] = 1
    paired = AppConfig.from_dict(old_shape)
    mixer_pages = ("Transport", "Track", "Mixer", "Project")
    ok &= check("master-pan migration adds the paired range",
                all([r.osc_address for r in p.encoders["knob_2"].ranges]
                    == ["/track/selected/pan", "/master/pan"]
                    for p in paired.pages if p.name in mixer_pages))
    ok &= check("master-pan migration aligns the pan knob with the volume",
                all(p.encoders["knob_2"].range_index
                    == p.encoders["knob_1"].range_index == 1
                    for p in paired.pages if p.name in mixer_pages))
    ok &= check("master-pan migration spares other knob shapes",
                not next(p for p in paired.pages
                         if p.name == "Editing"
                         ).encoders["knob_1"].ranges   # sim knob: no ranges
                and [r.osc_address for r in next(p for p in paired.pages
                                                 if p.name == "Clips"
                                                 ).encoders["knob_4"].ranges]
                == ["/master/volume", "/track/selected/volume"])
    twice = AppConfig.from_dict(paired.to_dict())
    ok &= check("master-pan migration is idempotent",
                all([r.osc_address for r in p.encoders["knob_2"].ranges]
                    == ["/track/selected/pan", "/master/pan"]
                    for p in twice.pages if p.name in mixer_pages))

    # --- Strips page: eight track strips, pair knobs ---
    strips = next(p for p in config.pages if p.name == "Strips")
    ok &= check("Strips page zones all four pads",
                strips.track_strip_keys == [1, 2, 3, 4])
    ok &= check("Strips knobs own track pairs with press-toggle",
                all([r.osc_address
                     for r in strips.encoders[f"knob_{k}"].ranges]
                    == [f"/track/{2 * k - 1}/volume",
                        f"/track/{2 * k}/volume"]
                    and strips.encoders[f"knob_{k}"].press_cycles_ranges
                    for k in (1, 2, 3, 4)))
    ok &= check("Strips bank keys page by 8 with range labels",
                all(bm.role == role and bm.mode == "osc"
                    and bm.osc_address == addr and bm.label == label
                    for bm, role, addr, label in (
                        (strips.buttons["key_8"], "bank_prev",
                         "/track/bank/page/-", "1-8"),
                        (strips.buttons["key_9"], "bank_next",
                         "/track/bank/page/+", "9-16")))
                and all(bm.osc_followup == ("/refresh",)
                        for bm in (strips.buttons["key_8"],
                                   strips.buttons["key_9"]))
                and strips.swipes["swipe_left"].mode == "none"
                and strips.swipes["swipe_right"].mode == "none")
    ok &= check("Strips channel-strip keys target the master",
                all(bm.osc_address == f"/master/{attr}"
                    for bm, attr in (
                        (strips.buttons["key_5"], "recarm"),   # Arm
                        (strips.buttons["key_6"], "solo"),     # Solo
                        (strips.buttons["key_7"], "mute"),     # Mute
                        (strips.buttons["key_10"], "monitor")))  # Mon
                and all(bm.mode == "osc"
                        for bm in (strips.buttons["key_5"],
                                   strips.buttons["key_6"],
                                   strips.buttons["key_7"],
                                   strips.buttons["key_10"])))
    ok &= check("Strips page survives a round-trip",
                next(p for p in AppConfig.from_dict(
                    config.to_dict()).pages
                     if p.name == "Strips").encoders["knob_2"]
                .press_cycles_ranges)
    # A saved pre-bank Strips page (Track keys + range swipes) is
    # upgraded in place; the upgrade is idempotent.
    pre_bank = config.to_dict()
    ps = next(p for p in pre_bank["pages"] if p["name"] == "Strips")
    for key_id, label, addr in (("key_8", "Track ◀", "/track/-"),
                                ("key_9", "Track ▶", "/track/+")):
        ps["buttons"][key_id]["label"] = label
        ps["buttons"][key_id]["role"] = ""
        ps["buttons"][key_id]["osc_address"] = addr
    for key_id, addr in (("key_5", "/track/selected/recarm"),
                         ("key_6", "/track/selected/solo"),
                         ("key_7", "/track/selected/mute"),
                         ("key_10", "/track/selected/monitor")):
        ps["buttons"][key_id]["osc_address"] = addr
    ps["swipes"]["swipe_left"]["mode"] = "range_prev"
    ps["swipes"]["swipe_right"]["mode"] = "range_next"
    upgraded = AppConfig.from_dict(pre_bank)
    us = next(p for p in upgraded.pages if p.name == "Strips")
    ok &= check("migration upgrades a pre-bank Strips page",
                us.buttons["key_8"].role == "bank_prev"
                and us.buttons["key_8"].osc_address == "/track/bank/page/-"
                and us.buttons["key_8"].label == "1-8"
                and us.buttons["key_9"].role == "bank_next"
                and us.buttons["key_9"].osc_address == "/track/bank/page/+"
                and us.buttons["key_8"].osc_followup == ("/refresh",)
                and us.buttons["key_9"].osc_followup == ("/refresh",)
                and us.swipes["swipe_left"].mode == "none"
                and us.swipes["swipe_right"].mode == "none")
    ok &= check("migration retargets the Strips keys to the master",
                us.buttons["key_5"].osc_address == "/master/recarm"
                and us.buttons["key_6"].osc_address == "/master/solo"
                and us.buttons["key_7"].osc_address == "/master/mute"
                and us.buttons["key_10"].osc_address == "/master/monitor")
    twice_s = AppConfig.from_dict(upgraded.to_dict())
    ok &= check("the Strips upgrade is idempotent",
                next(p for p in twice_s.pages
                     if p.name == "Strips").buttons["key_8"].role
                == "bank_prev")
    # A config saved between the bank-key build and the /refresh change
    # carries bank keys without the follow-up; loading fills it in.
    bank_shape = upgraded.to_dict()
    bs = next(p for p in bank_shape["pages"] if p["name"] == "Strips")
    for key_id in ("key_8", "key_9"):
        bs["buttons"][key_id]["osc_followup"] = []
    refilled = AppConfig.from_dict(bank_shape)
    rs = next(p for p in refilled.pages if p.name == "Strips")
    ok &= check("saved bank keys gain the /refresh follow-up on load",
                rs.buttons["key_8"].osc_followup == ("/refresh",)
                and rs.buttons["key_9"].osc_followup == ("/refresh",))

    # --- pages are independent ---
    config.buttons["key_5"].label = "ChangedOnPage1"
    config.set_active_page(1)
    ok &= check("editing one page leaves others untouched",
                config.buttons["key_5"].label == "Arm")  # Track page key_5
    config.pages[0].buttons["key_5"].label = "Play"  # restore

    # --- navigation wraps around ---
    config.set_active_page(len(config.pages) - 1)
    config.next_page()
    ok &= check("next_page wraps to first", config.active_page == 0)
    config.prev_page()
    ok &= check("prev_page wraps to last",
                config.active_page == len(config.pages) - 1)
    config.set_active_page(0)

    # --- serialisation round-trip keeps pages + active page ---
    config.set_active_page(1)
    config.spectrum_device = "Mix 3/4"
    restored = AppConfig.from_dict(config.to_dict())
    ok &= check("round-trip keeps page count",
                len(restored.pages) == len(config.pages))
    ok &= check("round-trip keeps osc settings",
                restored.osc_port == config.osc_port
                and restored.osc_listen_port == config.osc_listen_port
                and restored.osc_max_value == config.osc_max_value)
    ok &= check("round-trip keeps spectrum_device",
                restored.spectrum_device == "Mix 3/4")
    ok &= check("round-trip keeps active page", restored.active_page == 1)
    ok &= check("round-trip keeps mappings",
                restored.pages[1].buttons["key_5"].label == "Arm")

    # --- legacy (pre-pages) config migrates to a single page ---
    legacy = {
        "midi_out_port": "OLD OUT",
        "midi_in_port": "OLD IN",
        "buttons": {"key_5": {"note": 99, "label": "Legacy"}},
        "encoders": {"knob_1": {"control": 7}},
        "swipes": {"swipe_left": {"note": 1}},
    }
    migrated = AppConfig.from_dict(legacy)
    ok &= check("legacy config -> single page", len(migrated.pages) == 1)
    ok &= check("legacy mappings preserved",
                migrated.buttons["key_5"].note == 99
                and migrated.buttons["key_5"].label == "Legacy")
    ok &= check("legacy ports preserved",
                migrated.midi_out_port == "OLD OUT"
                and migrated.midi_in_port == "OLD IN")

    # --- a page-mode key switches pages through the bridge ---
    config.set_active_page(0)
    midi = CapturingMidi()
    device = MockDevice()
    bridge = Bridge(config, midi, device)
    bridge.attach()
    config.buttons["key_1"].mode = "page_next"
    midi.sent.clear()
    device.simulate_button(1, True)
    ok &= check("page-mode key switches page", config.active_page == 1)
    ok &= check("page-mode key sends no MIDI", len(midi.sent) == 0)

    # --- Moss-only: default config ships translated ---
    config = default_config()
    ok &= check("moss_only defaults on", config.moss_only)
    ok &= check("default pages ship translated",
                config.buttons["key_5"].mode == "osc"
                and config.buttons["key_5"].osc_address == "/play"
                and config.buttons["key_6"].osc_address == "/stop"
                and config.buttons["key_7"].osc_address == "/record")
    ok &= check("labels/roles/icons survive translation",
                config.buttons["key_5"].label == "Play"
                and config.buttons["key_5"].icon == "play"
                and config.buttons["key_5"].role == "play")
    ok &= check("moss feedback roles (loop / metronome)",
                config.pages[0].buttons["key_8"].role == "loop"
                and config.pages[0].buttons["key_9"].role == "click")
    ok &= check("track page keys translate",
                config.pages[1].buttons["key_7"].osc_address
                == "/track/selected/mute"
                and config.pages[1].buttons["key_11"].osc_address
                == "/track/add/instrument"
                and config.pages[1].buttons["key_8"].label == "Track ◀"
                and config.pages[1].buttons["key_9"].label == "Track ▶")
    ok &= check("mixer page keeps track keys in the same spot",
                config.pages[6].buttons["key_8"].label == "Track ◀"
                and config.pages[6].buttons["key_9"].label == "Track ▶")
    custom = next(p for p in config.pages if p.name == "Custom")
    ok &= check("custom page: actions top/bottom + bank + deck keys",
                custom.buttons["key_10"].label == "Action 1"
                and custom.buttons["key_12"].label == "Action 3"
                and custom.buttons["key_5"].label == "Action 4"
                and custom.buttons["key_7"].label == "Action 6"
                and custom.buttons["key_8"].mode == "bank_up"
                and custom.buttons["key_8"].label == "Bank ▲"
                and custom.buttons["key_9"].mode == "bank_down"
                and custom.buttons["key_13"].mode == "page_prev")
    ok &= check("action address /action/{n}; bank keys never become osc",
                custom.buttons["key_10"].osc_address == "/action/1"
                and custom.buttons["key_5"].osc_address == "/action/4"
                and custom.buttons["key_8"].osc_address == "")
    ok &= check("encoders translate",
                config.encoders["knob_1"].mode == "osc"
                and config.encoders["knob_1"].osc_address
                == "/track/selected/volume"
                and config.pages[1].encoders["knob_1"].osc_address
                == "/track/selected/volume")
    ok &= check("encoder ranges survive translation",
                config.encoders["knob_1"].ranges[0].label == "Track Volume"
                and config.encoders["knob_1"].ranges[0].osc_address
                == "/track/selected/volume")
    ok &= check("blank keys stay unassigned",
                config.pages[4].buttons["key_12"].mode == "none")
    device = config.pages[2]
    ok &= check("device page layout: nav row + indicator",
                device.buttons["key_5"].label == "Device ◀"
                and device.buttons["key_6"].label == "Device ▶"
                and device.buttons["key_7"].role == "deviceinfo"
                and device.buttons["key_7"].label == "Indicator"
                and device.buttons["key_8"].label == "Page ◀"
                and device.buttons["key_9"].label == "Page ▶"
                and device.buttons["key_12"].label == "Device On/Off"
                and device.buttons["key_12"].osc_address == "/device/bypass")
    ok &= check("Deck keys navigate pages on every page",
                all(pg.buttons["key_13"].mode == "page_prev"
                    and pg.buttons["key_14"].mode == "page_next"
                    for pg in config.pages))
    ok &= check("layout keys map to /layout/mix",
                config.pages[5].buttons["key_5"].label == "Layout Mix"
                and config.pages[5].buttons["key_5"].osc_address
                == "/layout/mix")
    ok &= check("Auto Write maps to /autowrite",
                config.pages[4].buttons["key_5"].osc_address == "/autowrite")
    # Editing "Auto Editor" is a keyboard-shortcut key (types "a"), NOT an
    # OSC toggle: Bitwig 6 folded the automation editor into the Detail
    # Editor Panel, so the Moss toggle duplicated Note Editor. keys mode must
    # survive the OSC translation untouched (no address, combo preserved).
    ae = config.pages[4].buttons["key_6"]
    ok &= check("Editing Auto Editor types keyboard 'a' (keys mode, tile 36)",
                 ae.label == "Auto Editor" and ae.mode == "keys"
                 and ae.keys == "a" and ae.tile == 36 and not ae.osc_address)
    ok &= check("Auto Editor stays keys mode in the MIDI snapshot too",
                 config._midi_pages[4].buttons["key_6"].mode == "keys"
                 and config._midi_pages[4].buttons["key_6"].keys == "a")
    ok &= check("icon tiles attach to matching labels",
                config.pages[0].buttons["key_13"].tile == 23
                and config.pages[0].buttons["key_14"].tile == 24
                and config.pages[0].buttons["key_5"].tile == 0)
    clips = next(p for p in config.pages if p.name == "Clips")
    ok &= check("launch carries its explicit 1 arg (Moss wants {0,1})",
                clips.buttons["key_5"].osc_arg == 1)
    # Sweep: every labelled command key must carry an OSC address. A label
    # missing from _OSC_ADDRESSES silently dies (this caught "Auto Editor",
    # which was spelled "automation editor" in the dict).
    missing = [(p.name, bm.label) for p in config.pages
               for bm in p.buttons.values()
               if bm.label.strip() and bm.mode == "osc" and not bm.osc_address]
    ok &= check(f"no labelled key is left without an OSC address {missing}",
                not missing)
    custom = next(p for p in config.pages if p.name == "Custom")
    ok &= check("custom actions address /action/{n} (number in the path)",
                custom.buttons["key_10"].osc_address == "/action/1"
                and custom.buttons["key_10"].osc_arg is None
                and custom.buttons["key_5"].osc_address == "/action/4")
    ok &= check("swipes stay knob-range cycling",
                config.swipes["swipe_left"].mode == "range_prev"
                and config.swipes["swipe_right"].mode == "range_next")

    # --- Navigation knob banks: Layout Mix/Mixer -> mixer, Arrange -> arranger ---
    from app.config import ButtonMap, Page, _PAGE_KNOB_BANKS
    nav = config.pages[5]
    ok &= check("Navigation defines two knob banks",
                len(_PAGE_KNOB_BANKS.get("Navigation", [])) == 2)
    ok &= check("Layout Mix / Mixer pick the mixer bank, Arrange the arranger",
                nav.buttons["key_5"].knob_bank == 1
                and nav.buttons["key_8"].knob_bank == 1
                and nav.buttons["key_6"].knob_bank == 0)
    ok &= check("keys on other pages carry no knob_bank",
                all(bm.knob_bank == -1
                    for pg in config.pages for bm in pg.buttons.values()
                    if pg.name != "Navigation"))
    ok &= check("knob_bank survives a ButtonMap round-trip",
                Page.from_dict(Page(name="T", buttons={"key_1": ButtonMap(
                    mode="osc", knob_bank=1)}).to_dict()
                ).buttons["key_1"].knob_bank == 1)

    # --- toggle round-trip is lossless ---
    ok &= check("toggle is a no-op when unchanged",
                apply_moss_only(config, True) is False)
    ok &= check("osc -> midi restores the snapshot",
                apply_moss_only(config, False) is True
                and not config.moss_only
                and config.buttons["key_5"].mode == "note"
                and config.buttons["key_5"].note == 36
                and config.pages[1].encoders["knob_1"].control == 20)
    ok &= check("midi -> osc translates back",
                apply_moss_only(config, True) is True
                and config.buttons["key_5"].mode == "osc"
                and config.buttons["key_5"].osc_address == "/play")
    ok &= check("midi snapshot survives a save/load round-trip",
                "midi_pages" in config.to_dict()
                and "midi_pages" in AppConfig.from_dict(
                    config.to_dict()).to_dict())

    print("ALL PASS" if ok else "SOME FAILURES")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
