"""Render the deck's LCD faces from the config + feedback state.

The same rendering function is used both to push images to the physical device
and to draw the live preview in the UI, so what you see in the app matches what
is on the deck.
"""
from __future__ import annotations

import re
import time
from dataclasses import replace
from typing import List, Optional

from .bridge import FeedbackState
from .config import ButtonMap, EncoderMap, AppConfig
from .device import _BaseDevice
from .icons import (BITWIG_BLACK, LCD_KEY_SIZE, TOUCH_KEY_SIZE, load_tiles,
                    render_dial_face, render_icon_key, render_key,
                    render_knob_face, render_menu_face, render_plain,
                    render_spectrum_face, render_switch_face,
                    render_text_face, render_track_strips_face,
                    round_corners)


# Device-parameter ranges get the rotary-dial face and Moss's real
# parameter name; this picks them out of a range's OSC address.
_PARAM_VOL_RE = re.compile(r"/device/param/([1-8])/value$")

# Mixer sends are rotary knobs in Bitwig's mixer, so they get the same
# dial face as device params instead of the vertical VU bar volume uses.
_SEND_RE = re.compile(r"/track/(selected|\d+)/send/[1-8]/volume$")


def knob_readout_text(em: Optional[EncoderMap],
                      state: Optional[FeedbackState]) -> str:
    """Moss's formatted string for the active range, else "".

    Volume/pan ranges show Moss's ``volumeStr`` (e.g. "-5.8 dB") instead
    of the raw 0-MAX number; both the selected-mirror and the numbered-
    track feedback forms are checked, since Moss sends either depending
    on when the value changed. Device-param ranges show their
    ``valueStr`` (e.g. "70.5 Hz"), or "--" when the slot does not exist
    on the current device page.
    """
    if em is None or state is None:
        return ""
    rng = em.current_range()
    addr = rng.osc_address if rng is not None else ""
    m = _PARAM_VOL_RE.match(addr or "")
    if m is not None:
        n = int(m.group(1))
        if state.param_exists.get(n, True) is False:
            return "--"
        text = state.strs.get(f"/device/param/{n}/valueStr") or ""
        # Moss's unknown-unit placeholder ("26 ?") adds nothing on the
        # pad - show the bare value. Detection uses the raw string.
        return re.sub(r"\s*\?$", "", text)
    if not (addr.endswith("/volume") or addr.endswith("/pan")):
        return ""
    # The numbered-track string is the live echo of our own sends; the
    # selected-mirror only refreshes on selection changes, so it is the
    # fallback, not the first choice.
    candidates = []
    if state.track_index and addr.startswith("/track/selected/"):
        candidates.append(
            f"/track/{state.track_index}"
            + addr[len("/track/selected"):] + "Str")
    candidates.append(addr + "Str")
    for cand in candidates:
        text = state.strs.get(cand)
        if text:
            return text
    return ""


def knob_label(em: Optional[EncoderMap],
               state: Optional[FeedbackState] = None) -> str:
    """The pad label for an encoder: the active range's label, replaced by
    Moss's real parameter name for device-param ranges when known."""
    if em is None:
        return ""
    rng = em.current_range()
    label = rng.label if rng is not None and rng.label else em.label
    addr = rng.osc_address if rng is not None else ""
    m = _PARAM_VOL_RE.match(addr or "")
    if m is not None and state is not None:
        name = state.param_names.get(int(m.group(1)), "")
        if name:
            return name
    return label


# Pitch/bipolar device params draw their dial centre-referenced (arc from
# 12 o'clock toward the pointer, like the pan meter). Moss reports no
# range metadata, so the match is on the parameter name it feeds us.
_CENTERED_WORDS = ("pitch", "tune", "detune", "bend")


def dial_centered(state: Optional[FeedbackState], n: int) -> bool:
    # Device-driven first: Moss's bipolar read-outs latch the slot.
    if state is not None and state.param_centered.get(n, False):
        return True
    name = (state.param_names.get(n, "") if state is not None else "")
    name = name.lower()
    return any(w in name for w in _CENTERED_WORDS)


# Human-readable hint for a sim knob's spec, shown under the pad label. The
# spec is modifier tokens joined by "_" with the action last, so format it
# generically: "ctrl_alt_wheel" -> "Ctrl + Alt + Wheel", "alt_arrows" ->
# "Alt + Up/Down".
_SIM_MOD_NAMES = {"ctrl": "Ctrl", "shift": "Shift", "alt": "Alt",
                  "win": "Win", "cmd": "Cmd"}


