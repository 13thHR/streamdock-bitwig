"""Bridge engine: device events -> MIDI mappings, and Bitwig feedback -> state.

This is the heart of the app. It subscribes to normalised :class:`ControlEvent`
values from the device layer, applies the user's mappings (including the
coarse / medium / fine encoder refinement), and emits MIDI. It also parses the
sysex feedback stream emitted by the Bitwig controller script and keeps a
:class:`FeedbackState` that the UI / LCD renderer can display.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

# /track/{1-8}/{attr} state feedback (Moss send side) for the channel strip.
_TRACK_ATTR_RE = re.compile(r"/track/([1-8])/(mute|solo|recarm|monitor)$")
# The selected-track mirror carries the same attributes; on a track
# switch some of them (solo!) arrive ONLY in this form.
_TRACK_SEL_ATTR_RE = re.compile(r"/track/selected/(mute|solo|recarm|monitor)$")
_TRACK_ATTR_NAMES = ("mute", "solo", "recarm", "monitor")
# Custom page: Moss exposes 20 assignable actions (Moss Settings -> Actions,
# triggered as /action/{n} — the number is part of the address path); six
# action keys fit on the page, Bank ▲/▼ swaps which six they drive.
_CUSTOM_ACTIONS = 20
_CUSTOM_PER_PAGE = 6
_CUSTOM_SUBPAGES = -(-_CUSTOM_ACTIONS // _CUSTOM_PER_PAGE)   # ceil = 4
# Slot order = Action 1..6: top row first (Action 1-3 on key_10..12),
# then the bottom row (Action 4-6 on key_5..7). Bank keys sit on key_8/9.
_CUSTOM_ACTION_KEYS = ("key_10", "key_11", "key_12", "key_5", "key_6", "key_7")
# Per-send activation/volume feedback: the write path uses it to wake sends
# stuck at volume 0 (they ignore bare OSC writes until their activation
# is nudged — verified live against Moss 26.6.5).
_OSC_SEND_RE = re.compile(r"/track/([1-8])/send/([1-8])/(activated|volume)$")

# Beat behind the enable-toggle before a send's volume write goes out:
# Bitwig commits the enabled flip only after the command burst that carries
# the toggle has been processed (seconds test against this).
_SEND_WAKE_DELAY = 0.25
_OSC_SEND_VOL_RE = re.compile(r"/track/([1-8])/send/([1-8])/volume$")
# Device-parameter feedback: names label the pads, exists flags keep the
# range cycle off dead slots, values sync the dial needles.
_DEVICE_PARAM_RE = re.compile(r"/device/param/([1-8])/(name|exists|value)$")
_PARAM_STR_RE = re.compile(r"/device/param/([1-8])/valueStr$")
# Numeric mixer feedback (track/master volume + pan): the knob needles
# follow manual moves in Bitwig. Sends have their own state path above.
_MIXER_VAL_RE = re.compile(
    r"^(?:/track/(?:selected|[1-8])|/master)/(?:volume|pan)$")
# Strips-page track state: Moss's native per-track VU (enabled with
# /track/vu 1), names, exists flags, and the absolute-volume form the
# pair-knob re-seed reads.
# One branch for all per-track states the Strips page consumes: VU,
# name, exists, colour, position — numbered OR selected-mirror form
# (Moss sends either depending on when the value changed). The selected
# mirror of name/position is handled elsewhere / not slot state.
_TRACK_STATE_RE = re.compile(
    r"^/track/([1-8]|selected)/(vu|name|exists|color|position)$")
_TRACK_VOL_NUM_RE = re.compile(r"^/track/([1-8])/volume$")
# Output section (Strips page): master attribute pushes light the
# Mute/Solo/Arm/Mon rims there (probe-verified: Moss pushes these on
# change and in the /refresh flush).
_MASTER_ATTR_RE = re.compile(r"^/master/(mute|solo|recarm|monitor)$")
_RGB_RE = re.compile(r"^rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,"
                     r"\s*(\d{1,3})\s*\)$", re.IGNORECASE)


def _parse_rgb(text: str) -> Optional[Tuple[int, int, int]]:
    """Moss's {color} format: "rgb(r,g,b)" with 0-255 components."""
    m = _RGB_RE.match(text.strip())
    if m is None:
        return None
    rgb = tuple(min(255, max(0, int(g))) for g in m.groups())
    return rgb  # type: ignore[return-value]
# Master fader read-out ("-5.8 dB", "+0.0 dB"): the linear gain it implies
# corrects the Spectrum Tap levels for Bitwig's post-chain master volume.
_MASTER_DB_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*dB$", re.IGNORECASE)
# Moss formats switch-type params (Keytrack, Stereo, ...) with boolean
# words; a slot whose valueStr is one of these is a 2-state toggle: the
# pad draws a switch and rotation/press set it absolutely.
_PARAM_SWITCH_WORDS = frozenset(("on", "off", "yes", "no", "enabled",
                                 "disabled", "true", "false"))
# A valueStr that starts with a digit (or sign+digit) is a formatted
# numeric read-out ("745 Hz"); anything else non-empty and non-boolean is
# an option name -> menu-selection param (sine/saw/filter-type enums).
_PARAM_MENU_NUM_RE = re.compile(r"[+-]?[0-9]")
# Bipolar read-outs: Moss/Bitwig format signed amounts ("+0.47 st",
# "-0.22 Hz") for +/- controls, and park their zero mid-range ("0.00 st"
# at ~64). A sign marks the slot centre-referenced - except dB levels,
# where a minus just means "below nominal" (Gain/Mix stay plain dials).
_PARAM_ZERO_RE = re.compile(r"^[+-]?0(\.0+)?(\s|\?|$)")
# Moss's unknown-unit format ("26 ?"): Bitwig exposes no formatter for the
# param (LFO phase), so Moss appends "?". A bare number + "?" parked
# mid-range is that same bipolar signature as the zero read-out.
_PARAM_UNKNOWN_RE = re.compile(r"[+-]?[0-9][0-9.]*\s*\?$")
# Zero band: bipolar 0 sits at ~64, but the read-out/value pair lands in
# varying order - allow generous slack around centre (unipolar zeros sit
# at the extremes, far outside this band).
_CENTERED_LO, _CENTERED_HI = 48, 80
# One detent on a menu param moves one option. Enum options are evenly
# spaced across the value range; 21 crosses the half-spacing for typical
# option counts and Moss snaps the write to the nearest option anyway.
_MENU_STEP = 21

import mido

from .config import (BANK_MODES, ENCODER_IDS, PAGE_MODES, RANGE_MODES,
                     AppConfig, _PAGE_KNOB_BANKS)
from .keystrokes import send_combo, send_sim
from .moss_actions import read_action_names
from .device import ControlEvent, _BaseDevice
from .midi import MidiBridge
from .osc import OscListener, OscSender

# --- Feedback protocol (MIDI-CI-style sysex over loopMIDI) ---------------
# Every feedback message is:  F0 7D <type> <payload...> F7
SYSEX_DEVICE_ID = 0x7D
FB_TRANSPORT = 0x01   # payload: [playing, recording, looping]  (0 / 127)
FB_VALUE = 0x10       # payload: [knob, value]                  -> sync encoder
FB_MIXER = 0x20       # payload: [track, mute, solo, volume]
FB_CLIP = 0x30        # payload: [track, clip, state]


