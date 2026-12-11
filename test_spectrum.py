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

    # Calibration regression: the band level must be a time-domain RMS
    # (Parseval-normalised summed power), NOT a mean over FFT bins - the
    # mean scaled with band width and window length and pegged every band
    # at full on any real signal. A quiet (-20 dBFS) tone must light ONLY
    # its own band (~0.85 after the gamma), distant bands near zero.
    quiet = (0.1 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
    eng2b = _engine()
    for _ in range(12):
        eng2b._analyse(quiet)
    ql = eng2b.levels
    ok &= check("quiet tone lights its own band (~0.85 expected)",
                0.4 < ql[tone_band] <= 1.0)
    ok &= check("quiet tone leaves distant bands dark",
                ql[0] < 0.1 and ql[BAND_COUNT - 1] < 0.1)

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
                (255, 32, 32) in _rgb(img))
    img_8 = render_spectrum_face([0.8] * 3)
    ok &= check("red zone starts early enough to read at pad size",
                (255, 32, 32) in _rgb(img_8))
    ok &= check("unlit segments draw dim shades (not blank)",
                len(_rgb(img)) >= 4)
    dark = render_spectrum_face([0.0] * 6)
    ok &= check("silence draws only dim segments",
                (255, 97, 12) not in _rgb(dark))
    img_p = render_spectrum_face([0.2] * 3, peaks=[0.9] * 3)
    ok &= check("peak tick draws white",
                (255, 255, 255) in _rgb(img_p))

    # Regression: the PortAudio format constants live on the pyaudiowpatch
    # MODULE, not the PyAudio instance. Reading them off the instance made
    # the loopback open fail with AttributeError (silently - the fail-safe
    # kept the app alive) and left every meter dark.
    try:
        import pyaudiowpatch as pamod

        class _FakePA:
            def get_default_wasapi_loopback(self):
                return {"index": 0, "name": "fake loopback",
                        "defaultSampleRate": 44100.0, "maxInputChannels": 2}

            def open(self, **kw):
                assert kw["format"] == pamod.paFloat32, "wrong format constant"
                return object()

        eng4 = SpectrumEngine()
        eng4._pa_module = pamod
        eng4._pa = _FakePA()
        eng4._open_stream()
        ok &= check("loopback open uses module format constants",
                    eng4._stream is not None and eng4._dtype == "float32")
    except Exception as exc:
        ok &= check(f"loopback open uses module format constants ({exc!r})",
                    False)

    # Regression 2: the callback must de-interleave stereo down to mono -
    # the analyser FFTs one channel-mixed signal, never raw interleaved
    # samples (FFT-ing interleaved data turned every band into garbage).
    try:
        class _Mod:
            paContinue = 0
        eng5 = SpectrumEngine()
        eng5._np = np
        eng5._dtype = "float32"
        eng5._channels = 2
        eng5._pa_module = _Mod()
        tt = np.arange(1024) / 44100.0
        mono = (0.5 * np.sin(2 * np.pi * 1000 * tt)).astype(np.float32)
        interleaved = np.tile(mono.reshape(-1, 1), (1, 2)).ravel()
        eng5._callback(interleaved.tobytes(), 1024, {}, 0)
        got = eng5._chunks[0]
        ok &= check("callback de-interleaves stereo to mono",
                    got.size == 1024
                    and np.allclose(got, mono, atol=1e-5))
    except Exception as exc:
        ok &= check(f"callback de-interleaves stereo to mono ({exc!r})",
                    False)

    # Pinned source: spectrum_device matches an input device by name
    # (case-insensitive); empty falls back to the default loopback.
    try:
        class _FakePA:
            def get_device_count(self):
                return 2

            def get_device_info_by_index(self, i):
                if i == 0:
                    return {"index": 0, "name": "Microphone (Realtek)",
                            "maxInputChannels": 2, "maxOutputChannels": 0,
                            "defaultSampleRate": 48000.0}
                return {"index": 1, "name": "Mix 3/4 (Minifuse 2)",
                        "maxInputChannels": 2, "maxOutputChannels": 0,
                        "defaultSampleRate": 44100.0}

            def get_default_wasapi_loopback(self):
                return {"index": 9,
                        "name": "Main 1/2 (Minifuse 2) [Loopback]",
                        "maxInputChannels": 2, "defaultSampleRate": 44100.0}

        eng6 = SpectrumEngine(device_pin="mix 3/4")
        eng6._pa = _FakePA()
        ok &= check("pinned source matches an input device by name",
                    eng6._resolve_device()["name"] == "Mix 3/4 (Minifuse 2)")
        eng7 = SpectrumEngine()
        eng7._pa = _FakePA()
        ok &= check("no pin -> default output loopback",
                    "[Loopback]" in eng7._resolve_device()["name"])
        eng8 = SpectrumEngine(device_pin="does not exist")
        eng8._pa = _FakePA()
        try:
            eng8._resolve_device()
            ok &= check("missing pin raises (engine retries)", False)
        except RuntimeError:
            ok &= check("missing pin raises (engine retries)", True)
    except Exception as exc:
        ok &= check(f"pinned source resolution ({exc!r})", False)

    # External feed (Spectrum Tap plugin): fresh messages are the source
    # of truth; once stale the engine falls back to loopback capture.
    eng_ext = _engine()
    eng_ext.feed_external([0.25] * BAND_COUNT)
    ok &= check("external feed accepted", eng_ext._external_fresh())
    eng_ext._apply_external()
    ok &= check("external levels drive the meters",
                all(abs(v - 0.25) < 1e-6 for v in eng_ext.levels))
    ok &= check("peak-hold tracks the external feed",
                eng_ext.peaks[0] >= 0.25)
    eng_ext.feed_external([0.1] * (BAND_COUNT - 1))   # wrong length
    eng_ext._apply_external()
    ok &= check("wrong-length external feed ignored",
                all(abs(v - 0.25) < 1e-6 for v in eng_ext.levels))
    eng_ext._external_ts = time.monotonic() - 5.0
    ok &= check("stale external feed falls back to capture",
                not eng_ext._external_fresh())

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