def _sim_hint(spec: str) -> str:
    tokens = [t for t in (spec or "").strip().lower().split("_") if t]
    if not tokens:
        return ""
    action, mods = tokens[-1], tokens[:-1]
    parts = [_SIM_MOD_NAMES.get(m, m.capitalize()) for m in mods]
    if action == "wheel":
        parts.append("Wheel")
    elif action == "arrows":
        parts.append("Up/Down")
    else:
        return spec
    return " + ".join(parts)


def knob_pad_face(em: Optional[EncoderMap],
                  state: Optional[FeedbackState] = None):
    """The secondary-display face for the pad above knob ``em``.

    Shows the active range's label + the live value / VU. Device-param
    knobs get the rotary-dial face (they are dial controls), greyed when
    the slot does not exist on the current device page and centre-
    referenced for pitch-like params. Sim-mode knobs show their function
    description + the shortcut they simulate. Tapping the pad still fires
    its button mapping (kept for now; the commands move to the main LCD
    row when the pages are reworked).
    """
    if em is None:
        return render_knob_face("", 0)
    if em.mode == "sim":
        return render_text_face(top=em.label, bottom=_sim_hint(em.sim),
                                size=TOUCH_KEY_SIZE)
    rng = em.current_range()
    addr = rng.osc_address if rng is not None else ""
    label = knob_label(em, state)
    text = knob_readout_text(em, state)
    m = _PARAM_VOL_RE.match(addr or "")
    if m is not None:
        n = int(m.group(1))
        dead = state is not None and state.param_exists.get(n, True) is False
        if state is not None and state.param_switches.get(n, False):
            # 2-state toggle (Moss valueStr "On"/"Off"): switch face.
            on = em.value > 63
            return render_switch_face(
                label=label, on=on, dim=dead,
                text="--" if dead else ("ON" if on else "OFF"))
        if state is not None and state.param_menus.get(n, False):
            # Menu selection (option-name valueStr, e.g. "Saw"): dropdown
            # face with the current option as the read-out.
            return render_menu_face(label=label,
                                    text="--" if dead else text, dim=dead)
        return render_dial_face(label=label, value=em.value, text=text,
                                dim=dead, centered=dial_centered(state, n))
    if _SEND_RE.match(addr or ""):
        # Mixer sends are rotary knobs in Bitwig's mixer: same dial face as
        # device params, not the vertical bar volume uses.
        return render_dial_face(label=label, value=em.value, text=text)
    return render_knob_face(label=label, value=em.value,
                            text=text, horizontal=addr.endswith("/pan"))


_ROLE_STATE = {
    "play": "playing", "rec": "recording", "loop": "looping",
    "overdub": "overdubbing", "click": "clicking",
    # channel strip of the deck's tracked track (Moss /track/{i}/... feedback)
    "mute": "track_mute", "solo": "track_solo",
    "arm": "track_recarm", "mon": "track_monitor",
    # cursor device: rim lit while the device is NOT bypassed
    "device": "device_enabled",
}

# Strips-page keys target the master (/master/... addresses): their rims
# light from the master attribute state, not the tracked track's.
_MASTER_ROLES = {"mute": "master_mute", "solo": "master_solo",
                 "arm": "master_recarm", "mon": "master_monitor"}


def button_face(bm: ButtonMap, key_num: int, state: Optional[FeedbackState] = None):
    """Render one button's face. Returns a PIL.Image."""
    size = TOUCH_KEY_SIZE if 1 <= key_num <= 4 else LCD_KEY_SIZE
    active = False
    if state is not None and bm.role:
        field = _ROLE_STATE.get(bm.role, "")
        if (bm.osc_address or "").startswith("/master/"):
            field = _MASTER_ROLES.get(bm.role, field)
        active = bool(getattr(state, field, False))
    if bm.role == "deviceinfo":
        # Indicator key: the cursor device name over the current
        # device-param page name.
        return render_text_face(
            state.device_name if state is not None else "",
            state.device_page_name if state is not None else "",
            size=size)
    if bm.tile and key_num >= 5:  # tiles live on the LCD grid only
        tile = load_tiles(LCD_KEY_SIZE[0]).get(bm.tile)
        if tile is not None:
            return render_icon_key(bm.label, tile, size=size, active=active)
    if bm.mode == "none":
        # Unassigned slot: a plain black "off" face.
        return render_key("", size=size, bg=BITWIG_BLACK, active=False)
    return render_key(bm.label, size=size, bg=bm.color, icon=bm.icon,
                      active=active)


def _spectrum_slices(keys: List[int], total: int = 16) -> dict:
    """Split ``total`` bands across the page's spectrum pads, in order:
    the first pads take the extra bands (3 pads -> 6/5/5)."""
    ks = sorted(keys)
    if not ks:
        return {}
    base, rem = divmod(total, len(ks))
    out = {}
    pos = 0
    for i, k in enumerate(ks):
        cnt = base + (1 if i < rem else 0)
        out[k] = (pos, pos + cnt)
        pos += cnt
    return out