@dataclass
class FeedbackState:
    """Live state pushed from Bitwig, used for LCD / UI feedback."""

    playing: bool = False
    recording: bool = False
    looping: bool = False
    overdubbing: bool = False
    clicking: bool = False
    track_name: str = ""      # cursor track name (Moss /track/selected/name)
    track_index: int = 0      # cursor track 1-8 per Moss /track/{i}/selected;
                              # 0 = unknown yet
    track_mute: bool = False  # channel-strip state of the tracked track
    track_solo: bool = False
    track_recarm: bool = False
    track_monitor: bool = False
    master_mute: bool = False  # output section (Strips page keys): Moss
    master_solo: bool = False  # /master/{mute,solo,recarm,monitor} pushes
    master_recarm: bool = False
    master_monitor: bool = False
    track_attrs: Dict[Tuple[int, str], bool] = field(default_factory=dict)
                            # Per-track memory of channel-strip pushes
                            # ((idx, attr) -> on): switching tracks
                            # re-seeds the indicators from here instead
                            # of showing the old track's state.
    device_enabled: bool = True   # cursor device NOT bypassed (Moss
                                  # /device/bypass sends 1 = bypassed;
                                  # the Device On/Off rim shows the
                                  # inverted state: lit = on)
    custom_subpage: int = 0       # Custom page action subpage: 0 = actions
                                  # 1-6, 1 = 7-12, 2 = 13-18, 3 = 19-20
    action_names: List[str] = field(default_factory=list)
                                  # display names for Moss's 20 assignable
                                  # actions (index = action number - 1):
                                  # manual config names win, else the names
                                  # read from Bitwig's settings file, else
                                  # "" (the keys then show "Action N")
    strs: Dict[str, str] = field(default_factory=dict)  # Moss's formatted
                                # feedback ("/track/3/volumeStr" -> "-5.8 dB")
                                # for the pad read-outs
    sends: Dict[Tuple[int, int], Dict[str, int]] = field(default_factory=dict)
                            # Moss /track/{i}/send/{k}/{activated,volume}
                            # feedback keyed by (track, send) ->
                            # {"act": 0|1, "vol": 0..127}; lets the knob
                            # path wake sends stuck at volume 0.
    track_vu: Dict[int, float] = field(default_factory=dict)
                            # Moss /track/{i}/vu: 0..1 per track (the
                            # Strips page's bars). Quiet tracks push
                            # nothing - the display decays from the
                            # timestamp below.
    track_vu_ts: Dict[int, float] = field(default_factory=dict)
                            # monotonic time of each track's last VU push
    track_vols: Dict[int, int] = field(default_factory=dict)
                            # last known /track/{i}/volume (raw Moss
                            # scale): the Strips pair knobs park on it
    track_names: Dict[int, str] = field(default_factory=dict)
                            # /track/{i}/name per track (Strips labels)
    track_exists: Dict[int, bool] = field(default_factory=dict)
                            # /track/{i}/exists per track
    track_colors: Dict[int, Tuple[int, int, int]] = field(default_factory=dict)
                            # /track/{i}/color: "rgb(r,g,b)" parsed to a
                            # tuple - the Strips page's name chips wear
                            # Bitwig's real track colours
    track_positions: Dict[int, int] = field(default_factory=dict)
                            # /track/{i}/position: each slot's ABSOLUTE
                            # 0-based track index - /track/{1-8} addresses
                            # are bank-relative, so this is what tells the
                            # bridge which block of 8 tracks is in view
    bank_range: Tuple[str, str] = ("1-8", "9-16")
                            # (current, next) bank range labels for the
                            # Strips page's bank keys, recomputed from
                            # the position/exists pushes
    param_names: Dict[int, str] = field(default_factory=dict)
                            # /device/param/{n}/name: the real parameter
                            # name ("Filt Freq") for the pad labels.
    param_exists: Dict[int, bool] = field(default_factory=dict)
                            # /device/param/{n}/exists: False = the slot is
                            # dead on the current device param page.
    param_switches: Dict[int, bool] = field(default_factory=dict)
                            # Slots whose valueStr is a boolean word
                            # ("On"/"Off"): 2-state toggles get the switch
                            # face and absolute rotation/press.
    param_menus: Dict[int, bool] = field(default_factory=dict)
                            # Slots whose valueStr is an option name
                            # (non-numeric, non-boolean): menu-selection
                            # params get the menu face and stepped turns.
    param_centered: Dict[int, bool] = field(default_factory=dict)
                            # Slots Moss reports as bipolar (semitone
                            # read-outs, or zero parked mid-range): their
                            # dial draws centre-referenced from 12 o'clock.
    param_values: Dict[int, int] = field(default_factory=dict)
                            # Last known /device/param/{n} values: seed an
                            # encoder position when a slide lands it on a
                            # slot it was not tracking yet.
    device_name: str = ""       # cursor device name ("Phase-4")
    device_page_name: str = ""  # current Moss device param page ("Filter")
    values: Dict[int, int] = field(default_factory=dict)
    mixer: Dict[int, Tuple[int, int, int]] = field(default_factory=dict)
    clips: Dict[Tuple[int, int], int] = field(default_factory=dict)


