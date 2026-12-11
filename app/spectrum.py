"""16-band spectrum engine fed from the main output audio.

Eye-candy for the deck's send-zone strips: captures the main output audio
— by default the WASAPI loopback of the system default render device, or
a pinned capture device (``spectrum_device`` name match) for when Bitwig
renders outside the Windows audio engine (ASIO) and the loopback sees
nothing — runs a log-spaced FFT band analysis and hands smoothed 0..1
levels to the pad faces. Pure display - no controls, no DAW state
involved.

Threads: an IO thread only (re)opens the capture stream - the audio
arrives through a PortAudio CALLBACK (never a blocked read, so shutdown
is always clean), and an analyser ticks independently. The IO thread
initialises COM before touching PortAudio: the WASAPI backend needs a
COM apartment on whatever thread opens the loopback stream, and without
it the open fails with paUnanticipatedHostError (-9999) on worker
threads (verified live). A WASAPI loopback delivers NO frames while the
endpoint renders nothing (verified live: idle device -> 0 chunks in 5
s), so when frames stall the analyser treats the input as silence and
the meters decay to zero instead of freezing on the last sound.

Fails safe everywhere: missing numpy/pyaudiowpatch, no default output
device, capture errors -> silent (zero) levels and the app runs exactly
as before. The heavy imports are deliberately deferred into ``start()``
so a broken audio stack can never stop the deck from booting.
"""
from __future__ import annotations

import math
import sys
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
DEVICE_CHECK_SEC = 2.0     # default-device change polling on the IO thread
EXTERNAL_FRESH_SEC = 2.0   # a plugin feed older than this is stale

# Level mapping: band RMS in dB -> 0..1.
FLOOR_DB = -58.0           # silence maps to 0
CEIL_DB = -10.0            # hot maps to 1
GAMMA = 0.7                # lift low-level movement so quiet bands still live

# Smoothing (per tick): fast attack, slow decay - classic meter feel.
ATTACK = 0.55
DECAY = 0.16
PEAK_FALL = 0.02           # peak-hold tick decay (~4 s full drop)


def _com_init() -> None:
    """Initialise COM on the calling thread (Windows only, never raises).

    The WASAPI backend needs a COM apartment on whatever thread opens
    the loopback stream; without it the open fails with
    paUnanticipatedHostError (-9999) on worker threads. Repeated calls
    are harmless (S_FALSE); RPC_E_CHANGED_MODE just means an apartment
    already exists.
    """
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        ctypes.OleDLL("ole32").CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    except Exception:
        pass


