"""Render StreamDock LCD key artwork with Pillow.

Produces plain :class:`PIL.Image` objects so they can be (a) encoded and pushed
to the device via the StreamDock SDK and (b) converted to QImages for the UI
preview. This module deliberately has no PySide6 dependency.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

# Native key canvas sizes for the StreamDock N4.
LCD_KEY_SIZE = (112, 112)     # the 2x5 LCD grid keys (KEY_5..KEY_14)
TOUCH_KEY_SIZE = (176, 112)   # the four touch-strip soft keys (KEY_1..KEY_4)

# Bitwig theme: black key faces with orange labels/graphics; "lit" keys
# (active feedback) keep the black face and add an orange rim plus an
# orange icon silhouette. Bitwig's brand orange is #FF610C.
BITWIG_ORANGE = "#FF610C"
BITWIG_BLACK = "#000000"
# Neon green sampled from the iconset's navigation chevrons (Deck ◀/▶):
# the indicator's device name matches it.
BITWIG_GREEN = "#18E460"

# DAW transport glyphs drawn as vector shapes above the key label.
ICON_COLORS = {
    "play": "#22C55E",     # green triangle
    "stop": "#FFFFFF",     # white square
    "record": "#EF4444",   # red circle
}
ICON_OUTLINE = "#1a1a1a"  # thin dark rim so glyphs pop on orange

# Navigation arrows drawn in the label colour (fg) rather than a fixed hue,
# so they stay legible on both the orange face and a lit (inverted) face.
NEUTRAL_ICONS = ("left", "right", "up", "down")

# Unicode triangles used in navigation labels ("Track ◀", "Preset ▶", ...).
# Configs mix the "triangle" (U+25C0/U+25B6) and "pointer" (U+25C4/U+25B8)
# variants; the label font has glyphs for none of them, so all are drawn as
# vector arrows instead of tofu boxes.
LEFT_ARROW_CHARS = ("\u25c0", "\u25c4")   # ◀
RIGHT_ARROW_CHARS = ("\u25b6", "\u25b8")  # ▶
UP_ARROW_CHARS = ("\u25b2", "\u25b3")     # ▲
DOWN_ARROW_CHARS = ("\u25bc", "\u25bd")   # ▼

_FONT_CANDIDATES = [
    "segoeui.ttf", "arial.ttf", "calibri.ttf", "tahoma.ttf", "verdana.ttf",
]
_FONT_BOLD_CANDIDATES = [
    "segoeuib.ttf", "arialbd.ttf", "calibrib.ttf", "tahomab.ttf", "verdanab.ttf",
]
_font_cache: dict = {}


def _get_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    key = (size, bold)
    if key in _font_cache:
        return _font_cache[key]
    font: Optional[ImageFont.ImageFont] = None
    for name in (_FONT_BOLD_CANDIDATES if bold else _FONT_CANDIDATES):
        try:
            font = ImageFont.truetype(name, size)
            break
        except OSError:
            continue
    if font is None:
        try:
            font = ImageFont.load_default(size)
        except TypeError:  # older Pillow
            font = ImageFont.load_default()
    _font_cache[key] = font
    return font


def _text_size(draw: ImageDraw.ImageDraw, text: str, font) -> Tuple[int, int]:
    try:
        bbox = draw.textbbox((0, 0), text, font=font)
        return bbox[2] - bbox[0], bbox[3] - bbox[1]
    except Exception:  # pragma: no cover - very old Pillow
        return draw.textsize(text, font=font)


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> List[str]:
    if not text:
        return []
    lines: List[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            w, _ = _text_size(draw, candidate, font)
            if w <= max_width or not current:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


def _draw_icon(draw: ImageDraw.ImageDraw, icon: str,
               cx: float, cy: float, s: float, color: str) -> None:
    """Draw a DAW transport / navigation glyph centred at (cx, cy) in side s."""
    h = s * 0.45
    if icon == "play":
        draw.polygon([(cx - h, cy - h), (cx - h, cy + h), (cx + h, cy)],
                     fill=color, outline=ICON_OUTLINE, width=2)
    elif icon == "stop":
        draw.rectangle([cx - h, cy - h, cx + h, cy + h],
                       fill=color, outline=ICON_OUTLINE, width=2)
    elif icon == "record":
        draw.ellipse([cx - h, cy - h, cx + h, cy + h],
                     fill=color, outline=ICON_OUTLINE, width=2)
    elif icon == "left":
        draw.polygon([(cx + h, cy - h), (cx + h, cy + h), (cx - h, cy)],
                     fill=color, outline=ICON_OUTLINE, width=2)
    elif icon == "right":
        draw.polygon([(cx - h, cy - h), (cx - h, cy + h), (cx + h, cy)],
                     fill=color, outline=ICON_OUTLINE, width=2)
    elif icon == "up":
        draw.polygon([(cx - h, cy + h), (cx + h, cy + h), (cx, cy - h)],
                     fill=color, outline=ICON_OUTLINE, width=2)
    elif icon == "down":
        draw.polygon([(cx - h, cy - h), (cx + h, cy - h), (cx, cy + h)],
                     fill=color, outline=ICON_OUTLINE, width=2)


FACE_RADIUS = 16  # rounded corners on the key faces, like the hardware


def round_corners(img, radius: int = FACE_RADIUS):
    """RGBA copy of ``img`` with rounded (alpha-masked) corners.

    The app shows the chassis through the corners; on the hardware the
    device layer flattens the alpha to black, invisible on the black
    faces."""
    out = img.convert("RGBA")
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, img.width - 1, img.height - 1], radius, fill=255)
    out.putalpha(mask)
    return out


def _luma(hex_color: str) -> float:
    """Perceived luminance (0-255) of a #rrggbb colour."""
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.299 * r + 0.587 * g + 0.114 * b