class Bridge:
    """Wires the device, the mappings, and the MIDI ports together."""

    def __init__(self, config: AppConfig, midi: MidiBridge, device: _BaseDevice):
        self.config = config
        self.midi = midi
        self.device = device
        self.state = FeedbackState()
        self.on_update: Optional[Callable[[], None]] = None
        self.osc = OscSender()
        self.osc_listener: Optional[OscListener] = None
        self._attached = False
        # Device-param values we wrote, so Moss's delayed echo of our own
        # write does not sync the dial needle backwards.
        self._param_last_write: Dict[int, int] = {}
        # Mixer (volume/pan) values we wrote: the same echo guard as device
        # params, keyed by the canonical (resolved) address.
        self._mixer_last_write: Dict[str, int] = {}
        # The track bank's first position (1-based): a change means the
        # bank scrolled and /track/{1-8} re-points (guard drop follows).
        self._bank_start = 0
        # Sends whose activation we have just toggled on: the volume write
        # waits a beat behind the enable (see _on_knob_rotate).
        self._send_wake_pending: set = set()
        # Optional SpectrumEngine: the Spectrum Tap plugin's /spectrum/levels
        # feed is routed straight into it (see _handle_osc_message).
        self.spectrum = None
        # Diagnostic trail: when a path is set, key Strips events (page
        # changes, bank presses, volume pushes + needle syncs, knob
        # presses) append one line each. Truncated on attach, capped —
        # a live session stays debuggable after the fact.
        self.diag_path: Optional[Path] = None
        self._diag_lock = threading.Lock()

    def _diag(self, event: str) -> None:
        """Append one timestamped line to the diagnostic log (if set)."""
        if self.diag_path is None:
            return
        line = f"{time.strftime('%H:%M:%S')} {event}\n"
        try:
            with self._diag_lock:
                if self.diag_path.exists() and \
                        self.diag_path.stat().st_size > 256 * 1024:
                    self.diag_path.write_text("", encoding="utf-8")
                with open(self.diag_path, "a", encoding="utf-8") as fh:
                    fh.write(line)
        except OSError:
            pass

    def attach(self) -> None:
        if self._attached:
            return
        self.device.on_event = self._handle_event
        self.midi.on_feedback = self._handle_feedback
        self._attached = True
        # Fresh diagnostic session: truncate the trail, log the link.
        if self.diag_path is not None:
            try:
                self.diag_path.write_text("", encoding="utf-8")
            except OSError:
                pass
        self._diag(f"ATTACH listen={self.config.osc_listen_port} "
                   f"moss={self.config.osc_host}:{self.config.osc_port}")
        # Moss link: listen for the extension's state feedback.
        if self.config.osc_listen_port > 0:
            self.osc_listener = OscListener(
                self.config.osc_listen_port, self._handle_osc_message)
            if not self.osc_listener.start():
                print(f"[bridge] OSC listen port {self.config.osc_listen_port}"
                      " unavailable", flush=True)
        # Ask Moss for a state flush: its /track/{i}/selected flags seed the
        # deck's track reference so track stepping works from the first press.
        self.osc.send(self.config.osc_host, self.config.osc_port, "/refresh")
        # Strips page: enable Moss's native per-track VU notifications at
        # startup (re-sent on every Strips-page entry — see
        # on_page_entered — so a Moss restart never leaves the bars dark).
        self.osc.send(self.config.osc_host, self.config.osc_port,
                      "/track/vu", 1)
        # Custom page: point the action keys at subpage 0 — a config saved
        # while another subpage was showing would carry its labels — and
        # pull the action names from Bitwig's settings file.
        self.refresh_action_names()

    def detach(self) -> None:
        self.device.on_event = None
        self.midi.on_feedback = None
        if self.osc_listener is not None:
            self.osc_listener.stop()
            self.osc_listener = None
        self._attached = False

    # ---- OSC state feedback (Moss link) ---------------------------------
    # Moss sends these on its "Port to send to" whenever the state changes
    # (values {0,1}, scaled to its configured resolution).
    _OSC_STATE_MAP = {"/play": "playing", "/record": "recording",
                      "/repeat": "looping", "/overdub": "overdubbing",
                      "/click": "clicking"}

    # Track ◀/▶ step Moss's track bank (/track/+ / /track/-). A wire probe
    # against healthy Moss confirmed: /track/{i}/select is 1-based identity
    # (/track/5/select -> track 5) and +/- step the bank, each emitting
    # /track/{i}/selected feedback. Bank stepping is preferred over absolute
    # selects: Moss handles bank ends internally (no out-of-range commands)
    # and a stale internal pointer makes a step land visibly instead of
    # silently no-op'ing. The deck keeps its own counter (seeded by the
    # startup /refresh flush, corrected by selection feedback) for knob
    # targeting.
    _TRACK_STEP = {"/track/+": 1, "/track/-": -1}

    def _resolve_track_address(self, address: str) -> str:
        """Point /track/selected/... at the deck's tracked track index.

        Moss's "selected track" mirror can stay pinned to track 1 in some
        Bitwig sessions; addressing the tracked index absolutely makes every
        track-relative control follow the deck's reference instead.
        """
        idx = self.state.track_index
        if idx and address.startswith("/track/selected/"):
            return f"/track/{idx}{address[len('/track/selected'):]}"
        return address

    @staticmethod
    def _encode_osc(address: str, args: tuple) -> tuple:
        """Apply Moss's OSC message-shape quirks.

        Moss reads layout names from the message *value*, not the address
        path (LayoutModule does toString(value)). The documented
        "/layout/mix" must therefore go out as "/layout" + the string "mix"
        or Moss throws "String parameter missing" and nothing switches.
        """
        if not args and address.startswith("/layout/"):
            return "/layout", (address[len("/layout/"):],)
        return address, args

    def send_osc(self, address: str, arg=None) -> None:
        """Send one OSC message to Moss with the encode quirks applied."""
        args = () if arg is None else (arg,)
        address, args = self._encode_osc(address, args)
        self.osc.send(self.config.osc_host, self.config.osc_port, address,
                      *args)

    # Optional hook (diagnostics): every decoded Moss message, pre-filter.
    on_osc_in: Optional[Callable[[str, list], None]] = None

    def _latch_centred(self, n: int) -> None:
        """Judge slot ``n``'s bipolar signatures against the latest
        feedback and latch the centre-referenced dial when any matches.

        Called from BOTH the valueStr and the value handlers: Moss
        pushes the pair in varying order, so the judgement must run with
        whatever is newest - a stale value must not block a signed
        read-out that lands before its value.
        """
        if self.state.param_centered.get(n, False):
            return
        vs = self.state.strs.get(f"/device/param/{n}/valueStr", "").strip()
        if not vs:
            return
        val = self.state.param_values.get(n)
        # Signed amount read-out ("-0.22 Hz", "+45.00 st", "+1.7 dB"):
        # +/- control. Trust the sign when it agrees with the side of
        # centre the value sits on (level read-outs like Gain's
        # "-9.9 dB" at 69 sit on the wrong side); keep dB to small
        # values (large dB = level, not amount).
        if vs[:1] in ("+", "-"):
            neg = vs[0] == "-"
            if val is None or val == 64 or (val < 64) == neg:
                num = None
                try:
                    num = float(vs[1:].split()[0])
                except ValueError:
                    pass
                if num is None or not vs.lower().endswith("db") \
                        or abs(num) <= 6:
                    self.state.param_centered[n] = True
                    return
        # Zero read-out parked mid-range: Moss maps bipolar 0 to the
        # centre.
        if _PARAM_ZERO_RE.match(vs) and val is not None \
                and _CENTERED_LO <= val <= _CENTERED_HI:
            self.state.param_centered[n] = True
            return
        # Unknown-unit read-out ("26 ?"): Moss has no formatter for the
        # param (LFO phase) - the format is the bipolar signal, at any
        # value.
        if _PARAM_UNKNOWN_RE.match(vs):
            self.state.param_centered[n] = True

    def _master_fader_gain(self) -> float:
        """Linear gain of Bitwig's master fader, from Moss's read-out.

        The Spectrum Tap plugin meters the master chain *before* the
        volume fader (Bitwig applies it after the device chain), so a
        fader move would otherwise leave the meters untouched. Moss
        pushes ``/master/volumeStr`` (e.g. "-5.8 dB") on every change;
        the linear gain 10^(dB/20) rescales the plugin's band levels so
        the pads read like a post-fader meter. An unknown read-out (never
        pushed yet) means Bitwig's default 0 dB: unity gain.
        """
        text = (self.state.strs.get("/master/volumeStr") or "").strip()
        if not text:
            return 1.0
        if text.lower().startswith("-inf"):
            return 0.0   # fader down: nothing reaches the output
        m = _MASTER_DB_RE.match(text)
        if m is None:
            return 1.0
        return 10.0 ** (float(m.group(1)) / 20.0)

    def _handle_osc_message(self, address: str, args) -> None:
        """Apply Moss's sent transport state to the feedback state."""
        if self.on_osc_in is not None:
            try:
                self.on_osc_in(address, list(args))
            except Exception:
                pass
        # Spectrum Tap plugin (inside Bitwig's master): 16 band levels
        # 0..1 for the LED meters. The plugin taps the master chain
        # BEFORE Bitwig applies the master volume (the fader sits after
        # the device chain), so the levels are rescaled by the fader's
        # linear gain from Moss's read-out — the meters then behave like
        # a true post-fader meter. No redraw here — the spectrum timer
        # pushes the pads on its own cadence.
        if address == "/spectrum/levels":
            if self.spectrum is not None:
                gain = self._master_fader_gain()
                if gain == 1.0:
                    self.spectrum.feed_external(list(args))
                else:
                    self.spectrum.feed_external([v * gain for v in args])
            return
        # Formatted feedback ("volumeStr" etc.) feeds the pad read-outs;
        # stored under the received address, looked up with the
        # selected-mirror / numbered-track variants by the display layer.
        if address.endswith("Str") and args:
            self.state.strs[address] = str(args[0])
            m = _PARAM_STR_RE.match(address)
            if m:
                n = int(m.group(1))
                vs = str(args[0]).strip()
                is_sw = vs.lower() in _PARAM_SWITCH_WORDS
                is_menu = (not is_sw and vs != ""
                           and not _PARAM_MENU_NUM_RE.match(vs))
                if self.state.param_switches.get(n, False) != is_sw:
                    self.state.param_switches[n] = is_sw
                if self.state.param_menus.get(n, False) != is_menu:
                    self.state.param_menus[n] = is_menu
                self._latch_centred(n)
            self._notify()
            return
        # Numeric per-send state (activation + volume), stored for the knob
        # path's stuck-send wake; no redraw (the pads read *Str strings).
        m = _OSC_SEND_RE.match(address)
        if m and args:
            try:
                val = int(args[0])
            except (TypeError, ValueError):
                return
            key = (int(m.group(1)), int(m.group(2)))
            slot = self.state.sends.setdefault(key, {})
            slot["act" if m.group(3) == "activated" else "vol"] = val
            if m.group(3) == "activated" and val:
                # Moss confirms the enable: the pending volume write may
                # follow bare writes now.
                self._send_wake_pending.discard(key)
            return
        # Device on/off feedback: Moss pushes /device/bypass (1 = the
        # device is bypassed). The Device On/Off key's rim shows the
        # inverted state: lit while the device is ON.
        if address == "/device/bypass" and args:
            enabled = not bool(args[0])
            if self.state.device_enabled != enabled:
                self.state.device_enabled = enabled
                self._notify()
            return
        # Cursor device identity: Moss pushes /device/name on every device
        # change (track switch, sibling step). A new device means a new
        # exists/value/switch context: drop the stale last writes (they
        # refer to the old device) and pull one full /refresh so the pads
        # re-seed completely. (The refresh response's own name matches -
        # the refresh cannot loop.)
        if address == "/device/name" and args:
            name = str(args[0])
            if name != self.state.device_name:
                seeded = self.state.device_name != ""
                self.state.device_name = name
                if seeded:
                    # Real device switch: drop the old device's stale last
                    # writes and centred latches, and pull one full
                    # /refresh so the pads re-seed (its valueStr push
                    # re-latches). On the FIRST seed there is nothing
                    # stale, and the flush's valueStrs may already have
                    # latched this device's centred params before this
                    # message arrives - clearing then would wipe them,
                    # and no /refresh follows to set them again.
                    self._param_last_write.clear()
                    self.state.param_centered.clear()
                    self.osc.send(self.config.osc_host,
                                  self.config.osc_port, "/refresh")
                # New device, new param set: land every device-param knob
                # on its first live range so the strips read in Bitwig's
                # panel order again (swipe layers must not carry over).
                self.resync_knob_layers()
            return
        # Device-param page name: Moss pushes it on every param-page switch.
        # The switch push carries names/values but NOT exists flags, so one
        # /refresh re-seeds the dead-slot knowledge. (The refresh response's
        # own name matches and the refresh cannot loop.)
        if address == "/device/page/selected/name" and args:
            name = str(args[0])
            if name != self.state.device_page_name:
                seeded = self.state.device_page_name != ""
                self.state.device_page_name = name
                if seeded:
                    # Real page switch: drop the old page's stale last
                    # writes and centred latches, and pull one full
                    # /refresh (its valueStr push re-latches). On the
                    # FIRST seed the flush's valueStrs may already have
                    # latched this page's centred params before this
                    # message arrives - clearing then would wipe them,
                    # and no /refresh follows to set them again.
                    self._param_last_write.clear()
                    self.state.param_centered.clear()
                    self.osc.send(self.config.osc_host,
                                  self.config.osc_port, "/refresh")
                # Param page switched: same re-sync - the new page's
                # parameters start at layer 1, like the panel presents them.
                self.resync_knob_layers()
            return
        # Device-param state: names label the pads, exists flags keep the
        # range cycle off dead slots, values sync the dial needles. Moss
        # pushes all of these on param-page switches and echoes our own
        # writes seconds later; the last-write guard keeps those echoes
        # from dragging a needle backwards mid-turn.
        m = _DEVICE_PARAM_RE.match(address)
        if m and args:
            n, attr = int(m.group(1)), m.group(2)
            if attr == "name":
                name = str(args[0])
                if self.state.param_names.get(n) != name:
                    self.state.param_names[n] = name
                    self._notify()
            elif attr == "exists":
                on = bool(args[0])
                if self.state.param_exists.get(n) != on:
                    self.state.param_exists[n] = on
                    self._notify()
            else:
                try:
                    val = int(args[0])
                except (TypeError, ValueError):
                    return
                self.state.param_values[n] = val
                # Judge the bipolar signatures with the fresh value (the
                # read-out may have arrived before it).
                self._latch_centred(n)
                if self._param_last_write.get(n) == val:
                    return
                target = f"/device/param/{n}/value"
                synced = False
                for em in self.config.encoders.values():
                    rng = em.current_range()
                    if rng is not None and rng.osc_address == target \
                            and em.value != val:
                        em.value = max(0, min(127, val))
                        synced = True
                if synced:
                    self._notify()
            return
        # Numeric mixer feedback (track/master volume + pan): keep the knob
        # needles in step with manual moves in Bitwig. The changed value
        # re-renders the pads, whose read-out text comes from the *Str
        # forms stored above. The selected-mirror and the numbered-track
        # forms both canonicalise through the tracked index, so a knob
        # mapped either way follows whichever form Moss pushes. Our own
        # write's echo is guarded like device params: it must not drag the
        # needle backwards.
        m = _MIXER_VAL_RE.match(address)
        if m and args:
            try:
                val = int(args[0])
            except (TypeError, ValueError):
                return
            canon = self._resolve_track_address(address)
            # Remember fader positions for the Strips page: the pair knobs
            # park on the tracked value when they switch members.
            vm = _TRACK_VOL_NUM_RE.match(canon)
            diag_vol = vm is not None and address.endswith("/volume")
            if diag_vol:
                self.state.track_vols[int(vm.group(1))] = val
            if self._mixer_last_write.get(canon) == val:
                if diag_vol:
                    self._diag(f"VOL {address} {val}: guard-blocked "
                               "(matches the last write)")
                return
            top = max(1, self.config.osc_max_value - 1)
            pos = max(0, min(127, round(val / top * 127)))
            synced = False
            hits = []
            matched = 0
            for kid, em in self.config.encoders.items():
                rng = em.current_range()
                addr = rng.osc_address if rng is not None and rng.osc_address \
                    else em.osc_address
                if not addr or self._resolve_track_address(addr) != canon:
                    continue
                matched += 1
                if em.value != pos:
                    hits.append(f"{kid} {em.value}->{pos}")
                    em.value = pos
                    synced = True
            if diag_vol:
                detail = (", ".join(hits) if hits
                          else ("knob already there" if matched
                                else "no knob on this address"))
                self._diag(f"VOL {address} {val}: {detail}")
            if synced:
                self._notify()
            return
        # Strips page: Moss's native per-track state (VU enabled with
        # /track/vu 1), in numbered OR selected-mirror form. The VU
        # values share the volume scale (0..resolution-1); normalise to
        # 0..1 and stamp the time - quiet tracks push nothing, so the
        # display decays the bars from the stamp. No notify: the 90 ms
        # pad timer re-renders the strips on its own cadence (same as
        # the spectrum zone). selected/name is left to its dedicated
        # branch below (it also feeds the channel-strip label).
        m = _TRACK_STATE_RE.match(address)
        if m and args and not (m.group(1) == "selected"
                               and m.group(2) in ("name", "position")):
            ident, attr = m.group(1), m.group(2)
            if ident == "selected":
                if not self.state.track_index:
                    return
                n = self.state.track_index
            else:
                n = int(ident)
            if attr == "vu":
                try:
                    val = int(args[0])
                except (TypeError, ValueError):
                    return
                top = max(1, self.config.osc_max_value - 1)
                self.state.track_vu[n] = max(0.0, min(1.0, val / top))
                self.state.track_vu_ts[n] = time.monotonic()
            elif attr == "name":
                self.state.track_names[n] = str(args[0])
            elif attr == "exists":
                self.state.track_exists[n] = bool(args[0])
                self._refresh_bank_range()
            elif attr == "position":
                try:
                    self.state.track_positions[n] = int(args[0])
                except (TypeError, ValueError):
                    return
                self._refresh_bank_range()
            else:  # color
                rgb = _parse_rgb(str(args[0]))
                if rgb is not None:
                    self.state.track_colors[n] = rgb
            return
        if address == "/track/selected/name" and args:
            name = str(args[0])
            if name != self.state.track_name:
                self.state.track_name = name
                self._notify()
            # Mirror into the per-track memory: the Strips labels read it.
            if self.state.track_index:
                self.state.track_names[self.state.track_index] = name
            return
        # Channel-strip feedback for the tracked track lights Mute/Solo/Arm/Mon.
        # Every push is also remembered per track, so switching tracks can
        # re-seed the indicators instead of showing the old track's state.
        m = _TRACK_ATTR_RE.match(address)
        if m and args:
            idx, attr, on = int(m.group(1)), m.group(2), bool(args[0])
            self.state.track_attrs[(idx, attr)] = on
            if idx == self.state.track_index:
                self._set_track_attr(attr, on)
            return
        # The selected-track mirror: same attributes for Moss's current
        # selection - on a track switch this is often the ONLY form some
        # of them arrive in (solo, verified by wire probe).
        m = _TRACK_SEL_ATTR_RE.match(address)
        if m and args:
            attr, on = m.group(1), bool(args[0])
            if self.state.track_index:
                self.state.track_attrs[(self.state.track_index, attr)] = on
            self._set_track_attr(attr, on)
            return
        # Output section (Strips page): master attribute pushes.
        m = _MASTER_ATTR_RE.match(address)
        if m and args:
            attr, on = m.group(1), bool(args[0])
            field = f"master_{attr}"
            if getattr(self.state, field) != on:
                setattr(self.state, field, on)
                self._notify()
            return
        # Moss reports selection changes as /track/{i}/selected {1}; keep the
        # index so knob/Mute/Solo targeting follows the deck's tracked track.
        if address.startswith("/track/") and address.endswith("/selected") \
                and args:
            try:
                num = int(address.split("/")[2])
            except (IndexError, ValueError):
                num = 0
            if args[0] and 1 <= num <= 8 and num != self.state.track_index:
                self.state.track_index = num
                # The needles re-point at the new track: its echoes must
                # sync freely, so drop the old track's write guards.
                self._mixer_last_write.clear()
                self._reseed_track_attrs(num)
                self._notify()
            return
        attr = self._OSC_STATE_MAP.get(address)
        if attr is None or not args:
            return
        try:
            value = bool(args[0])
        except (TypeError, ValueError):
            return
        if getattr(self.state, attr) != value:
            setattr(self.state, attr, value)
            self._notify()

    def _notify(self) -> None:
        if self.on_update is not None:
            try:
                self.on_update()
            except Exception:
                pass

    def _set_track_attr(self, attr: str, on: bool) -> None:
        field = f"track_{attr}"
        if getattr(self.state, field) != on:
            setattr(self.state, field, on)
            self._notify()

    def _reseed_track_attrs(self, idx: int) -> None:
        """Point the channel-strip indicators at the newly tracked track.

        Moss pushes the new track's attributes before or after the
        selection message (and some only as the selected-mirror), so
        remembered per-track values re-seed instantly; anything never
        seen is requested with one /refresh."""
        missing = False
        for attr in _TRACK_ATTR_NAMES:
            on = self.state.track_attrs.get((idx, attr))
            if on is None:
                missing = True
                continue
            self._set_track_attr(attr, on)
        if missing:
            self.osc.send(self.config.osc_host, self.config.osc_port,
                          "/refresh")

    # ---- device events -> MIDI ----------------------------------------
    @property
    def moss_only(self) -> bool:
        """In Moss-only mode the deck only speaks OSC (no loopMIDI)."""
        return self.config.moss_only

    def _handle_event(self, ev: ControlEvent) -> None:
        if ev.kind == "button":
            self._on_button(ev)
        elif ev.kind == "knob_rotate":
            self._on_knob_rotate(ev)
        elif ev.kind == "knob_press":
            self._on_knob_press(ev)
        elif ev.kind == "swipe":
            self._on_swipe(ev)

    def _on_button(self, ev: ControlEvent) -> None:
        bm = self.config.buttons.get(f"key_{ev.key}")
        if bm is None or bm.mode == "none":
            return
        if ev.state == 1 and bm.knob_bank >= 0:
            # The key also flips the active page's knob bank; its own command
            # (OSC / note / …) below still fires.
            self._select_knob_bank(bm.knob_bank)
        if bm.mode in BANK_MODES:
            # Deck-side subpage cycling (Custom page): no OSC / MIDI message,
            # so it works in Moss-only and MIDI mode alike.
            if ev.state == 1:
                self._change_custom_subpage(bm.mode == "bank_up")
            return
        if bm.mode in PAGE_MODES:
            # Page navigation: act on the press edge only.
            if ev.state == 1:
                self._change_page(bm.mode)
            return
        if bm.mode == "keys":
            # Simulated keystrokes into the focused window (Bitwig is
            # auto-focused first; app/keystrokes.py drops the combo when
            # Bitwig isn't running). Press edge only, like every other mode.
            if ev.state == 1 and bm.keys:
                send_combo(bm.keys)
            return
        if bm.mode == "osc":
            # OSC control (e.g. DrivenByMoss): fire on the press edge.
            if ev.state == 1 and bm.osc_address:
                self._diag(f"KEY-OSC {bm.osc_address} "
                           f"followup={list(bm.osc_followup)}")
                if bm.role in ("bank_prev", "bank_next"):
                    # The bank re-points /track/{1-8} at other tracks:
                    # drop the value-based write guards so the new
                    # bank's first pushes sync the needles freely —
                    # otherwise a collision reads as "my own echo" and
                    # freezes the needle (the press re-park then is the
                    # only thing that corrects it).
                    self._mixer_last_write.clear()
                    self._diag("BANK-GUARD-CLEAR (key press)")
                address = bm.osc_address
                args = () if bm.osc_arg is None else (bm.osc_arg,)
                address, args = self._encode_osc(address, args)
                if address in self._TRACK_STEP:
                    step = self._TRACK_STEP[address]
                    cur = self.state.track_index or 1
                    self.state.track_index = min(8, max(1, cur + step))
                    # The needles re-point: drop the old track's write
                    # guards so the new track's first push syncs freely.
                    self._mixer_last_write.clear()
                    self._notify()
                address = self._resolve_track_address(address)
                self.osc.send(self.config.osc_host, self.config.osc_port,
                              address, *args)
                for follow in bm.osc_followup:
                    self.send_osc(follow)
            return
        # MIDI modes are bypassed while the deck is Moss-only.
        if self.moss_only:
            return
        pressed = ev.state == 1
        if bm.mode == "note":
            if pressed:
                self.midi.send_note(bm.channel, bm.note, bm.velocity)
            else:
                self.midi.send_note_off(bm.channel, bm.note)
        elif bm.mode == "cc":
            value = bm.press_value if pressed else bm.release_value
            self.midi.send_cc(bm.channel, bm.control, value)

    def _switch_param_of(self, em) -> Optional[int]:
        """The param number when ``em``'s active range is a switch-type
        device param (boolean valueStr like "On"/"Off"), else None."""
        if em is None or em.mode != "osc":
            return None
        rng = em.current_range()
        if rng is None:
            return None
        m = _DEVICE_PARAM_RE.match(rng.osc_address or "")
        if m is None or m.group(2) != "value":
            return None
        n = int(m.group(1))
        return n if self.state.param_switches.get(n, False) else None

    def _menu_param_of(self, em) -> Optional[int]:
        """The param number when ``em``'s active range is a menu-type
        device param (option-name valueStr like "Saw"), else None."""
        if em is None or em.mode != "osc":
            return None
        rng = em.current_range()
        if rng is None:
            return None
        m = _DEVICE_PARAM_RE.match(rng.osc_address or "")
        if m is None or m.group(2) != "value":
            return None
        n = int(m.group(1))
        return n if self.state.param_menus.get(n, False) else None

    def _on_knob_rotate(self, ev: ControlEvent) -> None:
        em = self.config.encoders.get(f"knob_{ev.knob}")
        if em is None:
            return
        if em.mode == "none":
            return   # spectrum-zone knob: inert, the pad shows the meter
        delta = em.step
        clockwise = ev.direction == "right"
        right = clockwise != em.invert
        if em.mode == "sim":
            # Simulated-input knob: the turn types a Bitwig shortcut instead
            # of moving a value (clockwise = up / zoom-in; invert flips it).
            send_sim(em.sim, right)
            return
        if self._switch_param_of(em) is not None:
            # Switch-type param (2 states): absolute direction mapping -
            # clockwise sets On, counter-clockwise Off. Refinement levels
            # and free-running positions do not apply.
            em.value = 127 if right else 0
        elif self._menu_param_of(em) is not None:
            # Menu-type param: one detent = one option step; Moss snaps
            # the write to the nearest option.
            em.value = min(127, max(0,
                           em.value + (_MENU_STEP if right else -_MENU_STEP)))
        elif right:
            em.value = min(127, em.value + delta)
        else:
            em.value = max(0, em.value - delta)
        if em.mode == "osc":
            # The active range decides which control the knob drives; fall
            # back to the encoder's own address when it has no ranges.
            rng = em.current_range()
            address = (rng.osc_address if rng is not None and rng.osc_address
                       else em.osc_address)
            if address:
                # Moss's value range is 0 .. (resolution - 1): its value
                # changer treats "osc_max_value" as the upper bound and clamps
                # anything above bound-1 ("Value must be <= range - 1"). Scale
                # the 0-127 knob position into that inclusive range.
                top = max(1, self.config.osc_max_value - 1)
                scaled = round(em.value / 127 * top)
                resolved = self._resolve_track_address(address)
                # A disabled send ignores bare volume writes; enable it
                # explicitly first (see the wake block below).
                wake = _OSC_SEND_VOL_RE.match(resolved)
                delayed_write = False
                if wake is not None:
                    key = (int(wake.group(1)), int(wake.group(2)))
                    st = self.state.sends.get(key)
                    if st is not None and st.get("act", 1) == 0:
                        # Disabled send: Bitwig drops volume writes into a
                        # disabled send, so enable it first. /activated is a
                        # blind TOGGLE (its value is ignored by Moss), so the
                        # gate must read the activation feedback, never the
                        # volume. Bitwig commits the enabled flip only after
                        # this burst of OSC commands has been processed, so a
                        # volume write in the same burst still sees the
                        # disabled send and is dropped: queue it a beat behind
                        # the enable instead. A second rotation while the
                        # enable is still in flight must not toggle again
                        # (that would flip the send back off).
                        if key not in self._send_wake_pending:
                            self._send_wake_pending.add(key)
                            self.send_osc(
                                f"/track/{key[0]}/send/{key[1]}/activated", 1)
                            delayed_write = True
                pm = _DEVICE_PARAM_RE.match(resolved)
                if pm is not None and pm.group(2) == "value":
                    # Remember the written value so Moss's delayed echo of
                    # it does not sync the needle backwards.
                    self._param_last_write[int(pm.group(1))] = scaled
                elif _MIXER_VAL_RE.match(resolved) is not None:
                    # Same guard for the mixer volume/pan needles.
                    self._mixer_last_write[resolved] = scaled
                    if resolved.endswith("/volume"):
                        self._diag(f"VOL-WRITE {resolved} {scaled}")
                if delayed_write:
                    timer = threading.Timer(
                        _SEND_WAKE_DELAY, self.osc.send,
                        args=(self.config.osc_host, self.config.osc_port,
                              resolved, scaled))
                    timer.daemon = True
                    timer.start()
                else:
                    self.osc.send(self.config.osc_host, self.config.osc_port,
                                  resolved, scaled)
        elif not self.moss_only:
            rng = em.current_range()
            control = rng.cc if rng is not None and rng.cc is not None else em.control
            self.midi.send_cc(em.channel, control, em.value)
        self._notify()

    def _on_knob_press(self, ev: ControlEvent) -> None:
        # The N4 only reports a press edge for encoders; cycle on it alone.
        if ev.state != 1:
            return
        em = self.config.encoders.get(f"knob_{ev.knob}")
        if em is None:
            return
        if em.mode == "sim":
            return   # refinement levels are meaningless for sim knobs
        if em.mode == "none":
            return   # spectrum-zone knob: inert
        if em.press_cycles_ranges and len(em.ranges) >= 2:
            # Strips page: press toggles which track of the pair the knob
            # drives (1/2, 3/4, 5/6, 7/8). Park the position on the new
            # track's known fader value so the first turn doesn't jump.
            em.cycle_range()
            self._seed_knob_from_track(em)
            self._diag(f"KNOB-PRESS knob_{ev.knob} -> range "
                       f"{em.range_index} parked at {em.value}")
            self._notify()
            return
        n = self._switch_param_of(em)
        if n is not None:
            # Switch-type param: press toggles On/Off (cycling refinement
            # levels is meaningless for a 2-state control).
            top = max(1, self.config.osc_max_value - 1)
            em.value = 0 if em.value > 63 else 127
            resolved = self._resolve_track_address(
                em.current_range().osc_address)
            scaled = round(em.value / 127 * top)
            self._param_last_write[n] = scaled
            self.osc.send(self.config.osc_host, self.config.osc_port,
                          resolved, scaled)
            self._notify()
            return
        if self._menu_param_of(em) is not None:
            # Menu-type param: press = next option (one clockwise detent).
            self._on_knob_rotate(
                ControlEvent("knob_rotate", knob=ev.knob, direction="right"))
            return
        em.cycle_level()
        self._notify()

    def _on_swipe(self, ev: ControlEvent) -> None:
        sm = self.config.swipes.get(f"swipe_{ev.direction}")
        if sm is None:
            return
        if sm.mode in RANGE_MODES:
            self._cycle_ranges(sm.mode == "range_next")
            return
        if sm.mode in PAGE_MODES:
            self._change_page(sm.mode)
            return
        if sm.mode == "none" or self.moss_only:
            return
        if sm.mode == "note":
            # Momentary "tap": note on immediately followed by note off.
            self.midi.send_note(sm.channel, sm.note, sm.velocity)
            self.midi.send_note_off(sm.channel, sm.note)
        elif sm.mode == "cc":
            self.midi.send_cc(sm.channel, sm.control, sm.press_value)

    def _change_page(self, mode: str) -> None:
        """Switch the active page (page_prev / page_next) and notify the UI."""
        if mode == "page_next":
            self.config.next_page()
        else:
            self.config.prev_page()
        self._notify()

    def _change_custom_subpage(self, up: bool) -> None:
        """Cycle the Custom page's action subpage (▲ = previous, ▼ = next,
        wrapping)."""
        self.set_custom_subpage(self.state.custom_subpage
                                + (-1 if up else 1))

    def set_custom_subpage(self, index: int) -> None:
        """Jump to an action subpage (0-based, wrapping)."""
        index %= _CUSTOM_SUBPAGES
        if index == self.state.custom_subpage:
            return
        self.state.custom_subpage = index
        self._apply_custom_subpage()
        self._notify()

    def page_subpage_count(self, page_name: str) -> int:
        """How many subpages a page has (only Custom splits into banks)."""
        return _CUSTOM_SUBPAGES if page_name.strip() == "Custom" else 1

    def refresh_action_names(self) -> None:
        """Adapt the Custom page labels to Moss's action settings.

        Manual names (config ``custom_action_names``) win per slot; empty
        slots fall back to the names persisted in Bitwig's settings file
        (read via :mod:`app.moss_actions`); anything still empty shows
        "Action N"."""
        manual = self.config.custom_action_names
        prefs = read_action_names()
        names = []
        for i in range(_CUSTOM_ACTIONS):
            m = manual[i].strip() if i < len(manual) else ""
            names.append(m or (prefs[i] if i < len(prefs) else ""))
        if names != self.state.action_names:
            self.state.action_names = names
            self._apply_custom_subpage()
            self._notify()

    def _apply_custom_subpage(self) -> None:
        """Point the Custom page's action keys at the current subpage.

        Moss's 20 assignable actions (Moss Settings -> Actions) arrive as
        /action/{1-20} — the number is part of the address path; an OSC
        argument would be ignored (verified in Moss's ActionModule). A
        key's label is its display name from ``state.action_names``
        (refreshed by refresh_action_names), else ``Action N``. Slots past
        action 20 go blank."""
        page = next((p for p in self.config.pages if p.name == "Custom"), None)
        if page is None:
            return
        base = self.state.custom_subpage * _CUSTOM_PER_PAGE
        names = self.state.action_names
        for slot, key_id in enumerate(_CUSTOM_ACTION_KEYS):
            bm = page.buttons.get(key_id)
            if bm is None:
                continue
            n = base + slot + 1
            if n <= _CUSTOM_ACTIONS:
                name = names[n - 1].strip() if n - 1 < len(names) else ""
                bm.label = name or f"Action {n}"
                bm.osc_address = f"/action/{n}"
                bm.osc_arg = None
                bm.osc_followup = ()
            else:
                bm.label = ""
                bm.osc_address = ""

    def _cycle_ranges(self, forward: bool) -> None:
        """Move every encoder on the active page to its next / previous
        control range (strip swipe). Device-param slots that do not exist
        on the current page are skipped, so a slide only ever lands on a
        live parameter. The pads re-render with the new labels."""
        for em in self.config.encoders.values():
            self._cycle_one_range(em, forward)
        self._notify()

    def _slot_dead(self, em, idx: int) -> bool:
        """True when ``em``'s range ``idx`` is a device-param slot Moss
        reports dead on the current page. Unknown exists state never
        counts as dead (better a dead slide than a stuck one)."""
        m = _DEVICE_PARAM_RE.match(em.ranges[idx].osc_address or "")
        return bool(m is not None and m.group(2) == "value"
                    and self.state.param_exists.get(int(m.group(1)), True)
                    is False)

    def _cycle_one_range(self, em, forward: bool) -> None:
        """cycle_range() with dead device-param slots skipped. Unknown
        exists state never skips (better a dead slide than a stuck one)."""
        n = len(em.ranges)
        if n < 2:
            return
        idx = em.range_index
        for _ in range(n):
            idx = (idx + (1 if forward else -1)) % n
            if self._slot_dead(em, idx):
                continue  # dead slot: try the next one
            em.range_index = idx
            m = _DEVICE_PARAM_RE.match(em.ranges[idx].osc_address or "")
            if m is not None and m.group(2) == "value":
                # Seed the encoder position from the slot's known value:
                # the knob was not tracking this slot until now.
                known = self.state.param_values.get(int(m.group(1)))
                if known is not None:
                    em.value = max(0, min(127, known))
            return
        # Every candidate is dead: stay where we are.

    def _resync_one(self, em) -> bool:
        """Land ``em`` on its first live range (its slot 1 when alive) and
        seed the knob position from that slot's known value. Returns True
        when the knob moved or re-seeded."""
        n = len(em.ranges)
        if n == 0:
            return False
        idx = 0
        for cand in range(n):
            if not self._slot_dead(em, cand):
                idx = cand
                break
        moved = em.range_index != idx
        em.range_index = idx
        m = _DEVICE_PARAM_RE.match(em.ranges[idx].osc_address or "")
        if m is not None and m.group(2) == "value":
            known = self.state.param_values.get(int(m.group(1)))
            if known is not None:
                val = max(0, min(127, known))
                if em.value != val:
                    em.value = val
                    moved = True
        return moved

    def resync_knob_layers(self) -> None:
        """Land every device-param knob on its first live range.

        The dead-slot skip in ``_cycle_one_range`` moves knobs unevenly on
        pages with fewer than eight parameters, so the knobs can end up on
        DIFFERENT swipe layers - the strips then read out of Bitwig's panel
        order (the perceived "zigzag": e.g. knobs 1/3 on layer 1 while 2/4
        sit on layer 2). Re-sync on every context change (Bitwig device or
        param-page switch, deck page entry) so the deck always presents
        params 1-4 and the swipe layer 5-8. Knobs without device-param
        ranges (mixer, sim) keep their position - they never drift."""
        touched = False
        for em in self.config.encoders.values():
            if not any(_DEVICE_PARAM_RE.match(r.osc_address or "")
                       for r in em.ranges):
                continue
            if self._resync_one(em):
                touched = True
        if touched:
            self._notify()

    def _select_knob_bank(self, index: int) -> None:
        """Flip the active page's knobs to knob bank ``index`` (see
        ``config._PAGE_KNOB_BANKS``). Rewrites each encoder's live fields from
        the bank spec — ``(label, mode, sim_or_osc_address)`` — so rotation
        and the pad read-out follow the new set; the pads re-render on notify.
        No-op when the page defines no banks or ``index`` is out of range.
        """
        page = self.config.page
        banks = _PAGE_KNOB_BANKS.get(page.name)
        if not banks or not 0 <= index < len(banks):
            return
        spec = banks[index]
        for i, key_id in enumerate(ENCODER_IDS):
            if i >= len(spec):
                break
            label, mode, addr = spec[i]
            em = page.encoders.get(key_id)
            if em is None:
                continue
            em.label = label
            em.mode = mode
            em.range_index = 0
            em.ranges = []            # banks drive a single control each
            if mode == "sim":
                em.sim = addr
                em.osc_address = ""
            else:
                em.sim = ""
                em.osc_address = addr
        self._notify()

    def _refresh_bank_range(self) -> None:
        """Recompute the Strips bank keys' range labels.

        /track/{1-8} addresses are bank-relative; Moss pushes each
        slot's ABSOLUTE position (/track/{i}/position, 0-based). The
        current label spans the existing slots' positions (a partial
        last bank reads e.g. "17-23"); the next label is the following
        block of 8. Banks page by 8, so starts stay 8-aligned.
        """
        pos = self.state.track_positions
        if not pos:
            return
        existing = [p for n, p in pos.items()
                    if self.state.track_exists.get(n, True)]
        if not existing:
            return
        start = min(existing) + 1
        end = max(existing) + 1
        if self._bank_start and start != self._bank_start:
            # The bank scrolled (also when done in Bitwig itself): the
            # slots re-point at other tracks — same guard-drop rule as
            # a bank-key press, so a value collision is not mistaken
            # for the echo of our own write.
            self._mixer_last_write.clear()
            self._diag(f"BANK-GUARD-CLEAR (scroll "
                       f"{self._bank_start}->{start})")
        self._bank_start = start
        new_range = (f"{start}-{end}", f"{start + 8}-{start + 15}")
        if new_range != self.state.bank_range:
            self._diag(f"BANK-RANGE {self.state.bank_range} -> {new_range}")
        self.state.bank_range = new_range

    def _seed_knob_from_track(self, em) -> None:
        """Park a pair knob on its active track's known fader value.

        The Strips page's knobs drive /track/{n}/volume; after a pair
        toggle (or on page entry) the stored position belongs to the
        previous track. Moss's volume pushes remember every fader, so the
        knob jumps straight onto the new track's value instead of leaving
        the first turn to snap from a stale position.
        """
        rng = em.current_range()
        addr = rng.osc_address if rng is not None else ""
        m = _TRACK_VOL_NUM_RE.match(addr or "")
        if m is None:
            return
        val = self.state.track_vols.get(int(m.group(1)))
        if val is None:
            return
        top = max(1, self.config.osc_max_value - 1)
        em.value = max(0, min(127, round(val / top * 127)))

    def on_page_entered(self, page_name: str) -> None:
        """Bridge-side page-entry side effects (called by the UI).

        Strips: re-enable Moss's VU notifications (a Moss restart forgets
        them) and park every pair knob on its track's fader value.
        """
        if page_name != "Strips":
            self._diag(f"PAGE {page_name}")
            return
        self._diag(f"PAGE {page_name} (VU enable + knob parks)")
        self.osc.send(self.config.osc_host, self.config.osc_port,
                      "/track/vu", 1)
        for em in self.config.page.encoders.values():
            if em.press_cycles_ranges:
                self._seed_knob_from_track(em)

    # ---- feedback <- Bitwig -------------------------------------------
    def _handle_feedback(self, msg: mido.Message) -> None:
        if msg.type == "sysex":
            self._parse_sysex(list(msg.data))

    def _parse_sysex(self, data) -> None:
        if data and data[0] == 0xF0:
            data = data[1:]
        if data and data[-1] == 0xF7:
            data = data[:-1]
        if len(data) < 3 or data[0] != SYSEX_DEVICE_ID:
            return
        msg_type = data[1]
        payload = data[2:]
        changed = False
        if msg_type == FB_TRANSPORT and len(payload) >= 3:
            self.state.playing = payload[0] > 0
            self.state.recording = payload[1] > 0
            self.state.looping = payload[2] > 0
            changed = True
        elif msg_type == FB_VALUE and len(payload) >= 2:
            knob, value = payload[0], payload[1]
            self.state.values[knob] = value
            em = self.config.encoders.get(f"knob_{knob}")
            if em is not None:
                em.value = max(0, min(127, int(value)))
            changed = True
        elif msg_type == FB_MIXER and len(payload) >= 4:
            track, mute, solo, vol = payload[:4]
            self.state.mixer[track] = (mute > 0, solo > 0, int(vol))
            changed = True
        elif msg_type == FB_CLIP and len(payload) >= 3:
            track, clip, state = payload[:3]
            self.state.clips[(track, clip)] = int(state)
            changed = True
        if changed:
            self._notify()

    # ---- helpers -------------------------------------------------------
    def save_config(self, path) -> None:
        self.config.save(path)

    def send_test_note(self, note: int = 60, channel: int = 0) -> None:
        self.midi.send_note(channel, note, 127)
        self.midi.send_note_off(channel, note)