"""StreamDock N4 device layer.

Provides a normalized :class:`ControlEvent` plus two interchangeable device
backends that share the same surface:

* :class:`StreamDockDevice` — wraps a real N4 via the vendored Mirabox SDK.
* :class:`MockDevice` — emits synthetic events so the mapping UI and MIDI path
  can be exercised without hardware (and as a fallback when no deck is found).

The bridge only ever talks to :class:`ControlEvent`, so it never touches the
SDK's event types directly.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from .sdk_setup import load_sdk, sdk_available


@dataclass
class ControlEvent:
    """A normalised control input from the deck.

    ``kind`` is one of ``button`` / ``knob_rotate`` / ``knob_press`` / ``swipe``.
    """

    kind: str
    key: int = 0            # button logical key 1..14
    knob: int = 0           # encoder id 1..4
    direction: str = ""     # "left" | "right"
    state: int = 0          # 1 = press, 0 = release


def _knob_to_int(knob_id) -> int:
    # KnobId values look like "knob_1" .. "knob_4".
    try:
        return int(str(knob_id.value).split("_")[-1])
    except (AttributeError, ValueError):
        return 0


class _BaseDevice:
    """Common surface shared by the real and mock devices."""

    is_mock = False
    name = "device"

    on_event: Optional[Callable[[ControlEvent], None]] = None

    def start(self) -> None:
        raise NotImplementedError

    def set_key_image(self, key: int, image) -> None:  # PIL.Image
        raise NotImplementedError

    def set_raw_logger(self, callback) -> None:
        """Hook raw HID packets to ``callback(bytes)`` (diagnostics).

        No-op for devices/backends that don't expose raw packets.
        """

    def set_brightness(self, percent: int) -> None:
        raise NotImplementedError

    def refresh(self) -> None:
        raise NotImplementedError

    def clear_all(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class StreamDockDevice(_BaseDevice):
    """A real StreamDock N4 driven through the Mirabox SDK."""

    is_mock = False

    def __init__(self, sdk_device, input_types) -> None:
        self._dev = sdk_device
        self._it = input_types
        self.name = type(sdk_device).__name__
        self._started = False

    # ---- lifecycle -----------------------------------------------------
    @classmethod
    def find_and_open(cls) -> Optional["StreamDockDevice"]:
        """Enumerate, open and initialise the first attached StreamDock."""
        if not sdk_available():
            return None
        DeviceManager, InputTypes = load_sdk()
        try:
            devices = DeviceManager().enumerate()
        except Exception as exc:  # pragma: no cover - hardware dependent
            print(f"[device] enumerate failed: {exc}", flush=True)
            return None
        if not devices:
            return None
        dev = devices[0]
        try:
            opened = dev.open()
        except Exception as exc:
            print(f"[device] open failed: {exc}", flush=True)
            return None
        if opened is False:
            return None
        try:
            dev.init()
        except Exception as exc:
            print(f"[device] init failed (continuing): {exc}", flush=True)
        return cls(dev, InputTypes)

    def start(self) -> None:
        if not self._started:
            self._dev.set_key_callback(self._sdk_callback)
            self._started = True

    def set_raw_logger(self, callback) -> None:
        """Route every raw HID packet to ``callback(bytes)`` (diagnostics)."""
        def _cb(_dev, data):
            try:
                callback(bytes(data))
            except Exception:
                pass
        try:
            self._dev.set_raw_read_callback(_cb)
        except Exception as exc:  # pragma: no cover - SDK dependent
            print(f"[device] raw logger unavailable: {exc}", flush=True)

    # ---- event conversion ---------------------------------------------
    def _sdk_callback(self, device, event) -> None:
        ce = self._convert(event)
        if ce is not None and self.on_event is not None:
            self.on_event(ce)

    def _convert(self, event):
        it = self._it
        et = event.event_type
        if et == it.EventType.BUTTON:
            key = int(event.key.value)
            state = int(event.state)
            # N4 quirk (seen in --diag logs): the touch strip — logical
            # keys 1-4 — reports every tap with state 0; it never sends a
            # press edge like the LCD keys do. Normalise a tap to a press
            # so momentary OSC/MIDI commands fire once per touch.
            if (state == 0 and key <= 4
                    and type(self._dev).__name__ == "StreamDockN4"):
                state = 1
            return ControlEvent("button", key=key, state=state)
        if et == it.EventType.KNOB_ROTATE:
            return ControlEvent("knob_rotate", knob=_knob_to_int(event.knob_id),
                                direction=str(event.direction.value))
        if et == it.EventType.KNOB_PRESS:
            return ControlEvent("knob_press", knob=_knob_to_int(event.knob_id),
                                state=int(event.state))
        if et == it.EventType.SWIPE:
            return ControlEvent("swipe", direction=str(event.direction.value))
        return None

    # ---- display -------------------------------------------------------
    def set_key_image(self, key: int, image) -> None:
        from StreamDock.ImageHelpers.PILHelper import encode_key_image
        from StreamDock.InputTypes import ButtonKey

        if image.mode != "RGB":
            # Rounded-corner faces carry alpha; the device encodes JPEG,
            # where transparent corners flatten to black — invisible on the
            # black faces.
            image = image.convert("RGB")
        logical = ButtonKey(key)
        hardware_key = self._dev.get_image_key(logical)
        fmt = self._dev.key_image_format(key)
        data = encode_key_image(image, fmt)
        self._dev.transport.set_key_image_stream(data, hardware_key)

    def set_brightness(self, percent: int) -> None:
        self._dev.set_brightness(percent)

    def refresh(self) -> None:
        self._dev.refresh()

    def clear_all(self) -> None:
        try:
            self._dev.clearAllIcon()
        except Exception:
            try:
                self._dev.transport.clear_all_keys()
            except Exception:
                pass

    def close(self) -> None:
        try:
            self._dev.close()
        except Exception:
            pass


class MockDevice(_BaseDevice):
    """Simulates an N4 so the app can run without hardware."""

    is_mock = True
    name = "Mock N4"

    def __init__(self) -> None:
        self._started = False

    def start(self) -> None:
        self._started = True

    # -- simulation hooks (used by the UI / tests) --
    def _emit(self, event: ControlEvent) -> None:
        if self.on_event is not None:
            self.on_event(event)

    def simulate_button(self, key: int, pressed: bool) -> None:
        self._emit(ControlEvent("button", key=key, state=1 if pressed else 0))

    def simulate_knob_rotate(self, knob: int, direction: str) -> None:
        self._emit(ControlEvent("knob_rotate", knob=knob, direction=direction))

    def simulate_knob_press(self, knob: int) -> None:
        self._emit(ControlEvent("knob_press", knob=knob, state=1))

    def simulate_swipe(self, direction: str) -> None:
        self._emit(ControlEvent("swipe", direction=direction))

    # -- no-op display surface --
    def set_key_image(self, key: int, image) -> None:
        pass

    def set_brightness(self, percent: int) -> None:
        pass

    def refresh(self) -> None:
        pass

    def clear_all(self) -> None:
        pass

    def close(self) -> None:
        pass


def create_device(prefer_mock: bool = False):
    """Return a real N4 if present, otherwise a :class:`MockDevice`."""
    if not prefer_mock:
        dev = StreamDockDevice.find_and_open()
        if dev is not None:
            return dev
    return MockDevice()