# Strips-page VU decay: Moss pushes /track/{n}/vu only while a track is
# hot, so a bar must fall on its own once the pushes stop. Hold the last
# value briefly (pushes arrive in bursts), then walk to zero.
_VU_GRACE = 0.15
_VU_FALL = 0.55


def vu_display_level(level: float, ts: float, now: float) -> float:
    """Decayed VU level: full during the burst grace, linear fall after."""
    age = now - ts
    if age <= _VU_GRACE:
        return level
    return level * max(0.0, 1.0 - (age - _VU_GRACE) / _VU_FALL)


def _strip_pad_data(config: AppConfig, state: Optional[FeedbackState],
                    key_num: int, now: float):
    """The two strips for one Strips-page pad + the knob-driven member.

    Pad k shows tracks 2k-1 / 2k; the pad's knob drives whichever member
    its range index points at. ``volume`` feeds the needle triangle:
    the knob-driven strip shows the live knob position (so turning is
    visible), the other shows the track's last known fader value from
    Moss (None until it arrives -> no needle). Everything degrades
    gracefully: no VU stamp -> dark bar, no name push -> "Track n", no
    colour push -> the palette fallback, no exists push -> the track is
    assumed to exist.
    """
    if state is None:
        return [], 0
    em = config.encoders.get(f"knob_{key_num}")
    active = em.range_index if em is not None else 0
    active_track = 2 * key_num - 1 + active
    top = max(1, config.osc_max_value - 1)
    strips = []
    for n in (2 * key_num - 1, 2 * key_num):
        vu = vu_display_level(state.track_vu.get(n, 0.0),
                              state.track_vu_ts.get(n, now), now)
        if n == active_track:
            # Live knob position: the needle tracks the turn immediately.
            volume = (em.value / 127.0) if em is not None else None
        else:
            raw = state.track_vols.get(n)
            volume = (raw / top) if raw is not None else None
        strips.append({
            "track": n,
            "name": state.track_names.get(n) or f"Track {n}",
            # Moss publishes one combined VU value per track (probed:
            # no L/R split over OSC), so every bar is the track level.
            "levels": [vu],
            "volume": volume,
            "color": state.track_colors.get(n),
            "muted": state.track_attrs.get((n, "mute"), False),
            "exists": state.track_exists.get(n, True),
        })
    return strips, active


def key_face(config: AppConfig, key_id: str,
             state: Optional[FeedbackState] = None, spectrum=None):
    """Render any key: pads (1-4) show their knob's VU readout - or the
    1980s LED spectrum meter on a page's spectrum-zone pads - and the
    rest show their button mapping."""
    try:
        key_num = int(key_id.split("_")[1])
    except (IndexError, ValueError):
        return None
    if 1 <= key_num <= 4:
        if key_num in config.page.track_strip_keys:
            strips, active = _strip_pad_data(config, state, key_num,
                                             time.monotonic())
            return round_corners(render_track_strips_face(strips, active))
        sk = config.page.spectrum_keys
        if key_num in sk:
            if spectrum is None:
                return round_corners(render_plain(size=TOUCH_KEY_SIZE))
            lo, hi = _spectrum_slices(sk).get(key_num, (0, 0))
            return round_corners(render_spectrum_face(
                spectrum.levels[lo:hi], spectrum.peaks[lo:hi]))
        return round_corners(
            knob_pad_face(config.encoders.get(f"knob_{key_num}"), state))
    bm = config.buttons.get(key_id)
    if bm is None:
        return None
    if bm.mode in ("page_prev", "page_next"):
        # The Deck keys double as the page indicator: their label shows the
        # page that is live, so the N4 always says where you are. The config
        # label (and thus tile lookup + page modes) is untouched.
        bm = replace(bm, label=config.page.name)
    elif state is not None and bm.role == "bank_prev":
        # Strips bank keys: the labels are the live track ranges from
        # Moss's position pushes (current block on the left key, the
        # next block on the right) — the config label is just the
        # pre-feedback default.
        bm = replace(bm, label=state.bank_range[0])
    elif state is not None and bm.role == "bank_next":
        bm = replace(bm, label=state.bank_range[1])
    return round_corners(button_face(bm, key_num, state))


