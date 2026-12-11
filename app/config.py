"""Application configuration: pages, mappings, MIDI ports, display settings.

Everything is stored as JSON so profiles can be edited by hand or kept under
version control. The live config lives at ``config/config.json`` and is seeded
from :func:`default_config` on first run.

The deck layout is organised in **pages**: each page holds its own set of key,
encoder and swipe mappings (labels, colours and MIDI messages included).
Switching pages re-labels the LCD keys and changes what they send. The
``buttons`` / ``encoders`` / ``swipes`` properties always proxy the *active*
page, so the rest of the app does not need to know about pages.

Older configs without pages are migrated transparently: the flat mapping set
becomes a single page.
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

# Encoder refinement levels.
LEVEL_COARSE = 1
LEVEL_MEDIUM = 2
LEVEL_FINE = 3
LEVEL_NAMES = {LEVEL_COARSE: "Coarse", LEVEL_MEDIUM: "Medium", LEVEL_FINE: "Fine"}
LEVEL_COUNT = 3

# Control identifiers used as keys in the config dicts.
BUTTON_IDS = [f"key_{i}" for i in range(1, 15)]          # key_1..key_14
ENCODER_IDS = [f"knob_{i}" for i in range(1, 5)]         # knob_1..knob_4
SWIPE_IDS = ["swipe_left", "swipe_right"]

# Which logical keys are the physical LCD grid (2 rows x 5 cols) vs the
# touch-strip soft keys. The SDK numbers the LCD keys 5..14 and the four
# touch-strip soft keys 1..4.
LCD_KEY_IDS = [f"key_{i}" for i in range(5, 15)]         # 10 LCD keys
TOUCH_KEY_IDS = [f"key_{i}" for i in range(1, 5)]        # 4 touch soft keys

# Button / swipe modes that switch pages instead of sending MIDI.
PAGE_MODES = ("page_prev", "page_next")
# Deck-side modes: cycle the Custom page's action subpage (no OSC/MIDI sent).
BANK_MODES = ("bank_up", "bank_down")

# Swipe modes that move every encoder to the previous / next control range
# instead of sending anything. The pad above each knob shows the new range.
RANGE_MODES = ("range_prev", "range_next")

# Default key background: Bitwig Blaze Orange (labels render in black,
# see app/icons.py).
KEY_BG = "#000000"

# DAW transport glyphs available for a key (see app/icons.py ICON_COLORS).
ICON_CHOICES = ("", "play", "stop", "record")


@dataclass
class ButtonMap:
    """What a physical button (LCD key, touch soft key, or swipe) sends."""

    mode: str = "note"          # "note" | "cc" | "none" | "keys" | "osc"
                                # | "page_prev" | "page_next" | ...
    channel: int = 0            # MIDI channel 0-15
    note: int = 60              # MIDI note number (mode == "note")
    velocity: int = 127
    control: int = 20           # MIDI CC number (mode == "cc")
    press_value: int = 127      # CC value sent on press
    release_value: int = 0      # CC value sent on release
    label: str = ""             # text drawn on the key
    color: str = KEY_BG         # key background colour (black theme)
    role: str = ""              # semantic role for feedback highlighting:
                                # "" | "play" | "stop" | "rec" | "loop" | ...
    icon: str = ""              # DAW glyph above the label:
                                # "" | "play" | "stop" | "record"
    tile: int = 0               # neon icon-set tile (1-36, assets/iconset.jpg);
                                # 0 = plain orange face with text label
    osc_address: str = ""       # OSC address sent in mode "osc"
                                # (e.g. "/play", "/track/selected/volume")
    osc_arg: Optional[int] = None  # optional integer argument (None = none),
                                # e.g. /action 1..20
    osc_followup: tuple = ()      # extra addresses sent right after the
                                # button's own command (e.g. Stop All chains
                                # /stop so the transport halts too)
    keys: str = ""               # keyboard combo typed in mode "keys"
                                # (e.g. "a", "ctrl+shift+a"); Bitwig is
                                # auto-focused first — see app/keystrokes.py
    knob_bank: int = -1          # >= 0: pressing this key ALSO selects that
                                # knob bank for the active page (see
                                # _PAGE_KNOB_BANKS + Bridge._select_knob_bank);
                                # -1 = no bank switch. The key's own command
                                # (OSC / note / …) still fires.


@dataclass
class EncoderRange:
    """One assignable control range of an encoder.

    Swiping the deck strip moves every encoder to the previous / next range;
    the pad above the knob shows the active range's ``label`` plus the live
    value / VU. An empty ``ranges`` list on the encoder means a single
    implicit range described by the encoder's own ``label`` / addresses.
    """

    label: str = ""
    osc_address: str = ""
    cc: Optional[int] = None    # MIDI CC override (None = encoder default)


@dataclass
class EncoderMap:
    """A rotary encoder -> MIDI CC with coarse / medium / fine refinement.

    Each detent of rotation moves ``value`` by ``step`` (chosen from the active
    refinement ``level``). Pressing the encoder cycles the level. The strip
    swipe cycles ``ranges`` (the control the knob drives); press never does.
    """

    channel: int = 0
    control: int = 20
    coarse: int = 16            # CC delta per detent at coarse
    medium: int = 4             # ... at medium
    fine: int = 1               # ... at fine
    level: int = LEVEL_MEDIUM   # current refinement level (1..3)
    value: int = 64             # current absolute CC value (0-127)
    invert: bool = False        # reverse rotation direction
    label: str = ""
    mode: str = "cc"            # "cc" | "osc" | "sim" | "none"
    osc_address: str = ""       # OSC address sent in mode "osc"
    sim: str = ""               # mode "sim": function spec "<mod>_<wheel|arrows>"
                                # (e.g. "ctrl_wheel"); the knob simulates that
                                # Bitwig shortcut instead of sending OSC/MIDI
    ranges: List[EncoderRange] = field(default_factory=list)
    range_index: int = 0        # active entry of ``ranges``
    press_cycles_ranges: bool = False  # True: pressing the knob moves to
                                       # the next range instead of cycling
                                       # the refinement level (the Strips
                                       # page's track-pair toggle)

    @property
    def step(self) -> int:
        return {LEVEL_COARSE: self.coarse,
                LEVEL_MEDIUM: self.medium,
                LEVEL_FINE: self.fine}.get(self.level, self.medium)

    def cycle_level(self) -> int:
        """Advance coarse -> medium -> fine -> coarse. Returns the new level."""
        self.level = (self.level % LEVEL_COUNT) + 1
        return self.level

    def current_range(self) -> Optional[EncoderRange]:
        """The active :class:`EncoderRange`, or None when ``ranges`` is empty."""
        if not self.ranges:
            return None
        if not 0 <= self.range_index < len(self.ranges):
            self.range_index = 0
        return self.ranges[self.range_index]

    def cycle_range(self, forward: bool = True) -> None:
        """Move to the next (or previous) range, wrapping. No-op if single."""
        if len(self.ranges) < 2:
            return
        self.range_index = (self.range_index + (1 if forward else -1)) % len(self.ranges)


@dataclass
class Page:
    """One page of the deck: its own buttons, encoders and swipes."""

    name: str = "Page"
    buttons: Dict[str, ButtonMap] = field(default_factory=dict)
    encoders: Dict[str, EncoderMap] = field(default_factory=dict)
    swipes: Dict[str, ButtonMap] = field(default_factory=dict)
    # Strip pad numbers (1-4) whose face draws the 16-band LED spectrum
    # meter instead of the knob read-out (the old send zone). The knobs
    # there are inert (mode "none", no ranges).
    spectrum_keys: List[int] = field(default_factory=list)
    # Strip pad numbers (1-4) whose face draws two track strips each (the
    # Strips page: name + VU bar + dB per track). Pad k shows tracks
    # 2k-1 / 2k; knob k drives the active member of that pair.
    track_strip_keys: List[int] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "buttons": {k: asdict(v) for k, v in self.buttons.items()},
            "encoders": {k: asdict(v) for k, v in self.encoders.items()},
            "swipes": {k: asdict(v) for k, v in self.swipes.items()},
            "spectrum_keys": list(self.spectrum_keys),
            "track_strip_keys": list(self.track_strip_keys),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Page":
        page = cls(name=data.get("name", "Page"))
        page.buttons = {k: _build(ButtonMap, v)
                        for k, v in data.get("buttons", {}).items()}
        page.encoders = {k: _build_encoder(v)
                         for k, v in data.get("encoders", {}).items()}
        page.swipes = {k: _build(ButtonMap, v)
                       for k, v in data.get("swipes", {}).items()}
        page.spectrum_keys = [int(k) for k in data.get("spectrum_keys", [])]
        page.track_strip_keys = [int(k)
                                 for k in data.get("track_strip_keys", [])]
        return page


def _build(cls, data: dict):
    """Instantiate ``cls`` from ``data``, ignoring unknown keys."""
    names = {f.name for f in dataclasses.fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in names})


def _build_encoder(data: dict) -> EncoderMap:
    """Build an :class:`EncoderMap`, turning nested range dicts into
    :class:`EncoderRange` objects (``_build`` cannot nest dataclasses)."""
    data = dict(data)
    ranges = data.pop("ranges", None) or []
    em = _build(EncoderMap, data)
    em.ranges = [_build(EncoderRange, r) for r in ranges if isinstance(r, dict)]
    return em


@dataclass
class AppConfig:
    """Top-level application configuration."""

    midi_out_port: str = ""     # loopMIDI port: app -> Bitwig (control)
    midi_in_port: str = ""      # loopMIDI port: Bitwig -> app (feedback)
    pages: List[Page] = field(default_factory=list)
    active_page: int = 0        # index into ``pages``

    # OSC (e.g. DrivenByMoss): where "osc"-mode controls are sent, and the
    # port we listen on for the client's state feedback. Defaults match a
    # stock DrivenByMoss OSC controller (receive 8000, send 9000, 128).
    osc_host: str = "127.0.0.1"
    osc_port: int = 8000        # == Moss "Port to receive on"
    osc_listen_port: int = 9000  # == Moss "Port to send to"
    osc_max_value: int = 128    # == Moss "Value resolution" (Low = 128)

    # Moss-only mode: the deck speaks OSC exclusively; the MIDI path
    # (loopMIDI ports / Generic MIDI) is bypassed. Toggled from the top bar.
    moss_only: bool = True

    # Display names for Moss's 20 assignable actions (Custom page keys).
    # Moss keeps the assignments in its own settings and never publishes
    # the names over OSC, so name them here (list index = action number -
    # 1); empty / missing entries fall back to "Action N".
    custom_action_names: List[str] = field(default_factory=list)

    # Spectrum source: substring of a capture device's name (matched
    # case-insensitively among input-capable devices, e.g. "Mix 3/4").
    # Empty = auto: follow the WASAPI loopback of the system default
    # output device. Point this at the input that carries Bitwig's audio
    # when Bitwig renders outside the Windows audio engine (ASIO), where
    # the loopback sees nothing.
    spectrum_device: str = ""

    # Page mappings as they existed before moss-only translation. Populated
    # when translating MIDI -> OSC and saved under "midi_pages" so the
    # toggle is lossless across restarts.
    _midi_pages: Optional[List[Page]] = field(default=None, repr=False)

    # ---- active page proxies ---------------------------------------------
    # The rest of the app talks to config.buttons / encoders / swipes and
    # always gets the *active* page's mappings.

    @property
    def page(self) -> Page:
        if not self.pages:
            self.pages = default_pages()
        if not 0 <= self.active_page < len(self.pages):
            self.active_page = 0
        return self.pages[self.active_page]

    @property
    def buttons(self) -> Dict[str, ButtonMap]:
        return self.page.buttons

    @property
    def encoders(self) -> Dict[str, EncoderMap]:
        return self.page.encoders

    @property
    def swipes(self) -> Dict[str, ButtonMap]:
        return self.page.swipes

    # ---- page navigation ---------------------------------------------------
    def set_active_page(self, index: int) -> None:
        """Activate a page by index (wraps around)."""
        if self.pages:
            self.active_page = index % len(self.pages)

    def next_page(self) -> None:
        self.set_active_page(self.active_page + 1)

    def prev_page(self) -> None:
        self.set_active_page(self.active_page - 1)

    # ---- serialisation -----------------------------------------------------
    def to_dict(self) -> dict:
        data = {
            "midi_out_port": self.midi_out_port,
            "midi_in_port": self.midi_in_port,
            "active_page": self.active_page,
            "osc_host": self.osc_host,
            "osc_port": self.osc_port,
            "osc_listen_port": self.osc_listen_port,
            "osc_max_value": self.osc_max_value,
            "moss_only": self.moss_only,
            "custom_action_names": self.custom_action_names,
            "spectrum_device": self.spectrum_device,
            "pages": [p.to_dict() for p in self.pages],
        }
        if self._midi_pages is not None:
            # MIDI mappings kept for a lossless moss-only round-trip.
            data["midi_pages"] = [p.to_dict() for p in self._midi_pages]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "AppConfig":
        cfg = cls()
        cfg.midi_out_port = data.get("midi_out_port", "")
        cfg.midi_in_port = data.get("midi_in_port", "")
        cfg.osc_host = data.get("osc_host", "127.0.0.1")
        cfg.osc_port = int(data.get("osc_port", 8000))
        cfg.osc_listen_port = int(data.get("osc_listen_port", 9000))
        cfg.osc_max_value = int(data.get("osc_max_value", 128))
        cfg.moss_only = bool(data.get("moss_only", True))
        cfg.custom_action_names = [
            str(s) for s in data.get("custom_action_names", [])]
        cfg.spectrum_device = str(data.get("spectrum_device", ""))
        if "pages" in data:
            cfg.pages = [Page.from_dict(p) for p in data.get("pages", [])]
            cfg.active_page = int(data.get("active_page", 0))
        else:
            # Legacy pre-pages config: wrap the flat mappings as one page.
            cfg.pages = [Page.from_dict(data)]
        if "midi_pages" in data:
            cfg._midi_pages = [Page.from_dict(p) for p in data["midi_pages"]]
        # A Moss-only deck never sends MIDI: translate stale MIDI mappings
        # once, keeping them for a lossless toggle back.
        ensure_moss_translation(cfg)
        # The sends-era restructure (Sends page + spectrum zone) applies to
        # configs saved before it, once and idempotently; the Master Pan
        # pairing follows (it may need the send ranges already stripped).
        _migrate_send_zone(cfg)
        _migrate_master_pan(cfg)
        _migrate_strips_page(cfg)
        return cfg

    def save(self, path: Path | str) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path | str) -> "AppConfig":
        path = Path(path)
        if not path.exists():
            return default_config()
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


# --- starter pages -----------------------------------------------------------
# The four touch pads are pure knob read-outs now (value + VU); their old
# channel-strip commands live on the Track page's LCD row. Entries below are
# the LCD row only: bottom row first (key_5..key_9), then top row
# (key_10..key_14) — the physical N4 order. Deck ◀/▶ always sit on key_13/14.
# Entries are (label, note, role, icon); a ``None`` note leaves the key blank.
_TRANSPORT_LCD = [
    ("Play", 36, "play", "play"), ("Stop", 37, "stop", "stop"),
    ("Record", 38, "rec", "record"), ("Loop", 39, "loop", ""),
    ("Metronome", 44, "click", ""),
    ("Undo", 40, "", ""), ("Redo", 41, "", ""), ("Tap Tempo", 45, "", ""),
    ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]
# Track ◀/▶ always sit on key_8/9 (bottom row, right) so their position
# never moves between pages.
_TRACK_LCD = [
    # Channel strip follows Bitwig's own order: Arm, Solo, Mute.
    ("Arm", 54, "arm", ""), ("Solo", 52, "solo", ""),
    ("Mute", 53, "mute", ""), ("Track ◀", 55, "", ""), ("Track ▶", 56, "", ""),
    ("Mon", 51, "mon", ""), ("Add Instr", 57, "", ""), ("Add Effect", 58, "", ""),
    ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]
# Device page layout: bottom row Device ◀/▶, Indicator, Page ◀/▶; top row
# Devices Panel, Device Window, Device On/Off, then the page chevrons.
_DEVICE_LCD = [
    ("Device ◀", 65, "", ""), ("Device ▶", 66, "", ""),
    ("Indicator", None, "deviceinfo", ""), ("Page ◀", 63, "", ""),
    ("Page ▶", 64, "", ""),
    ("Devices Panel", 67, "", ""), ("Device Window", 68, "", ""),
    ("Device On/Off", 62, "device", ""),
    ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]
_CLIPS_LCD = [
    ("Launch", 70, "", ""), ("Stop Clip", 71, "", ""),
    ("Stop All", 72, "", ""), ("Slot ◀", 73, "", ""),
    ("Slot ▶", 74, "", ""),
    ("Quantize", 75, "", ""), ("Rec Clip", 76, "", ""), ("Overdub Clip", 77, "", ""),
    ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]
# "Auto Editor" is back, but as a keyboard-shortcut key (mode "keys", combo
# "a" — wired via keys_overrides in default_pages): on Bitwig 6 the automation
# editor lives inside the Detail Editor Panel, and a key combo reaches it
# without consuming a Moss action slot.
_EDITING_LCD = [
    ("Auto Write", 59, "", ""), ("Auto Editor", 80, "", ""),
    ("Note Editor", 81, "", ""), ("Undo", 40, "", ""),
    ("Redo", 41, "", ""), ("Quantize", 75, "", ""),
    ("", None, "", ""), ("", None, "", ""),
    ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]
_NAVIGATION_LCD = [
    ("Layout Mix", 43, "", ""), ("Layout Arrange", 46, "", ""),
    ("Layout Edit", 47, "", ""), ("Mixer", 78, "", ""),
    ("Note Editor", 81, "", ""), ("Auto Editor", 80, "", ""),
    ("Devices Panel", 67, "", ""), ("Browser Tab", 57, "", ""),
    ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]
_MIXER_LCD = [
    # Channel strip follows Bitwig's own order: Arm, Solo, Mute.
    ("Arm", 54, "arm", ""), ("Solo", 52, "solo", ""),
    ("Mute", 53, "mute", ""), ("Track ◀", 55, "", ""), ("Track ▶", 56, "", ""),
    ("Mon", 51, "mon", ""), ("", None, "", ""), ("", None, "", ""),
    ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]
# Strips page: same channel-strip row, but the Track keys become BANK
# keys — blocks of 8 (/track/bank/page): the left one carries the current
# bank's range ("1-8"), the right one the next ("9-16"); the bridge keeps
# the numbers live from Moss's /track/{i}/position pushes. The labels in
# the spec are just the pre-feedback defaults.
# Strips page: channel-strip roles -> master OSC attributes. The page's
# knobs own the bank's tracks; these four keys are the output section.
# Moss: /master/{attribute} covers every track attribute except sends
# and track parameters (probe-verified: mute/solo/recarm/monitor push).
_STRIP_MASTER_ATTRS = {"arm": "recarm", "solo": "solo",
                       "mute": "mute", "mon": "monitor"}

_STRIPS_LCD = [
    ("Arm", 54, "arm", ""), ("Solo", 52, "solo", ""),
    ("Mute", 53, "mute", ""),
    ("1-8", None, "bank_prev", ""), ("9-16", None, "bank_next", ""),
    ("Mon", 51, "mon", ""), ("", None, "", ""), ("", None, "", ""),
    ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]
_PROJECT_LCD = [
    ("Save", 82, "", ""), ("Project ◀", 83, "", ""),
    ("Project ▶", 84, "", ""), ("Engine", 85, "", ""),
    ("", None, "", ""), ("", None, "", ""),
    ("", None, "", ""), ("", None, "", ""),
    ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]
# Custom page: six Moss actions per subpage (Moss Settings -> Actions 1-20);
# Bank ▲/▼ swaps which six the keys drive. Top row (key_10..14): Action 1-3
# + the page keys (they display "Custom"); bottom row (key_5..9): Action 4-6
# + the subpage bank keys.
_CUSTOM_LCD = [
    ("Action 4", 93, "", ""), ("Action 5", 94, "", ""),
    ("Action 6", 95, "", ""), ("Bank ▲", None, "", ""), ("Bank ▼", None, "", ""),
    ("Action 1", 90, "", ""), ("Action 2", 91, "", ""),
    ("Action 3", 92, "", ""), ("Deck ◀", None, "", ""), ("Deck ▶", None, "", ""),
]

# Encoder labels + CC numbers per page (MIDI path; unused while Moss-only).
_PAGE_ENCODERS = {
    name: [("Knob 1", 20), ("Knob 2", 21), ("Knob 3", 22), ("Knob 4", 23)]
    for name in ("Transport", "Track", "Device", "Clips", "Editing",
                 "Navigation", "Mixer", "Sends", "Strips", "Project",
                 "Custom")
}

# Moss OSC button addresses for the starter pages (used when moss_only is on).
# The label (lower-cased) is looked up when a MIDI mapping is translated, so
# labels without an entry here stay unassigned (empty address = bridge skips
# them) until you type an address in — see the manual's "Received messages"
# chapter for everything the extension accepts.
_OSC_ADDRESSES = {
    # core transport
    "play": "/play", "stop": "/stop", "record": "/record",
    "overdub": "/overdub", "loop": "/repeat", "metronome": "/click",
    "tap tempo": "/tempo/tap", "undo": "/undo", "redo": "/redo",
    "auto write": "/autowrite",
    # views / navigation
    "mix view": "/layout/mix", "arrange view": "/layout/arrange",
    "arranger": "/layout/arrange",
    "track ◀": "/track/-", "track ▶": "/track/+",
    "page ◀": "/device/param/-", "page ▶": "/device/param/+",
    # channel strip (selected track)
    "mute": "/track/selected/mute", "solo": "/track/selected/solo",
    "arm": "/track/selected/recarm", "mon": "/track/selected/monitor",
    # cursor device
    "device on/off": "/device/bypass",
    "device ◀": "/device/-", "device ▶": "/device/+",
    "devices panel": "/panel/devices", "device window": "/device/window",
    # track bank / channel strip extras
    "add instr": "/track/add/instrument", "add effect": "/track/add/effect",
    # clip launcher (cursor clip)
    "launch": ("/clip/launch", 1), "stop clip": "/clip/stop",
    "stop all": "/clip/stopall", "slot ◀": "/clip/-", "slot ▶": "/clip/+",
    "quantize": "/clip/quantize", "rec clip": "/clip/record",
    "overdub clip": "/overdub/launcher",
    # views / panels / browser
    "layout mix": "/layout/mix", "layout arrange": "/layout/arrange",
    "layout edit": "/layout/edit", "mixer": "/panel/mixer",
    "note editor": "/panel/noteEditor",
    "automation editor": "/panel/automationEditor",
    "auto editor": "/panel/automationEditor",  # page labels say "Auto Editor"
    "browser tab": "/browser/tab/+",
    # project
    "save": "/project/save", "project ◀": "/project/-",
    "project ▶": "/project/+", "engine": "/project/engine",
    # custom page: Moss Settings -> Actions (1-20). Moss's ActionModule
    # parses the number from the address path — an OSC argument would be
    # ignored — so the address is /action/{n}.
    **{f"action {n}": f"/action/{n}" for n in range(1, 21)},
}

# OSC side effects fired when the deck switches TO a page (page entry).
# "/layout/mix" is idempotent; the "/panel/mixer" toggle is not (it would
# close an already-open mixer on re-entry), so the layout command wins.
_PAGE_ENTER_OSC = {"mixer": "/layout/mix"}


def page_enter_osc(page_name: str) -> str:
    """The OSC address to send when ``page_name`` becomes active (""=none)."""
    return _PAGE_ENTER_OSC.get(page_name.strip().lower(), "")


# Follow-up commands sent immediately after a button's own command. The
# clip-stop commands are clip-scoped in Moss (/clip/stopall stops the clips
# but leaves the arranger transport running), so "Stop All" chains /stop to
# bring everything to rest in one press.
_OSC_FOLLOWUPS = {"/clip/stopall": ("/stop",),
                  # Bank keys: after paging, /refresh makes Moss
                  # re-flush the new bank's state (names, colours,
                  # volumes, positions) immediately, so the strips and
                  # needle parks land without waiting for a spontaneous
                  # push.
                  "/track/bank/page/-": ("/refresh",),
                  "/track/bank/page/+": ("/refresh",)}


# Neon icon-set tiles (assets/iconset.jpg, 6x6 grid, row-major 1-36) for the
# labels where the set's meaning matches; everything else keeps the plain
# orange text face. Play/Stop/Record keep their drawn DAW glyphs. The old
# 5x5 set is backed up as assets/iconset_5x5.jpg.
_KEY_TILES = {
    "deck ◀": 23, "deck ▶": 24,        # « » page chevrons
    "track ◀": 25, "track ▶": 26,      # slider arrows
    "loop": 6, "metronome": 5, "tap tempo": 9,
    "undo": 7, "redo": 8,
    "mute": 21, "solo": 22, "arm": 3,  # M / S / record ring
    "add instr": 4, "add effect": 13,
    "device on/off": 16, "engine": 16, "devices panel": 10,
    "launch": 1, "stop clip": 32, "stop all": 2,
    "rec clip": 3, "overdub clip": 34, "slot ◀": 14, "slot ▶": 15,
    "quantize": 35, "note editor": 33, "auto editor": 36,
    "mixer": 20, "browser tab": 11, "save": 19,
}

# Starter knob ranges per page: knob index -> list of (label, OSC address).
# Swiping the deck strip moves every knob to the previous / next entry; the
# pad above the knob shows the active label + value / VU. All addresses are
# from the DrivenByMoss manual's OSC chapters (values / master).
# Knobs 3-4 are the spectrum zone: the sends moved to the dedicated Sends
# page and freed these pads — they draw the 16-band LED meters
# (app/spectrum.py) and the knobs are inert. Track Pan stays on knob 2 and
# PAIRS with knob 1: both lists are Track-then-Master, so one swipe keeps
# the volume/pan pair on the same target (Master Volume + Master Pan —
# Moss exposes /master/{attribute} for every track attribute).
_MIX_KNOBS = [
    [("Track Volume", "/track/selected/volume"),
     ("Master Volume", "/master/volume")],
    [("Track Pan", "/track/selected/pan"),
     ("Master Pan", "/master/pan")],
    [],
    [],
]
# The dedicated Sends page: just the two send controls. Knobs 3-4 continue
# the spectrum zone so the page has no dead pads.
_SEND_KNOBS = [
    [("Send 1", "/track/selected/send/1/volume")],
    [("Send 2", "/track/selected/send/2/volume")],
    [],
    [],
]
# The Strips page: every pad draws two track strips (name + VU bar + dB),
# and each knob owns a PAIR of tracks - knob 1: tracks 1/2, knob 2: 3/4,
# knob 3: 5/6, knob 4: 7/8. Pressing a knob toggles which member of its
# pair it drives (press_cycles_ranges); rotation writes that track's
# volume. Moss's native /track/{1-8}/vu pushes (enabled with /track/vu 1)
# feed the bars - no plugin, no per-track setup.
_STRIPS_KNOBS = [
    [("Track 1", "/track/1/volume"), ("Track 2", "/track/2/volume")],
    [("Track 3", "/track/3/volume"), ("Track 4", "/track/4/volume")],
    [("Track 5", "/track/5/volume"), ("Track 6", "/track/6/volume")],
    [("Track 7", "/track/7/volume"), ("Track 8", "/track/8/volume")],
]
# Device pages expose up to 8 parameters (Moss /device/param/{1-8}). The
# knobs cover 1-4 and a strip swipe moves every knob to 5-8, so pages with
# more than four options reveal the rest on the same dials. Slots that do
# not exist on the current device page are skipped while cycling (the
# bridge knows via /device/param/{n}/exists feedback) and read "--" on
# the pad.
_DEV_KNOBS = [
    [("Device Param 1", "/device/param/1/value"),
     ("Device Param 5", "/device/param/5/value")],
    [("Device Param 2", "/device/param/2/value"),
     ("Device Param 6", "/device/param/6/value")],
    [("Device Param 3", "/device/param/3/value"),
     ("Device Param 7", "/device/param/7/value")],
    [("Device Param 4", "/device/param/4/value"),
     ("Device Param 8", "/device/param/8/value")],
]
# Arranger zoom / scroll knobs. On these pages each rotary knob simulates a
# Bitwig keyboard/mouse shortcut (via app/keystrokes.py) instead of sending
# OSC/MIDI, and its pad shows the function. Spec = modifier tokens joined by
# "_" with the action last ("wheel"/"arrows"); a clockwise turn is "up" /
# zoom-in (invert the knob to flip). Bitwig side: these are Bitwig's own
# arranger shortcuts, so no Moss action slot is used.
_ARRANGER_SIM = [
    ("ctrl_wheel", "Zoom"),               # Ctrl + wheel: zoom the timeline
    ("shift_wheel", "Vert Scroll"),       # Shift + wheel: scroll vertically
    ("ctrl_alt_wheel", "Resize Tracks"),  # Ctrl + Alt + wheel: track height
    ("alt_wheel", "Horiz Scroll"),        # Alt + wheel: scroll horizontally
]
_PAGE_SIM_KNOBS = {"Editing": _ARRANGER_SIM, "Navigation": _ARRANGER_SIM}

# Knob banks: a page whose knobs flip between two complete sets. The
# Navigation page's four knobs switch between an "arranger" bank (simulated
# Bitwig zoom/scroll shortcuts) and a "mixer" bank (OSC channel-strip
# controls). Layout Mix / Mixer select the mixer bank; Layout Arrange
# selects the arranger bank — via ButtonMap.knob_bank + Bridge._select_knob_bank.
# Each bank is a list of 4 knob specs: (label, mode, sim_or_osc_address).
_NAV_KNOB_BANKS = [
    # Bank 0 — Arranger: derived from _ARRANGER_SIM (spec, desc) so the two
    # never drift; stored as (label, mode, spec).
    [(desc, "sim", spec) for spec, desc in _ARRANGER_SIM],
    # Bank 1 — Mixer: OSC volume / pan / master / crossfade (the sends
    # moved to the dedicated Sends page).
    [("Track Volume", "osc", "/track/selected/volume"),
     ("Track Pan", "osc", "/track/selected/pan"),
     ("Master Volume", "osc", "/master/volume"),
     ("Crossfade", "osc", "/crossfade")],
]
_PAGE_KNOB_BANKS = {"Navigation": _NAV_KNOB_BANKS}

_PAGE_KNOB_RANGES = {
    "Transport": _MIX_KNOBS,
    "Track": _MIX_KNOBS,
    "Mixer": _MIX_KNOBS,
    "Navigation": _MIX_KNOBS,
    "Project": _MIX_KNOBS,
    "Device": _DEV_KNOBS,
    "Custom": _DEV_KNOBS,
    "Sends": _SEND_KNOBS,
    "Strips": _STRIPS_KNOBS,
    # Clips: the sends moved to the Sends page, freeing knobs 2-3 (the
    # spectrum zone). Crossfade stays on knob 1, Master/Track Volume on 4.
    "Clips": [
        [("Crossfade", "/crossfade")],
        [],
        [],
        [("Master Volume", "/master/volume"),
         ("Track Volume", "/track/selected/volume")],
    ],
    # Editing knobs are sim (arranger shortcuts); the range list is
    # vestigial - knob 2 kept its sends out for consistency.
    "Editing": [
        [("Track Volume", "/track/selected/volume"),
         ("Track Pan", "/track/selected/pan")],
        [],
        [("Master Volume", "/master/volume")],
        [("Device Param 1", "/device/param/1/value"),
         ("Device Param 2", "/device/param/2/value")],
    ],
}


def apply_moss_only(cfg: "AppConfig", enabled: bool) -> bool:
    """Switch the deck between MIDI mappings and Moss OSC translations.

    Returns True when the page mappings changed. The pre-translation MIDI
    mappings are kept in ``cfg._midi_pages`` (saved alongside the config) so
    toggling back and forth — even across restarts — never loses them.
    Controls without a known Moss address keep an empty ``osc_address`` (the
    bridge skips them until you fill one in).
    """
    if enabled == cfg.moss_only:
        return False
    if enabled:
        # MIDI -> OSC: snapshot the current mappings once, then translate.
        if cfg._midi_pages is None:
            cfg._midi_pages = [Page.from_dict(p.to_dict()) for p in cfg.pages]
        for page in cfg.pages:
            _translate_page_to_osc(page)
    else:
        # OSC -> MIDI: restore the snapshot, or fall back to the starter
        # pages when there is none (e.g. a fresh Moss-only install).
        if cfg._midi_pages is not None:
            cfg.pages = cfg._midi_pages
            cfg._midi_pages = None
        else:
            cfg.pages = default_pages()
    cfg.moss_only = enabled
    if enabled:
        # A restored MIDI snapshot predates the Sends page / spectrum
        # zone: re-apply the restructure so an OSC deck never grows send
        # knobs back on the mixer pages. The Master Pan pairing rides
        # along (it pairs with the post-restructure knob shape).
        _migrate_send_zone(cfg)
        _migrate_master_pan(cfg)
        _migrate_strips_page(cfg)
    if not 0 <= cfg.active_page < len(cfg.pages):
        cfg.active_page = 0
    return True


def _translate_page_to_osc(page: Page) -> None:
    """Rewrite one page's button / encoder mappings to Moss OSC mode."""
    for bm in page.buttons.values():
        # Deck navigation + bank keys keep their deck-side mode (they never
        # speak OSC).
        if (bm.mode == "none" or bm.mode == "keys" or bm.mode in PAGE_MODES
                or bm.mode in BANK_MODES or not bm.label):
            continue
        bm.mode = "osc"
        if not bm.osc_address:
            entry = _OSC_ADDRESSES.get(bm.label.strip().lower())
            if isinstance(entry, tuple):
                # e.g. ("/action", 3): address plus an integer argument.
                bm.osc_address, bm.osc_arg = entry
            elif entry:
                bm.osc_address = entry
        bm.osc_followup = _OSC_FOLLOWUPS.get(bm.osc_address, ())
    # Encoders speak OSC through their knob ranges (the strip swipe cycles
    # them); just make sure the mode is right. Sim-mode knobs simulate
    # keyboard/mouse input and are mode-agnostic, so they are left alone.
    for em in page.encoders.values():
        if em.mode in ("sim", "none"):
            continue
        em.mode = "osc"


