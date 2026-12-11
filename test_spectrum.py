"""Spectrum engine + LED face tests: no audio device, no hardware needed.

The analysis is driven directly with synthetic buffers; the live capture
path (start/stop) is exercised once and must fail safe anywhere.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np

from app.display import _spectrum_slices
from app.icons import TOUCH_KEY_SIZE, render_spectrum_face
from app.spectrum import BAND_COUNT, FFT_SIZE, SpectrumEngine


def check(label, cond):
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
    return bool(cond)


def _engine() -> SpectrumEngine:
    """An engine wired for offline analysis (no capture, no threads)."""
    eng = SpectrumEngine()
    eng._np = np
    eng._sr = 44100
    return eng


def _rgb(img) -> set:
    return {c for _count, c in (img.getcolors(8192) or [])}


def main() -> int:
    ok = True

    eng = _engine()
    ok &= check("fresh engine is silent",
                eng.levels == [0.0] * BAND_COUNT
                and eng.peaks == [0.0] * BAND_COUNT)

    eng._analyse(np.zeros(FFT_SIZE, dtype=np.float32))
    ok &= check("silence keeps the meters at zero",
                all(v < 0.01 for v in eng.levels))

    t = np.arange(FFT_SIZE) / 44100.0
    tone = (0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
    eng2 = _engine()
    for _ in range(12):          # repeated ticks let the attack ramp up
        eng2._analyse(tone)
    levels = eng2.levels
    edges = np.geomspace(30.0, 16000.0, BAND_COUNT + 1)
    tone_band = int(np.searchsorted(edges, 1000.0, side="right")) - 1
    peak_band = max(range(BAND_COUNT), key=levels.__getitem__)
    ok &= check(f"1 kHz tone peaks in its own band (index {tone_band})",
                peak_band == tone_band)
    ok &= check("1 kHz tone lifts that band well above silence",
                levels[tone_band] > 0.1)
    ok &= check("bass band stays quieter than the tone band",
                levels[0] < levels[tone_band])

    before = levels[tone_band]
    eng2._decay()
    ok &= check("decay walks the meters down", eng2.levels[tone_band] < before)

    ok &= check("slices split 16 bands across 2 pads (8/8) - the shipped zone",
                _spectrum_slices([3, 4]) == {3: (0, 8), 4: (8, 16)})
    ok &= check("slices split 16 bands across 3 pads (6/5/5)",
                _spectrum_slices([2, 3, 4])
                == {2: (0, 6), 3: (6, 11), 4: (11, 16)})
    ok &= check("slices split 16 bands across 4 pads (4x4)",
                _spectrum_slices([1, 2, 3, 4])
                == {1: (0, 4), 2: (4, 8), 3: (8, 12), 4: (12, 16)})
    ok &= check("no keys -> no slices", _spectrum_slices([]) == {})

    img = render_spectrum_face([0.9] * 6)
    ok &= check("LED face size matches the strip pad",
                img.size == TOUCH_KEY_SIZE)
    ok &= check("lit segments draw Bitwig orange",
                (255, 97, 12) in _rgb(img))
    ok &= check("hot segments draw red",
                (239, 68, 68) in _rgb(img))
    ok &= check("unlit segments draw dim shades (not blank)",
                len(_rgb(img)) >= 4)
    dark = render_spectrum_face([0.0] * 6)
    ok &= check("silence draws only dim segments",
                (255, 97, 12) not in _rgb(dark))
    img_p = render_spectrum_face([0.2] * 3, peaks=[0.9] * 3)
    ok &= check("peak tick draws white",
                (255, 255, 255) in _rgb(img_p))

    # Live path: must never raise, on any machine (fails safe without a
    # loopback device; silent while the endpoint renders nothing).
    eng3 = SpectrumEngine()
    try:
        eng3.start()
        time.sleep(0.25)
        eng3.stop()
        ok &= check("engine start/stop is clean (never raises)", True)
    except Exception as exc:
        ok &= check(f"engine start/stop is clean ({exc!r})", False)

    print("ALL PASS" if ok else "FAILURES")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