def render_key(
    label: str = "",
    *,
    size: Tuple[int, int] = LCD_KEY_SIZE,
    bg: str = BITWIG_BLACK,
    fg: Optional[str] = None,
    sublabel: str = "",
    sublabel_color: str = "#4a2a10",
    icon: str = "",
    active: bool = False,
    font_scale: float = 0.28,
) -> Image.Image:
    """Render a single key face.

    ``label`` is the primary (optionally multi-line) text, ``sublabel`` a
    smaller line beneath it (used for live values / state). Faces are black
    with orange text; when ``active`` is True the key adds an orange rim so
    it reads as "lit". ``fg=None`` (the default) auto-contrasts the label
    against the background, so a dark face always gets orange text and can
    never render black-on-black. The font is shrunk as needed so the text
    always fits inside the key.
    """
    # Navigation labels use the Unicode triangles ◀ / ▶ / ▲ / ▼ ("Track ◀",
    # "Preset ▶", "Bank ▲", ...). The label font has no glyphs for those code
    # points, so they would render as tofu boxes — draw them as vector arrows
    # instead and keep the (arrow-free) text as the label.
    if any(c in label for c in LEFT_ARROW_CHARS):
        icon = icon or "left"
        for c in LEFT_ARROW_CHARS:
            label = label.replace(c, "")
        label = label.strip()
    if any(c in label for c in RIGHT_ARROW_CHARS):
        icon = icon or "right"
        for c in RIGHT_ARROW_CHARS:
            label = label.replace(c, "")
        label = label.strip()
    if any(c in label for c in UP_ARROW_CHARS):
        icon = icon or "up"
        for c in UP_ARROW_CHARS:
            label = label.replace(c, "")
        label = label.strip()
    if any(c in label for c in DOWN_ARROW_CHARS):
        icon = icon or "down"
        for c in DOWN_ARROW_CHARS:
            label = label.replace(c, "")
        label = label.strip()

    if active:
        # Lit state on the black theme: orange text plus an orange rim.
        fg = BITWIG_ORANGE
        sublabel_color = "#ffd0a8"
    elif fg is None:
        dark_bg = _luma(bg) < 128
        fg = BITWIG_ORANGE if dark_bg else BITWIG_BLACK
        if dark_bg:
            sublabel_color = "#b8b8c4"

    img = Image.new("RGB", size, bg)
    draw = ImageDraw.Draw(img)

    margin = 8
    max_width = size[0] - margin * 2
    max_height = size[1] - margin * 2
    sub_font = _get_font(max(10, int(size[1] * 0.16)))
    sub_lines = _wrap_text(draw, sublabel, sub_font, max_width) if sublabel else []
    # Line boxes use font metrics (ascent + descent), not ink bboxes: Pillow
    # draws text from the ascender line, so ink bboxes under-measure the box.
    sub_asc, sub_desc = sub_font.getmetrics()
    sub_line_h = sub_asc + sub_desc + 2
    sub_h = sub_line_h * len(sub_lines)

    has_icon = icon in ICON_COLORS or icon in NEUTRAL_ICONS
    icon_h = int(size[1] * 0.40) if has_icon else 0
    icon_gap = 6 if has_icon and (label or sub_lines) else 0

    # Shrink the font until every wrapped line fits the key (width + height).
    font_size = max(11, int(size[1] * font_scale))
    font = _get_font(font_size, bold=True)
    lines: List[str] = []
    while font_size > 9:
        lines = _wrap_text(draw, label, font, max_width)
        widest = max((_text_size(draw, ln, font)[0] for ln in lines),
                     default=0)
        asc, desc = font.getmetrics()
        line_h = asc + desc + 2
        total_h = (icon_h + icon_gap + line_h * len(lines)
                   + (4 + sub_h if sub_lines else 0))
        if widest <= max_width and total_h <= max_height:
            break
        font_size -= 1
        font = _get_font(font_size, bold=True)

    asc, desc = font.getmetrics()
    line_h = asc + desc + 2
    total_h = (icon_h + icon_gap + line_h * len(lines)
               + (4 + sub_h if sub_lines else 0))
    y = (size[1] - total_h) // 2

    if has_icon:
        s = min(icon_h, size[0] * 0.6)
        color = fg if icon in NEUTRAL_ICONS else ICON_COLORS[icon]
        _draw_icon(draw, icon, size[0] / 2, y + icon_h / 2, s, color)
        y += icon_h + icon_gap

    for line in lines:
        w, _ = _text_size(draw, line, font)
        draw.text(((size[0] - w) // 2, y), line, font=font, fill=fg)
        y += line_h

    if sub_lines:
        y += 4
        for line in sub_lines:
            w, _ = _text_size(draw, line, sub_font)
            draw.text(((size[0] - w) // 2, y), line, font=sub_font,
                      fill=sublabel_color)
            y += sub_line_h

    if active:
        draw.rectangle([1, 1, size[0] - 2, size[1] - 2],
                       outline=BITWIG_ORANGE, width=3)

    return img


def render_knob_face(label: str = "", value: int = 0, max_value: int = 127,
                     size: Tuple[int, int] = TOUCH_KEY_SIZE,
                     text: str = "", horizontal: bool = False) -> Image.Image:
    """Knob feedback face for a secondary (touch-pad) display.

    Shows the active control range's ``label`` on top, a VU bar and the live
    read-out — the pad sits above its encoder, so it doubles as that knob's
    readout. Unipolar controls (volume) get a vertical bar filling bottom-up;
    ``horizontal=True`` (pan) gets a centre-referenced meter whose fill grows
    left/right from the middle, with the read-out underneath.
    """
    img = Image.new("RGB", size, BITWIG_BLACK)
    draw = ImageDraw.Draw(img)
    w, h = size
    fg = BITWIG_ORANGE

    # Range label on top (auto-shrinks to fit).
    if label:
        font_size = max(12, int(h * 0.17))
        while font_size > 10:
            font = _get_font(font_size, bold=True)
            if _text_size(draw, label, font)[0] <= w - 16:
                break
            font_size -= 1
        tw, th = _text_size(draw, label, font)
        draw.text(((w - tw) // 2, 4), label, font=font, fill=fg)
        line_y = 8 + th
    else:
        line_y = 12

    # (The old horizontal peak/limit line was removed: it was positioned
    # from the ink bbox while Pillow draws from the ascender line, so it
    # landed across the label's descenders.)

    frac = 0.0 if max_value <= 0 else max(0.0, min(1.0, value / max_value))
    display_text = text if text else str(int(value))

    if horizontal:
        # Bipolar meter (pan): centre tick with the fill growing from the
        # centre toward the active side; the read-out sits under the bar.
        mx0, mx1 = 10, w - 10
        my0 = line_y + 8
        my1 = my0 + int(h * 0.24)
        cx = (mx0 + mx1) // 2
        draw.rectangle([mx0, my0, mx1, my1], outline=fg, width=2)
        draw.rectangle([cx - 1, my0, cx + 1, my1], fill=fg)
        # Normalise the deviation to [-1, 1] so a full deflection actually
        # reaches the bar's end (off spans only +-0.5 before scaling).
        off = (frac - 0.5) * 2.0
        iy0, iy1 = my0 + 3, my1 - 3
        if off > 0:
            draw.rectangle([cx, iy0, cx + int((mx1 - cx - 3) * off), iy1],
                           fill=fg)
        elif off < 0:
            draw.rectangle([cx - int((cx - mx0 - 3) * -off), iy0, cx, iy1],
                           fill=fg)
        ry0, ry1 = my1 + 6, h - 4
        font_size = max(12, int(h * 0.30))
        font = _get_font(font_size, bold=True)
        while font_size > 10 and \
                _text_size(draw, display_text, font)[0] > w - 20:
            font_size -= 1
            font = _get_font(font_size, bold=True)
        tw, th = _text_size(draw, display_text, font)
        draw.text(((w - tw) // 2, ry0 + (ry1 - ry0 - th) // 2),
                  display_text, font=font, fill=fg)
        return img

    # Vertical VU bar on the left, filling bottom-up by value.
    bar_x0, bar_x1 = 12, 44
    bar_top, bar_bottom = line_y + 10, h - 10
    fill_top = int(bar_bottom - (bar_bottom - bar_top) * frac)
    draw.rectangle([bar_x0, bar_top, bar_x1, bar_bottom], outline=fg, width=2)
    if fill_top < bar_bottom - 2:
        draw.rectangle([bar_x0 + 2, fill_top, bar_x1 - 2, bar_bottom - 2],
                       fill=fg)

    # Big live value in the remaining space — or Moss's formatted string
    # (e.g. "-5.8 dB") when one is supplied, shrunk to fit.
    rx0, rx1 = bar_x1 + 10, w - 10
    font_size = max(12, int(h * 0.38))
    font = _get_font(font_size, bold=True)
    while font_size > 10 and \
            _text_size(draw, display_text, font)[0] > rx1 - rx0:
        font_size -= 1
        font = _get_font(font_size, bold=True)
    tw, th = _text_size(draw, display_text, font)
    draw.text((rx0 + (rx1 - rx0 - tw) // 2,
               bar_top + (bar_bottom - bar_top - th) // 2),
              display_text, font=font, fill=fg)
    return img


# 1980s LED-column meter palette, low -> high: green, yellow, orange, red.
# The zone split is a fraction of the column height; each band draws its
# segments in the colour of their position, lit when below the level and
# dim (the "unlit LED" shade) above it - so the scale always reads.
# Split over 12 segments: green 5 / yellow 2 / orange 2 / red 3. The red
# is a pure, bright red (not a soft coral) and starts a segment earlier -
# at pad size a muted red blends into the brand orange.
_LED_ZONES = (
    (0.45, (24, 228, 96)),     # green  (#18E460, Bitwig neon)
    (0.62, (255, 214, 10)),    # yellow
    (0.78, (255, 97, 12)),     # orange (#FF610C, Bitwig brand)
    (1.01, (255, 32, 32)),     # red - pure + bright, clearly apart
)
_LED_SEGMENTS = 12             # segments per column
_LED_DIM = 0.16                # unlit segment brightness


def _led_color(frac: float) -> Tuple[int, int, int]:
    for limit, rgb in _LED_ZONES:
        if frac < limit:
            return rgb
    return _LED_ZONES[-1][1]


def render_spectrum_face(levels: List[float],
                         peaks: Optional[List[float]] = None,
                         size: Tuple[int, int] = TOUCH_KEY_SIZE) -> Image.Image:
    """1980s LED-column spectrum face for one strip pad (the eye candy).

    Each band is a column of discrete LED segments filling bottom-up:
    green at the bottom, yellow, orange and red at the top. Segments above
    the level glow dim (the unlit-LED shade), so the meter scale always
    reads. ``peaks`` adds a thin white peak-hold tick.
    """
    img = Image.new("RGB", size, BITWIG_BLACK)
    draw = ImageDraw.Draw(img)
    w, h = size
    n = len(levels)
    if n <= 0:
        return img
    margin = 12
    gap = 5
    slot = (w - 2 * margin) / n
    bar_w = max(8, int(slot) - gap)
    top, bottom = 8, h - 8
    seg_h = (bottom - top) / _LED_SEGMENTS
    seg_px = max(3, int(seg_h) - 2)     # 2 px black gap between segments
    for i, lvl in enumerate(levels):
        x0 = margin + int(i * slot)
        x1 = x0 + bar_w
        lit = int(round(max(0.0, min(1.0, float(lvl))) * _LED_SEGMENTS))
        for s in range(_LED_SEGMENTS):   # s = 0 is the bottom segment
            r, g, b = _led_color((s + 0.5) / _LED_SEGMENTS)
            if s < lit:
                fill = (r, g, b)
            else:
                fill = (int(r * _LED_DIM), int(g * _LED_DIM), int(b * _LED_DIM))
            y1 = bottom - int(s * seg_h)
            y0 = y1 - seg_px
            draw.rectangle([x0, y0, x1, y1], fill=fill)
        if peaks is not None and i < len(peaks):
            p = max(0.0, min(1.0, float(peaks[i])))
            ps = int(round(p * _LED_SEGMENTS)) - 1   # peak segment index
            if 0 <= ps < _LED_SEGMENTS:
                py = bottom - int(ps * seg_h) - seg_px - 2
                py = max(top, min(bottom - 2, py))
                draw.rectangle([x0, py, x1, py + 1], fill=(255, 255, 255))
    return img


# Strips page: two track strips per pad, drawn in the classic VU style:
# a tick ruler, a vertical gradient bar (the track's VU level), a
# coloured name chip at the bottom (Bitwig's track colour when Moss has
# pushed it, else a palette cycle), a WHITE SELECTION DOT on the chip of
# the track the pad's knob drives, and a white TRIANGLE NEEDLE at the
# left whose height is the track's volume — it moves live while the knob
# turns, so rotation is visible on the pad.
_VU_GRADIENT = (
    (0.00, (24, 228, 96)),     # green (bottom)
    (0.50, (170, 226, 40)),    # yellow-green
    (0.72, (255, 214, 10)),    # yellow
    (0.88, (255, 140, 20)),    # orange
    (1.00, (255, 32, 32)),     # red (top)
)
_STRIP_CHIP_H = 16
_STRIP_DIM = 0.45          # muted-track shade multiplier
# Fallback chip palette when Moss hasn't pushed a track colour yet.
_STRIP_PALETTE = (
    (255, 107, 107), (255, 159, 67), (255, 205, 80), (72, 201, 176),
    (116, 185, 255), (162, 155, 254), (232, 121, 249), (52, 172, 224),
)


def _vu_gradient_color(frac: float) -> Tuple[int, int, int]:
    """Interpolated VU-bar colour at ``frac`` (0 = bottom, 1 = top)."""
    frac = max(0.0, min(1.0, frac))
    for i in range(len(_VU_GRADIENT) - 1):
        f0, c0 = _VU_GRADIENT[i]
        f1, c1 = _VU_GRADIENT[i + 1]
        if frac <= f1:
            t = (frac - f0) / (f1 - f0) if f1 > f0 else 0.0
            return tuple(int(a + (b - a) * t) for a, b in zip(c0, c1))
    return _VU_GRADIENT[-1][1]


def render_track_strips_face(strips: List[dict], active: int = 0,
                             size: Tuple[int, int] = TOUCH_KEY_SIZE
                             ) -> Image.Image:
    """Two VU-style track strips side by side on one Strips-page pad.

    ``strips``: list of up to two dicts with keys ``name`` (str),
    ``levels`` (list of 0..1 VU, already decayed), ``volume`` (0..1 fader
    position for the needle, None = unknown -> no needle), ``color``
    (rgb tuple or None), ``muted`` (bool), ``exists`` (bool).
    ``active``: which strip's track the pad's knob drives (0/1) — its
    chip carries the white selection dot. The triangle needle's height
    is the track's volume on every strip.
    """
    img = Image.new("RGB", size, (28, 28, 30))
    draw = ImageDraw.Draw(img)
    w, h = size
    half_w = (w - 4) // 2                  # 2 px gutter between strips
    font = _get_font(11)
    bar_top, chip_top = 4, h - _STRIP_CHIP_H - 3
    bar_h = chip_top - 2 - bar_top
    for i in range(2):
        st = strips[i] if i < len(strips) else {}
        sx = 2 + i * (half_w + 2)          # strip's left edge
        exists = bool(st.get("exists", True))
        muted = bool(st.get("muted", False))
        shade = _STRIP_DIM if muted else 1.0
        levels = [max(0.0, min(1.0, float(v)))
                  for v in (st.get("levels") or [0.0])]
        n_bars = min(2, max(1, len(levels)))
        # --- geometry: needle | ruler | bars ---
        needle_x = sx + 3
        ruler_x = sx + 13
        bar_area_x = sx + 22
        bar_area_w = half_w - 22 - 3
        gap = 3
        bar_w = min(34, (bar_area_w - (n_bars - 1) * gap) // n_bars)
        group_w = n_bars * bar_w + (n_bars - 1) * gap
        bars_x = bar_area_x + (bar_area_w - group_w) // 2
        # --- tick ruler ---
        tick_col = (200, 200, 205)
        y = bar_top
        major = 0
        while y <= bar_top + bar_h:
            long = (major % 4 == 0)
            tw = 5 if long else 3
            tc = tuple(int(c * shade) for c in tick_col)
            draw.rectangle([ruler_x, y, ruler_x + tw, y + 1], fill=tc)
            y += 4
            major += 1
        # --- volume needle: white triangle at the fader height ---
        vol = st.get("volume")
        if vol is not None:
            vol = max(0.0, min(1.0, float(vol)))
            ny = int(round(chip_top - 2 - vol * bar_h))
            ny = max(bar_top + 4, min(chip_top - 6, ny))
            draw.polygon([(needle_x, ny - 4), (needle_x, ny + 4),
                          (needle_x + 7, ny)],
                         fill=(255, 255, 255))
        # --- gradient bars, filled bottom-up ---
        for b in range(n_bars):
            bx = bars_x + b * (bar_w + gap)
            lvl = levels[b] if b < len(levels) else 0.0
            fill_h = int(round(lvl * bar_h))
            for row in range(fill_h):
                frac = row / max(1, bar_h - 1)
                r, g, bl = _vu_gradient_color(frac)
                y1 = chip_top - 2 - row
                draw.rectangle([bx, y1, bx + bar_w - 1, y1],
                               fill=(int(r * shade), int(g * shade),
                                     int(bl * shade)))
        # --- name chip + selection dot ---
        color = st.get("color")
        if not color:
            # Stable per-track fallback: track 1 -> palette[0], etc.
            n_track = int(st.get("track") or 1)
            color = _STRIP_PALETTE[(n_track - 1) % len(_STRIP_PALETTE)]
        if not exists:
            color = (70, 70, 76)
        chip = tuple(int(c * shade) for c in color)
        draw.rounded_rectangle([sx, chip_top, sx + half_w - 1,
                                chip_top + _STRIP_CHIP_H],
                               radius=4, fill=chip)
        name = "—" if not exists else str(st.get("name") or "")
        dot_x = sx + 8
        chip_mid = chip_top + _STRIP_CHIP_H // 2
        if i == active:
            # The knob-driven track: white selection dot on the chip.
            draw.ellipse([dot_x - 3, chip_mid - 3, dot_x + 3, chip_mid + 3],
                         fill=(255, 255, 255))
        if name:
            while (name and draw.textlength(name, font=font)
                   > half_w - 20):
                name = name[:-2] + "…" if len(name) > 2 else ""
            if name:
                draw.text((sx + half_w // 2 + 3, chip_mid),
                          name, font=font, fill=(16, 16, 20),
                          anchor="mm")
    return img


def render_dial_face(label: str = "", value: int = 0, max_value: int = 127,
                     text: str = "", size: Tuple[int, int] = TOUCH_KEY_SIZE,
                     dim: bool = False, centered: bool = False) -> Image.Image:
    """Rotary-dial face for device-parameter knobs.

    Mirrors the N4's physical knob: a circular dial whose pointer sits at
    the live position (270-degree sweep, min bottom-left / max bottom-
    right), the parameter name on top and Moss's formatted read-out
    ("70.5 Hz") beside it. ``dim`` greys the whole face for slots that do
    not exist on the current device page. ``centered`` (bipolar controls
    like pitch/detune) anchors the progress arc at 12 o'clock and grows it
    toward the pointer, so nothing draws at centre - the arc fills to the
    right above centre and to the left below it, like the pan meter.
    """
    img = Image.new("RGB", size, BITWIG_BLACK)
    draw = ImageDraw.Draw(img)
    w, h = size
    fg = "#6e6e6e" if dim else BITWIG_ORANGE
    ring = "#333333" if dim else "#4a2a10"

    # Parameter name on top (auto-shrinks to fit), like render_knob_face.
    line_y = 12
    if label:
        font_size = max(12, int(h * 0.17))
        while font_size > 10:
            font = _get_font(font_size, bold=True)
            if _text_size(draw, label, font)[0] <= w - 16:
                break
            font_size -= 1
        tw, th = _text_size(draw, label, font)
        draw.text(((w - tw) // 2, 4), label, font=font, fill=fg)
        line_y = 8 + th

    # Dial: left side under the label, pointer + progress arc on a ring.
    r = min(28, (h - line_y - 12) // 2)
    cx = 12 + r
    cy = line_y + 6 + r
    a0, sweep = 135.0, 270.0   # PIL degrees: 0 = 3 o'clock, clockwise
    frac = 0.0 if max_value <= 0 else max(0.0, min(1.0, value / max_value))
    box = [cx - r, cy - r, cx + r, cy + r]
    draw.arc(box, a0, a0 + sweep, fill=ring, width=3)
    deg = a0 + sweep * frac
    if centered:
        # Centre-referenced (bipolar, e.g. pitch/detune): the arc grows
        # from 12 o'clock toward the pointer - nothing at centre, right
        # side above centre, left side below it.
        mid = a0 + sweep / 2.0
        if deg > mid:
            draw.arc(box, mid, deg, fill=fg, width=3)
        elif deg < mid:
            draw.arc(box, deg, mid, fill=fg, width=3)
    elif frac > 0.0:
        draw.arc(box, a0, deg, fill=fg, width=3)
    ang = math.radians(deg)
    cos_a, sin_a = math.cos(ang), math.sin(ang)
    draw.line([(cx + 7 * cos_a, cy + 7 * sin_a),
               (cx + (r - 4) * cos_a, cy + (r - 4) * sin_a)],
              fill=fg, width=3)
    draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=fg)

    # Read-out beside the dial (formatted string when available).
    display_text = text if text else str(int(value))
    rx0, rx1 = cx + r + 10, w - 10
    ry0, ry1 = cy - r, cy + r
    font_size = max(12, int(h * 0.24))
    font = _get_font(font_size, bold=True)
    while font_size > 10 and \
            _text_size(draw, display_text, font)[0] > rx1 - rx0:
        font_size -= 1
        font = _get_font(font_size, bold=True)
    if _text_size(draw, display_text, font)[0] > rx1 - rx0:
        # Very long read-out (enum names like "Band-pass (4-pole)"):
        # truncate to fit rather than overflow the pad.
        while display_text and _text_size(
                draw, display_text + "...", font)[0] > rx1 - rx0:
            display_text = display_text[:-1]
        display_text += "..."
    tw, th = _text_size(draw, display_text, font)
    draw.text((rx0 + (rx1 - rx0 - tw) // 2,
               ry0 + (ry1 - ry0 - th) // 2), display_text, font=font,
              fill=fg)
    return img


def render_switch_face(label: str = "", on: bool = False, text: str = "",
                       size: Tuple[int, int] = TOUCH_KEY_SIZE,
                       dim: bool = False) -> Image.Image:
    """Toggle-switch face for switch-type device params (Keytrack, Stereo).

    Same layout as the rotary dial - name on top, graphic on the left,
    read-out beside it - but the graphic is a 2-state slider: the knob
    sits at the Off (left) or On (right) end of a rounded track and is
    lit orange when On. ``dim`` greys a dead slot; ``text`` is the
    read-out ("ON" / "OFF" / "--").
    """
    img = Image.new("RGB", size, BITWIG_BLACK)
    draw = ImageDraw.Draw(img)
    w, h = size
    fg = "#6e6e6e" if dim else BITWIG_ORANGE
    track = "#333333" if dim else "#4a2a10"

    # Parameter name on top (auto-shrinks to fit), like the other faces.
    line_y = 12
    if label:
        font_size = max(12, int(h * 0.17))
        while font_size > 10:
            font = _get_font(font_size, bold=True)
            if _text_size(draw, label, font)[0] <= w - 16:
                break
            font_size -= 1
        tw, th = _text_size(draw, label, font)
        draw.text(((w - tw) // 2, 4), label, font=font, fill=fg)
        line_y = 8 + th

    # Slider: rounded track in the dial's zone, knob at one end.
    r = min(28, (h - line_y - 12) // 2)
    cy = line_y + 6 + r
    x0, x1 = 12, 12 + 2 * r
    draw.rounded_rectangle([x0, cy - 13, x1, cy + 13], radius=13,
                           outline=track, width=3)
    sx = x1 - 13 if on else x0 + 13
    draw.ellipse([sx - 9, cy - 9, sx + 9, cy + 9],
                 fill=fg if on else "#6e6e6e")

    # Read-out beside the track (same area/font as the dial's).
    display_text = text if text else ("ON" if on else "OFF")
    rx0, rx1 = x1 + 10, w - 10
    ry0, ry1 = cy - r, cy + r
    font_size = max(12, int(h * 0.24))
    font = _get_font(font_size, bold=True)
    while font_size > 10 and \
            _text_size(draw, display_text, font)[0] > rx1 - rx0:
        font_size -= 1
        font = _get_font(font_size, bold=True)
    tw, th = _text_size(draw, display_text, font)
    draw.text((rx0 + (rx1 - rx0 - tw) // 2,
               ry0 + (ry1 - ry0 - th) // 2), display_text, font=font,
              fill=fg)
    return img


def render_menu_face(label: str = "", text: str = "",
                     size: Tuple[int, int] = TOUCH_KEY_SIZE,
                     dim: bool = False) -> Image.Image:
    """Menu-selection face for enum device params (sine/saw/filter type).

    Same layout as the dial - name on top, graphic on the left, read-out
    beside it - but the graphic is a dropdown: a rounded selection field
    with a down-chevron, and the read-out is the current option name.
    ``dim`` greys a dead slot; ``text`` "" falls back to the raw value.
    """
    img = Image.new("RGB", size, BITWIG_BLACK)
    draw = ImageDraw.Draw(img)
    w, h = size
    fg = "#6e6e6e" if dim else BITWIG_ORANGE
    field = "#333333" if dim else "#4a2a10"

    # Parameter name on top (auto-shrinks to fit), like the other faces.
    line_y = 12
    if label:
        font_size = max(12, int(h * 0.17))
        while font_size > 10:
            font = _get_font(font_size, bold=True)
            if _text_size(draw, label, font)[0] <= w - 16:
                break
            font_size -= 1
        tw, th = _text_size(draw, label, font)
        draw.text(((w - tw) // 2, 4), label, font=font, fill=fg)
        line_y = 8 + th

    # Dropdown glyph in the dial's zone: rounded selection field with a
    # down-chevron inside on the right.
    r = min(28, (h - line_y - 12) // 2)
    cx = 12 + r
    cy = line_y + 6 + r
    bw, bh = 2 * r - 6, 28
    box = [cx - bw // 2, cy - bh // 2, cx + bw // 2, cy + bh // 2]
    draw.rounded_rectangle(box, radius=7, outline=fg, width=2)
    chx = cx + bw // 2 - 11
    draw.line([(chx - 5, cy - 3), (chx, cy + 4), (chx + 5, cy - 3)],
              fill=fg, width=2)

    # Read-out beside the field: the current option name, truncated to fit.
    display_text = text if text else ""
    rx0, rx1 = cx + r + 10, w - 10
    ry0, ry1 = cy - r, cy + r
    font_size = max(12, int(h * 0.22))
    font = _get_font(font_size, bold=True)
    while font_size > 10 and display_text and \
            _text_size(draw, display_text, font)[0] > rx1 - rx0:
        font_size -= 1
        font = _get_font(font_size, bold=True)
    if display_text and \
            _text_size(draw, display_text, font)[0] > rx1 - rx0:
        while display_text and _text_size(
                draw, display_text + "...", font)[0] > rx1 - rx0:
            display_text = display_text[:-1]
        display_text += "..."
    if display_text:
        tw, th = _text_size(draw, display_text, font)
        draw.text((rx0 + (rx1 - rx0 - tw) // 2,
                   ry0 + (ry1 - ry0 - th) // 2), display_text, font=font,
                  fill=fg)
    return img


def render_text_face(top: str = "", bottom: str = "",
                     size: Tuple[int, int] = LCD_KEY_SIZE) -> Image.Image:
    """Two-line indicator face (the Device page's Indicator key): the
    cursor device name centred in the UPPER half - in the neon green of
    the navigation chevrons - and the device-param page name centred in
    the LOWER half in orange. Each line auto-shrinks to fit the width."""
    img = Image.new("RGB", size, BITWIG_BLACK)
    draw = ImageDraw.Draw(img)
    w, h = size
    specs = []
    for text, frac, color in ((top, 0.24, BITWIG_GREEN),
                              (bottom, 0.20, BITWIG_ORANGE)):
        if not text:
            continue
        font_size = max(12, int(h * frac))
        font = _get_font(font_size, bold=True)
        while font_size > 9 and \
                _text_size(draw, text, font)[0] > w - 10:
            font_size -= 1
            font = _get_font(font_size, bold=True)
        specs.append((text, font, color))
    if not specs:
        return img
    band = h // len(specs)   # each line owns an equal horizontal band
    for i, (text, font, color) in enumerate(specs):
        tw, th = _text_size(draw, text, font)
        y = i * band + max(0, (band - th) // 2)
        draw.text(((w - tw) // 2, y), text, font=font, fill=color)
    return img


def render_plain(bg: str = "#000000", size: Tuple[int, int] = LCD_KEY_SIZE) -> Image.Image:
    """A blank key face (used to clear a key)."""
    return Image.new("RGB", size, bg)


# --- neon icon set (assets/iconset.jpg, 6x6 grid, tiles 1-36 row-major) ----
_TILE_CACHE: dict = {}
_TILE_GRID = 6  # iconset.jpg is a 6x6 sheet; the old 5x5 set is iconset_5x5.jpg


def _asset_path(name: str) -> Path:
    import sys
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS",
                            Path(sys.executable).resolve().parent))
    else:
        base = Path(__file__).resolve().parent.parent
    return base / "assets" / name


def load_tiles(cell: int = 96) -> dict:
    """Slice the icon sheet into its 6x6 tiles (1-36), cached per size."""
    key = ("tiles", cell)
    if key in _TILE_CACHE:
        return _TILE_CACHE[key]
    path = _asset_path("iconset.jpg")
    tiles: dict = {}
    if path.exists():
        sheet = Image.open(path).convert("RGB")
        w, h = sheet.size
        n = _TILE_GRID
        for row in range(n):
            for col in range(n):
                idx = row * n + col + 1
                box = (int(col * w / n), int(row * h / n),
                       int((col + 1) * w / n), int((row + 1) * h / n))
                tiles[idx] = sheet.crop(box).resize((cell, cell))
    _TILE_CACHE[key] = tiles
    return tiles


def render_icon_key(label: str, tile: Image.Image,
                    size: Tuple[int, int] = LCD_KEY_SIZE,
                    active: bool = False) -> Image.Image:
    """Black face with a neon icon tile and a label beneath it.

    ``active`` (feedback lit) flips to an orange face: the tile is composited
    through its own luminance so the neon glyph floats on orange and the
    label turns black. The icon+label block is vertically centred and biased
    a few pixels above centre, so the label keeps a readable margin from the
    bottom edge instead of hugging it.
    """
    w, h = size
    # Navigation tiles carry the direction in the icon itself; drop the
    # Unicode arrows from the label (the font has no glyphs for them).
    for c in LEFT_ARROW_CHARS + RIGHT_ARROW_CHARS:
        label = label.replace(c, "")
    label = label.strip()
    font_size = max(10, int(h * 0.16))
    font = _get_font(font_size, bold=True)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    if label:
        # Shrink until the label fits the key width.
        while font_size > 9:
            tw, th = _text_size(probe, label, font)
            if tw <= w - 8:
                break
            font_size -= 1
            font = _get_font(font_size, bold=True)
    else:
        tw, th = 0, 0
    icon_size = int(w * 0.60)
    gap = max(3, int(h * 0.05)) if label else 0
    # Centred block, biased upward: label bottom margin ends up ~15% of h.
    top = max(2, (h - (icon_size + gap + th)) // 2 - int(h * 0.03))
    icon = tile.resize((icon_size, icon_size))
    if active:
        img = Image.new("RGB", size, BITWIG_BLACK)
        # Lit: the glyph flips to a solid orange silhouette masked by the
        # tile's luminance (>40 floor drops the near-black plate) and the
        # key gets an orange rim — the feedback cue on the black theme.
        alpha = icon.convert("L").point(lambda v: v if v > 40 else 0)
        tint = Image.new("RGB", icon.size, BITWIG_ORANGE)
        img.paste(tint, ((w - icon_size) // 2, top), alpha)
        label_colour = BITWIG_ORANGE
    else:
        img = Image.new("RGB", size, BITWIG_BLACK)
        img.paste(icon, ((w - icon_size) // 2, top))
        label_colour = BITWIG_ORANGE
    draw = ImageDraw.Draw(img)
    if label:
        draw.text(((w - tw) // 2, top + icon_size + gap), label, font=font,
                  fill=label_colour)
    if active:
        draw.rectangle([1, 1, w - 2, h - 2], outline=BITWIG_ORANGE, width=3)
    return img