def _pages_use_midi(pages: List[Page]) -> bool:
    """True when any button / encoder still uses a MIDI mode."""
    for page in pages:
        if any(bm.mode in ("note", "cc") for bm in page.buttons.values()):
            return True
        if any(em.mode == "cc" for em in page.encoders.values()):
            return True
    return False


def ensure_moss_translation(cfg: "AppConfig") -> None:
    """A Moss-only deck must not carry MIDI mappings (the bridge would
    bypass them): translate once, snapshotting the MIDI mappings first so
    they can be restored when moss-only is switched off. Idempotent."""
    if not cfg.moss_only or not _pages_use_midi(cfg.pages):
        return
    if cfg._midi_pages is None:
        cfg._midi_pages = [Page.from_dict(p.to_dict()) for p in cfg.pages]
    for page in cfg.pages:
        _translate_page_to_osc(page)


def _make_page(name: str, lcd: list, keys_overrides=None,
               spectrum_keys=None, track_strip_keys=None,
               press_cycles_ranges: bool = False) -> Page:
    """Build one starter page from an LCD spec list.

    The four touch pads carry no command: they are the knob read-outs
    (value + VU) drawn by the display layer — except the pads listed in
    ``spectrum_keys``, which draw the 16-band LED spectrum meter, or
    ``track_strip_keys``, which draw two track strips each. With
    ``press_cycles_ranges`` the knobs' press moves to the next range
    instead of cycling the refinement level (the Strips page's
    track-pair toggle).
    """
    page = Page(name=name)
    page.spectrum_keys = [int(k) for k in (spectrum_keys or [])]
    page.track_strip_keys = [int(k) for k in (track_strip_keys or [])]
    for key_id in TOUCH_KEY_IDS:
        page.buttons[key_id] = ButtonMap(mode="none", color=KEY_BG)
    for key_id, (label, note, role, icon) in zip(LCD_KEY_IDS, lcd):
        bm = ButtonMap(label=label, role=role, icon=icon, color=KEY_BG)
        bm.tile = _KEY_TILES.get(label.strip().lower(), 0)
        combo = (keys_overrides or {}).get(label.strip().lower())
        if combo:
            # Keyboard-shortcut key: types the combo into Bitwig instead of
            # sending MIDI / OSC (see app/keystrokes.py).
            bm.mode = "keys"
            bm.keys = combo
        elif label.strip() == "Deck ◀":
            # Deck navigation keys switch pages (the strip swipe moved to
            # knob-range cycling, so page navigation lives here now).
            bm.mode = "page_prev"
        elif label.strip() == "Deck ▶":
            bm.mode = "page_next"
        elif label.strip() == "Bank ▲":
            bm.mode = "bank_up"
        elif label.strip() == "Bank ▼":
            bm.mode = "bank_down"
        elif note is None:
            bm.mode = "none"
        else:
            bm.note = note
        page.buttons[key_id] = bm
    ranges = _PAGE_KNOB_RANGES.get(name, [])
    sim_knobs = _PAGE_SIM_KNOBS.get(name)
    for i, (key_id, (label, cc)) in enumerate(zip(ENCODER_IDS,
                                                  _PAGE_ENCODERS[name])):
        em = EncoderMap(control=cc, label=label)
        if sim_knobs and i < len(sim_knobs):
            # Simulated-input knob: no OSC/MIDI range, just the function it
            # types into Bitwig (shown as the pad description).
            spec, desc = sim_knobs[i]
            em.mode = "sim"
            em.sim = spec
            em.label = desc
        else:
            em.ranges = [EncoderRange(label=rl, osc_address=ra)
                         for rl, ra in ranges[i]] if i < len(ranges) else []
            if em.ranges:
                # Keep the legacy single-address field in sync (fallback +
                # MIDI translation use it).
                em.osc_address = em.ranges[0].osc_address
        if (i + 1) in page.spectrum_keys:
            # Spectrum-zone pad: the knob is inert (no OSC, no refinement
            # cycling) — the pad draws the LED meter instead.
            em.mode = "none"
        if press_cycles_ranges and em.ranges:
            em.press_cycles_ranges = True
        page.encoders[key_id] = em
    # Bank keys (Strips page): blocks of 8 tracks. The spec leaves them
    # mode "none" (no MIDI note); wire them to Moss's bank-page scroll so
    # translation keeps the pre-set address.
    for bm in page.buttons.values():
        if bm.role == "bank_prev":
            bm.mode = "osc"
            bm.osc_address = "/track/bank/page/-"
            bm.osc_followup = ("/refresh",)
        elif bm.role == "bank_next":
            bm.mode = "osc"
            bm.osc_address = "/track/bank/page/+"
            bm.osc_followup = ("/refresh",)
        elif track_strip_keys:
            # Strips page: the channel-strip keys target the MASTER (the
            # output section), not the cursor track — the page's knobs
            # own the bank's tracks. Translation keeps the pre-set
            # address (label lookup only fills empty ones).
            attr = _STRIP_MASTER_ATTRS.get(bm.role)
            if attr is not None:
                bm.osc_address = f"/master/{attr}"
    # Swipes cycle knob ranges; page navigation moved to the Deck keys.
    # The Strips page has no range-swiping (press toggles the knob's pair
    # member; the bank keys move the track window), so its swipes are off.
    page.swipes["swipe_left"] = ButtonMap(mode="range_prev", label="Range ◀")
    page.swipes["swipe_right"] = ButtonMap(mode="range_next", label="Range ▶")
    if track_strip_keys:
        page.swipes["swipe_left"] = ButtonMap(mode="none", label="")
        page.swipes["swipe_right"] = ButtonMap(mode="none", label="")
    return page