class DisplayController:
    """Pushes rendered faces to the physical device."""

    def __init__(self, device: _BaseDevice, config: AppConfig, spectrum=None):
        self.device = device
        self.config = config
        # Optional SpectrumEngine: the page's spectrum-zone pads draw its
        # LED meters instead of the knob read-outs.
        self.spectrum = spectrum
        self._pad_sigs: dict = {}

    def render_all(self, state: Optional[FeedbackState] = None) -> None:
        self._pad_sigs = {}  # page/key changes: every pad must be re-pushed
        for key_id in self.config.buttons:
            try:
                key_num = int(key_id.split("_")[1])
            except (IndexError, ValueError):
                continue
            image = key_face(self.config, key_id, state,
                             spectrum=self.spectrum)
            if image is None:
                continue
            try:
                self.device.set_key_image(key_num, image)
            except Exception as exc:  # pragma: no cover - hardware dependent
                print(f"[display] key {key_num} image failed: {exc}", flush=True)
        try:
            self.device.refresh()
        except Exception:
            pass

    def render_key(self, key_id: str, state: Optional[FeedbackState] = None):
        """Render a single key (used for previews)."""
        return key_face(self.config, key_id, state, spectrum=self.spectrum)

    def render_pads(self, state: Optional[FeedbackState] = None) -> None:
        """Re-push only the secondary faces whose content changed.

        Knob rotation changes ``em.value`` on every detent; pushing all four
        pads per flush saturates the deck's USB link. Per-pad dirty checks
        keep it to the one pad that actually moved.
        """
        changed = False
        slices = _spectrum_slices(self.config.page.spectrum_keys)
        strip_keys = set(self.config.page.track_strip_keys)
        for knob in (1, 2, 3, 4):
            if knob in strip_keys:
                # Strips pad: two VU-style track strips, dirty-checked on
                # quantised (decayed) levels + names + colours so a steady
                # mix never floods the USB link.
                strips, active = _strip_pad_data(self.config, state, knob,
                                                 time.monotonic())
                sig = ("strips",
                       tuple(tuple(round(v * 24) for v in s["levels"])
                             for s in strips),
                       tuple(None if s["volume"] is None
                             else round(s["volume"] * 64)
                             for s in strips),
                       tuple(s["name"] for s in strips),
                       tuple(s["color"] for s in strips),
                       tuple(s["muted"] for s in strips),
                       tuple(s["exists"] for s in strips),
                       active)
                if self._pad_sigs.get(knob) == sig:
                    continue
                self._pad_sigs[knob] = sig
                image = render_track_strips_face(strips, active)
                try:
                    self.device.set_key_image(knob, image)
                    changed = True
                except Exception as exc:  # pragma: no cover - hardware
                    print(f"[display] pad {knob} image failed: {exc}",
                          flush=True)
                continue
            if knob in slices:
                # Spectrum-zone pad: the 1980s LED meter, dirty-checked on
                # quantised levels so steady audio never floods the USB.
                if self.spectrum is None:
                    continue
                lo, hi = slices[knob]
                levels = self.spectrum.levels[lo:hi]
                peaks = self.spectrum.peaks[lo:hi]
                sig = ("spec", tuple(round(v * 32) for v in levels))
                if self._pad_sigs.get(knob) == sig:
                    continue
                self._pad_sigs[knob] = sig
                image = render_spectrum_face(levels, peaks)
                try:
                    self.device.set_key_image(knob, image)
                    changed = True
                except Exception as exc:  # pragma: no cover - hardware
                    print(f"[display] pad {knob} image failed: {exc}",
                          flush=True)
                continue
            em = self.config.encoders.get(f"knob_{knob}")
            if em is None:
                continue
            label = knob_label(em, state)
            text = knob_readout_text(em, state)
            sig = (label, em.mode, em.value, text)
            if self._pad_sigs.get(knob) == sig:
                continue
            self._pad_sigs[knob] = sig
            image = knob_pad_face(em, state)
            try:
                self.device.set_key_image(knob, image)
                changed = True
            except Exception as exc:  # pragma: no cover - hardware dependent
                print(f"[display] pad {knob} image failed: {exc}", flush=True)
        if changed:
            try:
                self.device.refresh()
            except Exception:
                pass

    def render_device_info(
            self, state: Optional[FeedbackState] = None) -> None:
        """Re-push the Indicator key(s) when the device/page names change.

        The names come from Moss feedback (/device/name and
        /device/page/selected/name); without this the indicator would
        only refresh on the next full redraw (page/transport change).
        """
        changed = False
        for key_id, bm in self.config.buttons.items():
            if getattr(bm, "role", "") != "deviceinfo":
                continue
            try:
                key_num = int(key_id.split("_")[1])
            except (IndexError, ValueError):
                continue
            image = key_face(self.config, key_id, state)
            if image is None:
                continue
            try:
                self.device.set_key_image(key_num, image)
                changed = True
            except Exception as exc:  # pragma: no cover - hardware dependent
                print(f"[display] key {key_num} image failed: {exc}",
                      flush=True)
        if changed:
            try:
                self.device.refresh()
            except Exception:
                pass