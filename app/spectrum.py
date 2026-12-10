"""16-band spectrum engine fed from the main output audio.

Eye-candy for the deck's send-zone strips: captures the default render
device's WASAPI loopback (what Bitwig plays out of the main output), runs
a log-spaced FFT band analysis and hands smoothed 0..1 levels to the pad
faces. Pure display - no controls, no DAW state involved.

Threads: an IO thread only (re)opens the capture stream - the audio
arrives through a PortAudio CALLBACK (never a blocked read, so shutdown
is always clean), and an analyser ticks independently. A WASAPI loopback
delivers NO frames while the endpoint renders nothing (verified live:
idle device -> 0 chunks in 5 s), so when frames stall the analyser
treats the input as silence and the meters decay to zero instead of
freezing on the last sound.

Fails safe everywhere: missing numpy/pyaudiowpatch, no default output
device, capture errors -> silent (zero) levels and the app runs exactly
as before. The heavy imports are deliberately deferred into ``start()``
so a broken audio stack can never stop the deck from booting.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import List, Optional

# Analysis shape: 16 log-spaced bands across the audible range.
BAND_COUNT = 16
BAND_LOW_HZ = 30.0
BAND_HIGH_HZ = 16000.0
FFT_SIZE = 4096            # ~93 ms window at 44.1 kHz
TICK_INTERVAL = 0.09       # analysis ticks per second (~11 fps)
CHUNK = 1024               # capture chunk in frames
STALL_SEC = 1.0            # no frames for this long -> treat as silence

# Level mapping: band RMS in dB -> 0..1.
FLOOR_DB = -58.0           # silence maps to 0
CEIL_DB = -10.0            # hot maps to 1
GAMMA = 0.7                # lift low-level movement so quiet bands still live

# Smoothing (per tick): fast attack, slow decay - classic meter feel.
ATTACK = 0.55
DECAY = 0.16
PEAK_FALL = 0.02           # peak-hold tick decay (~4 s full drop)


class SpectrumEngine:
    """Captures the main output and publishes smoothed band levels."""

    def __init__(self) -> None:
        self._stop_event = threading.Event()
        self._io_thread: Optional[threading.Thread] = None
        self._analyser: Optional[threading.Thread] = None
        self._pa = None
        self._pa_module = None
        self._stream = None
        self._stream_dead = False
        self._dtype = "float32"
        self._sr = 44100
        self._np = None
        self._chunks: deque = deque()
        self._chunk_lock = threading.Lock()
        self._last_frame = 0.0      # monotonic stamp of the newest chunk
        self._levels: List[float] = [0.0] * BAND_COUNT
        self._peaks: List[float] = [0.0] * BAND_COUNT
        self._lock = threading.Lock()
        self.last_error = ""

    # ---- lifecycle -----------------------------------------------------
    def start(self) -> None:
        """Start capture + analysis (idempotent, never raises)."""
        if self._analyser is not None and self._analyser.is_alive():
            return
        self._stop_event.clear()
        try:
            import numpy as np
            import pyaudiowpatch as pa
        except Exception as exc:
            self.last_error = f"spectrum disabled: {exc!r}"
            print(f"[spectrum] {self.last_error}", flush=True)
            return
        self._np = np
        self._pa_module = pa
        try:
            self._pa = pa.PyAudio()
        except Exception as exc:
            self._pa = None
            self.last_error = f"portaudio unavailable: {exc!r}"
            print(f"[spectrum] {self.last_error}", flush=True)
            return
        self._io_thread = threading.Thread(target=self._run, name="spectrum-io",
                                           daemon=True)
        self._analyser = threading.Thread(target=self._analyser_loop,
                                          name="spectrum-fx", daemon=True)
        self._io_thread.start()
        self._analyser.start()

    def stop(self) -> None:
        self._stop_event.set()
        for th in (self._analyser, self._io_thread):
            if th is not None:
                th.join(timeout=1.5)
        self._analyser = None
        self._io_thread = None
        self._close_stream()
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None

    # ---- published levels ------------------------------------------------
    @property
    def levels(self) -> List[float]:
        """Smoothed 0..1 band levels (a snapshot copy)."""
        with self._lock:
            return list(self._levels)

    @property
    def peaks(self) -> List[float]:
        """Peak-hold ticks per band (a snapshot copy)."""
        with self._lock:
            return list(self._peaks)

    # ---- IO thread: (re)open the loopback stream ---------------------------
    def _run(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            if self._stream is None or self._stream_dead:
                try:
                    self._open_stream()
                    self._stream_dead = False
                    backoff = 1.0
                except Exception as exc:
                    self.last_error = repr(exc)
                    self._close_stream()
                    if self._stop_event.wait(backoff):
                        break
                    backoff = min(backoff * 2.0, 8.0)
                    continue
            # Stream open: data arrives through the callback; just idle
            # here until it dies or we stop.
            if self._stop_event.wait(0.5):
                break

    def _open_stream(self) -> None:
        """Open the default WASAPI loopback (the main output)."""
        if self._pa is None:
            raise RuntimeError("portaudio not initialised")
        dev = self._pa.get_default_wasapi_loopback()
        if not dev:
            raise RuntimeError("no default WASAPI loopback device")
        self._sr = int(dev.get("defaultSampleRate") or 44100)
        ch = max(1, int(dev.get("maxInputChannels") or 2))
        last_exc: Optional[Exception] = None
        for fmt, dtype in ((self._pa.paFloat32, "float32"),
                           (self._pa.paInt16, "int16")):
            if self._stop_event.is_set():
                return
            try:
                self._stream = self._pa.open(
                    format=fmt, channels=ch, rate=self._sr, input=True,
                    input_device_index=dev["index"], frames_per_buffer=CHUNK,
                    stream_callback=self._callback)
                self._dtype = dtype
                break
            except Exception as exc:
                last_exc = exc
        if self._stream is None:
            raise RuntimeError(f"loopback open failed: {last_exc!r}")
        with self._chunk_lock:
            self._chunks.clear()
        self._last_frame = time.monotonic()
        print(f"[spectrum] loopback open: {dev.get('name')} "
              f"{self._sr} Hz x{ch} ({self._dtype})", flush=True)

    def _callback(self, in_data, time_info, status) -> tuple:
        """PortAudio capture callback: stash the chunk, never block."""
        pa = self._pa_module
        if status:
            self._stream_dead = True
            return (None, pa.paContinue)
        try:
            np = self._np
            dtype = np.float32 if self._dtype == "float32" else np.int16
            arr = np.frombuffer(in_data, dtype=dtype)
            if arr.ndim > 1:
                arr = arr.mean(axis=1)
            with self._chunk_lock:
                self._chunks.append(arr.astype(np.float32).copy())
                while len(self._chunks) > 16:
                    self._chunks.remove(self._chunks[0])
            self._last_frame = time.monotonic()
        except Exception:
            pass
        return (None, pa.paContinue)

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    # ---- analyser thread ----------------------------------------------------
    def _analyser_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._stop_event.wait(TICK_INTERVAL):
                break
            stale = (time.monotonic() - self._last_frame) > STALL_SEC
            with self._chunk_lock:
                if stale or not self._chunks:
                    buf = None
                else:
                    buf = self._np.concatenate(list(self._chunks))[-FFT_SIZE:]
            if buf is None or len(buf) < 512:
                self._decay()
            else:
                self._analyse(buf)

    def _decay(self) -> None:
        """No fresh audio: walk the meters down to silence."""
        with self._lock:
            self._levels = [c * (1.0 - DECAY) for c in self._levels]
            self._peaks = [max(0.0, p - PEAK_FALL) for p in self._peaks]

    def _analyse(self, buf) -> None:
        np = self._np
        win = buf[-FFT_SIZE:]
        if len(win) < FFT_SIZE:
            win = np.pad(win, (0, FFT_SIZE - len(win)))
        spec = np.abs(np.fft.rfft(win * np.hanning(FFT_SIZE)))
        freqs = np.fft.rfftfreq(FFT_SIZE, 1.0 / self._sr)
        edges = np.geomspace(BAND_LOW_HZ, BAND_HIGH_HZ, BAND_COUNT + 1)
        idx = np.searchsorted(freqs, edges)
        raw: List[float] = []
        for i in range(BAND_COUNT):
            lo, hi = int(idx[i]), int(idx[i + 1])
            seg = spec[lo:hi] if hi > lo else spec[lo:lo + 1]
            rms = float(np.sqrt(np.mean(seg.astype(np.float64) ** 2))) \
                if seg.size else 0.0
            db = 20.0 * math.log10(rms + 1e-9)
            lvl = (db - FLOOR_DB) / (CEIL_DB - FLOOR_DB)
            raw.append(max(0.0, min(1.0, lvl)) ** GAMMA)
        with self._lock:
            cur = self._levels
            self._levels = [c + (r - c) * (ATTACK if r > c else DECAY)
                            for c, r in zip(cur, raw)]
            pk = self._peaks
            self._peaks = [max(l, p - PEAK_FALL)
                           for l, p in zip(self._levels, pk)]