def default_pages() -> List[Page]:
    """Starter pages: the pro workflow set (Transport → Custom)."""
    pages = [
        _make_page("Transport", _TRANSPORT_LCD, spectrum_keys=[3, 4]),
        _make_page("Track", _TRACK_LCD, spectrum_keys=[3, 4]),
        _make_page("Device", _DEVICE_LCD),
        _make_page("Clips", _CLIPS_LCD, spectrum_keys=[2, 3]),
        # Editing: "Auto Editor" types keyboard "a" — on Bitwig 6 the
        # automation editor lives inside the Detail Editor Panel, and a key
        # combo reaches it without consuming a Moss action slot.
        _make_page("Editing", _EDITING_LCD,
                   keys_overrides={"auto editor": "a"}),
        _make_page("Navigation", _NAVIGATION_LCD),
        _make_page("Mixer", _MIXER_LCD, spectrum_keys=[3, 4]),
        # Sends: the dedicated home of Send 1 / Send 2 — the pads the sends
        # freed on the mixer pages became the spectrum zone; knobs 3-4 here
        # continue the meter so no pad is dead.
        _make_page("Sends", _MIXER_LCD, spectrum_keys=[3, 4]),
        # Strips: eight channel strips (two per pad) fed by Moss's native
        # /track/{1-8}/vu; each knob toggles between its pair's tracks.
        # The Track keys are bank keys (blocks of 8) with live range
        # numbers; swipes are off.
        _make_page("Strips", _STRIPS_LCD, track_strip_keys=[1, 2, 3, 4],
                   press_cycles_ranges=True),
        _make_page("Project", _PROJECT_LCD, spectrum_keys=[3, 4]),
        _make_page("Custom", _CUSTOM_LCD),
    ]
    # Navigation: wire the knob-bank selector keys. Layout Mix / Mixer flip
    # the four knobs to the mixer (OSC volume) bank; Layout Arrange flips
    # them back to the arranger (zoom/scroll) bank. Each key still fires its
    # own layout command — see _PAGE_KNOB_BANKS.
    nav = next(p for p in pages if p.name == "Navigation")
    for _label, _bank in (("Layout Mix", 1), ("Layout Arrange", 0),
                          ("Mixer", 1)):
        for bm in nav.buttons.values():
            if bm.label == _label:
                bm.knob_bank = _bank
    return pages