class SpectrumEngine:
    """Captures the main output and publishes smoothed band levels."""

    def __init__(self, device_pin: str = "") -> None:
        self._stop_event = threading.Event()
        self._io_thread: Optional[threading.Thread] = None
        self._analyser: Optional[threading.Thread] = None
        self._pa = None
        self._pa_module = None
        self._stream = None
        self._stream_dead = False
        self._dtype = "float32"
        self._sr = 44100
        self._channels = 2
        # Substring of a capture device's name: when set, the engine
        # captures from the first input-capable device whose name matches
        # (case-insensitive) instead of the default output's loopback —
        # for when Bitwig renders outside the Windows audio engine (ASIO)
        # and its audio only appears on an interface input.
        self._device_pin = device_pin.strip()
        # External feed: the Spectrum Tap CLAP plugin inside Bitwig
        # measures the master output and pushes 16 levels over UDP.
        # While its messages arrive regularly they ARE the source (Bitwig
        # renders via ASIO, which a loopback capture can never see);
        # once they stop, the engine falls back to its own capture.
        self._external_levels: Optional[List[float]] = None
        self._external_ts = 0.0
        self._external_logged = False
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
        # The PyAudio instance is deliberately created ON the IO thread
        # (after its COM init - see _com_init): the WASAPI backend binds
        # the stream open to the opening thread's apartment.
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
        # Stream close + PortAudio teardown happen on the IO thread's own
        # exit path (_run's finally): portaudio objects must not be
        # touched from another thread.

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

    # ---- external feed (Spectrum Tap plugin) ------------------------------
    def feed_external(self, levels: List[float]) -> None:
        """Take band levels from an external source. The plugin already
        applies the same mapping/smoothing, so the values pass straight
        through (the peak-hold still applies here)."""
        if len(levels) != BAND_COUNT:
            return
        try:
            clean = [max(0.0, min(1.0, float(v))) for v in levels]
        except (TypeError, ValueError):
            return
        with self._lock:
            self._external_levels = clean
            self._external_ts = time.monotonic()

    def _external_fresh(self) -> bool:
        return (time.monotonic() - self._external_ts) <= EXTERNAL_FRESH_SEC

    def _apply_external(self) -> None:
        with self._lock:
            ext = self._external_levels
            if ext is None:
                return
            self._levels = list(ext)
            pk = self._peaks
            self._peaks = [max(l, p - PEAK_FALL)
                           for l, p in zip(self._levels, pk)]
        if not self._external_logged:
            self._external_logged = True
            print("[spectrum] external feed active (Spectrum Tap plugin)",
                  flush=True)

    # ---- IO thread: (re)open the loopback stream ---------------------------
    def _run(self) -> None:
        _com_init()
        backoff = 1.0
        device_key = None
        last_check = 0.0
        try:
            while not self._stop_event.is_set():
                if self._stream is None or self._stream_dead:
                    try:
                        if self._pa is None:
                            self._pa = self._pa_module.PyAudio()
                        device_key = self._open_stream()
                        self._stream_dead = False
                        backoff = 1.0
                        last_check = time.monotonic()
                    except Exception as exc:
                        self.last_error = repr(exc)
                        self._close_stream()
                        device_key = None
                        if self._stop_event.wait(backoff):
                            break
                        backoff = min(backoff * 2.0, 8.0)
                        continue
                # Stream open: data arrives through the callback. Idle
                # until it dies, we stop, or the user switches the
                # default output device (the capture always follows it).
                if self._stop_event.wait(0.5):
                    break
                now = time.monotonic()
                if now - last_check < DEVICE_CHECK_SEC:
                    continue
                last_check = now
                try:
                    dev = self._resolve_device()
                    key = (int(dev["index"]), str(dev.get("name", "")),
                           int(dev.get("defaultSampleRate") or 0))
                except Exception:
                    continue   # enumeration hiccup: keep the live stream
                if key != device_key:
                    print("[spectrum] capture source changed - "
                          "reopening", flush=True)
                    self._close_stream()
        finally:
            self._close_stream()
            if self._pa is not None:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None

    def _open_stream(self) -> tuple:
        """Open the capture device (pinned name match, else the default
        output's WASAPI loopback).

        Returns the device identity (index, name, rate) so the IO thread
        can notice when the current source changes — the capture always
        follows whatever device is current."""
        if self._pa is None:
            raise RuntimeError("portaudio not initialised")
        dev = self._resolve_device()
        self._sr = int(dev.get("defaultSampleRate") or 44100)
        ch = max(1, int(dev.get("maxInputChannels") or 2))
        self._channels = ch
        last_exc: Optional[Exception] = None
        # Format constants live on the pyaudiowpatch MODULE, not the
        # PyAudio instance (self._pa.paFloat32 does not exist).
        pa_mod = self._pa_module
        for fmt, dtype in ((pa_mod.paFloat32, "float32"),
                           (pa_mod.paInt16, "int16")):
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
        return (int(dev["index"]), str(dev.get("name", "")), self._sr)

    def _resolve_device(self) -> dict:
        """The capture device for the next (re)open: the pinned name match
        among input-capable devices, else the default output's WASAPI
        loopback (what Bitwig plays out of the main output)."""
        if self._device_pin:
            pin = self._device_pin.lower()
            for i in range(self._pa.get_device_count()):
                d = self._pa.get_device_info_by_index(i)
                if (int(d.get("maxInputChannels") or 0) > 0
                        and pin in str(d.get("name", "")).lower()):
                    return d
            raise RuntimeError(
                f"no input device matching '{self._device_pin}'")
        dev = self._pa.get_default_wasapi_loopback()
        if not dev:
            raise RuntimeError("no default WASAPI loopback device")
        return dev

    def _callback(self, in_data, frame_count, time_info, status) -> tuple:
        """PortAudio capture callback: stash the chunk, never block.

        pyaudiowpatch's protocol differs from stock PyAudio: it passes
        ``frame_count`` as the second argument (in_data, frame_count,
        time_info, status_flags)."""
        pa = self._pa_module
        if status:
            self._stream_dead = True
            return (None, pa.paContinue)
        try:
            np = self._np
            dtype = np.float32 if self._dtype == "float32" else np.int16
            arr = np.frombuffer(in_data, dtype=dtype)
            ch = max(1, self._channels)
            if ch > 1 and arr.size >= ch:
                # Interleaved multi-channel capture: average down to mono
                # (one spectrum for the meters, not per-channel views).
                n = arr.size // ch
                arr = arr[:n * ch].reshape(n, ch).mean(axis=1)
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
            if self._external_fresh():
                # The plugin's feed is the source while it flows.
                self._apply_external()
                continue
            if self._external_logged:
                self._external_logged = False
                print("[spectrum] external feed stale - back to loopback "
                      "capture", flush=True)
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
        n = FFT_SIZE
        spec = np.abs(np.fft.rfft(win * np.hanning(n)))
        freqs = np.fft.rfftfreq(n, 1.0 / self._sr)
        edges = np.geomspace(BAND_LOW_HZ, BAND_HIGH_HZ, BAND_COUNT + 1)
        idx = np.searchsorted(freqs, edges)
        # Band level = Parseval-normalised band power, i.e. a
        # time-domain-equivalent RMS: SUM (never mean) of the bin powers,
        # doubled for the negative-frequency mirror, divided by N^2 and by
        # the Hann window's power gain (3/8). A mean-over-bins reading
        # scales with band width and window length, which pegged every
        # band at full on any real signal.
        scale = 2.0 / (n * n * 0.375)
        raw: List[float] = []
        for i in range(BAND_COUNT):
            lo, hi = int(idx[i]), int(idx[i + 1])
            seg = spec[lo:hi] if hi > lo else spec[lo:lo + 1]
            power = float(np.sum(seg.astype(np.float64) ** 2)) * scale
            rms = math.sqrt(power) if seg.size else 0.0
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