def default_config() -> AppConfig:
    """Build a fresh :class:`AppConfig` with the starter pages.

    Moss-only is the default, so the starter pages ship translated to Moss
    OSC addresses; the MIDI mappings stay available via the toggle.
    """
    cfg = AppConfig()
    cfg.pages = default_pages()
    ensure_moss_translation(cfg)
    return cfg


def _migrate_send_zone(cfg: "AppConfig") -> None:
    """One-time restructure: Send 1 / Send 2 move to a dedicated page, the
    fully-freed knob pads become the 16-band spectrum zone.

    Idempotent (keyed on the Sends page's presence) and gated on the
    config actually carrying send-volume knobs — the sends-era
    fingerprint. Pre-pages legacy configs (no send ranges anywhere) are
    left exactly as they are.

    Only the send ranges are stripped — a knob that shared its range list
    with a send (e.g. Track Pan + Send 1) keeps its other ranges and stays
    a live control. Only knobs left with NO ranges become zone pads.
    Navigation keeps its knob banks (the bank spec no longer carries
    sends); its pads never become a zone.
    """
    if any(p.name == "Sends" for p in cfg.pages):
        return

    def _is_send(r) -> bool:
        return ("/send/" in (r.osc_address or "")
                and (r.osc_address or "").endswith("/volume"))

    if not any(any(_is_send(r) for r in em.ranges)
               for p in cfg.pages for em in p.encoders.values()):
        return
    sends_page = _make_page("Sends", _MIXER_LCD, spectrum_keys=[3, 4])
    if cfg.moss_only:
        # The migration runs AFTER ensure_moss_translation, so the freshly
        # built page would otherwise carry MIDI modes the Moss-only bridge
        # bypasses (dead knobs + dead keys). Translate it here.
        _translate_page_to_osc(sends_page)
    idx = next((i for i, p in enumerate(cfg.pages) if p.name == "Mixer"),
               len(cfg.pages) - 1)
    cfg.pages.insert(idx + 1, sends_page)
    for page in cfg.pages:
        if page.name == "Sends":
            continue
        zone = []
        for key_id in ENCODER_IDS:
            em = page.encoders.get(key_id)
            if em is None:
                continue
            if not any(_is_send(r) for r in em.ranges):
                continue
            keep = [r for r in em.ranges if not _is_send(r)]
            em.ranges = keep
            em.range_index = 0
            if keep:
                # The knob survives with its non-send ranges: resync the
                # legacy single-address field, it stays a live control.
                em.osc_address = keep[0].osc_address
            else:
                em.osc_address = ""
                em.mode = "none"   # inert: the pad shows the spectrum
                zone.append(int(key_id.split("_")[1]))
        if zone and page.name != "Navigation":
            page.spectrum_keys = sorted(zone)
    if not 0 <= cfg.active_page < len(cfg.pages):
        cfg.active_page = 0


def _migrate_master_pan(cfg: "AppConfig") -> None:
    """Pair the pan knob with the volume knob's Master range.

    Knob 1 swipes Track Volume -> Master Volume, but knob 2 carried only
    Track Pan — so a deck left on Master Volume still had the pan knob
    driving the selected track. Saved configs with that shape gain the
    Master Pan range on knob 2, and its index aligns with knob 1's: a
    deck already sitting on Master Volume lands on Master Pan.

    Pattern-based and idempotent: it matches only the exact mixer-family
    shape (knob 1 = Track+Master volume, knob 2 = Track Pan alone), and
    once knob 2 carries two ranges the pattern never matches again.
    """
    for page in cfg.pages:
        vol = page.encoders.get("knob_1")
        pan = page.encoders.get("knob_2")
        if vol is None or pan is None:
            continue
        if [r.osc_address for r in vol.ranges] != [
                "/track/selected/volume", "/master/volume"]:
            continue
        if [r.osc_address for r in pan.ranges] != ["/track/selected/pan"]:
            continue
        pan.ranges.append(EncoderRange(label="Master Pan",
                                       osc_address="/master/pan"))
        # Align with the volume knob: the pair moves together.
        pan.range_index = max(0, min(vol.range_index, len(pan.ranges) - 1))


def _upgrade_strips_banks(page: Page) -> None:
    """Rewrite a pre-bank Strips page: Track keys -> bank keys, swipes off.

    Saved configs built before the bank-key change carry single-track
    stepping (/track/-, /track/+) on the Track keys and range-cycling
    swipes. Identify the keys by their old labels, falling back to the
    fixed LCD slots (key_8/key_9 on the mixer layout) when a label was
    customised. Idempotent: the caller gates on the bank roles.
    """
    targets = {}
    for key_id, bm in page.buttons.items():
        lab = bm.label.strip().lower()
        if lab == "track ◀":
            targets[key_id] = ("bank_prev", "/track/bank/page/-", "1-8")
        elif lab == "track ▶":
            targets[key_id] = ("bank_next", "/track/bank/page/+", "9-16")
    if not targets:
        fallback = (
            ("key_8", ("bank_prev", "/track/bank/page/-", "1-8")),
            ("key_9", ("bank_next", "/track/bank/page/+", "9-16")),
        )
        for key_id, spec in fallback:
            bm = page.buttons.get(key_id)
            if bm is not None and bm.osc_address in ("/track/-", "/track/+"):
                targets[key_id] = spec
    for key_id, (role, addr, label) in targets.items():
        bm = page.buttons[key_id]
        bm.role = role
        bm.label = label
        bm.osc_address = addr
        bm.mode = "osc"
        bm.osc_followup = ("/refresh",)
    page.swipes["swipe_left"] = ButtonMap(mode="none", label="")
    page.swipes["swipe_right"] = ButtonMap(mode="none", label="")


def _strips_master_retarget(page: Page) -> None:
    """Point a Strips page's channel-strip keys at the master.

    Saved configs built before master targeting carry the cursor-track
    addresses (/track/selected/...); only those are rewritten, so a
    manually mapped key survives. Idempotent.
    """
    for bm in page.buttons.values():
        attr = _STRIP_MASTER_ATTRS.get(bm.role)
        if attr is not None and (bm.osc_address or "").startswith(
                "/track/selected/"):
            bm.osc_address = f"/master/{attr}"


def _migrate_strips_page(cfg: "AppConfig") -> None:
    """Add (or upgrade) the Strips page: 8 track strips + pair knobs.

    Idempotent. A missing page is inserted after Sends (after Mixer when
    no Sends page exists) and gated on the config being page-era (a
    Mixer page exists): flat pre-pages legacy configs keep their single
    wrapped page untouched. An existing page predating the bank keys is
    upgraded in place (Track keys -> bank keys, swipes off). A Moss-only
    deck gets new pages translated on insertion — the migrations run
    after ``ensure_moss_translation``, so an untranslated page would
    carry MIDI modes the bridge bypasses.
    """
    page = next((p for p in cfg.pages if p.name == "Strips"), None)
    if page is not None:
        if not any(bm.role in ("bank_prev", "bank_next")
                   for bm in page.buttons.values()):
            _upgrade_strips_banks(page)
        # Bank keys fire /refresh after paging so the new bank's state
        # lands immediately. Configs saved between the bank-key build and
        # this change carry bank keys without the follow-up; fill it in
        # (idempotent).
        for bm in page.buttons.values():
            if bm.role in ("bank_prev", "bank_next") and bm.osc_address \
                    in _OSC_FOLLOWUPS:
                bm.osc_followup = _OSC_FOLLOWUPS[bm.osc_address]
        _strips_master_retarget(page)
        return
    if not any(p.name == "Mixer" for p in cfg.pages):
        return
    page = _make_page("Strips", _STRIPS_LCD, track_strip_keys=[1, 2, 3, 4],
                      press_cycles_ranges=True)
    if cfg.moss_only:
        _translate_page_to_osc(page)
    # After Sends when present, after Mixer otherwise.
    sends = next((i for i, p in enumerate(cfg.pages)
                  if p.name == "Sends"), None)
    anchor = next((i for i, p in enumerate(cfg.pages)
                   if p.name == "Mixer"), None)
    if anchor is None:
        cfg.pages.append(page)
    else:
        cfg.pages.insert((sends if sends is not None else anchor) + 1, page)

