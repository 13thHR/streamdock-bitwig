"""MIDI input/output over loopMIDI virtual ports (mido + python-rtmidi).

Two independent ports are used:

* **output** — the bridge sends control messages (notes / CC) that Bitwig
  receives through a Generic MIDI controller.
* **input** — the bridge receives feedback messages emitted by the Bitwig
  controller script (transport / mixer / parameter state).
"""
from __future__ import annotations

from typing import Any, Callable, List, Optional

import mido


class MidiBridge:
    """Thin wrapper around a mido output port and input port."""

    def __init__(self) -> None:
        self._out: Optional[Any] = None
        self._in: Optional[Any] = None
        self._out_name: str = ""
        self._in_name: str = ""
        self.on_feedback: Optional[Callable[[mido.Message], None]] = None

    # ---- discovery -----------------------------------------------------
    @staticmethod
    def output_ports() -> List[str]:
        try:
            return list(mido.get_output_names())
        except Exception:
            return []

    @staticmethod
    def input_ports() -> List[str]:
        try:
            return list(mido.get_input_names())
        except Exception:
            return []

    # ---- properties ----------------------------------------------------
    @property
    def out_name(self) -> str:
        return self._out_name

    @property
    def in_name(self) -> str:
        return self._in_name

    @property
    def output_open(self) -> bool:
        return self._out is not None

    @property
    def input_open(self) -> bool:
        return self._in is not None

    # ---- output (control -> Bitwig) -----------------------------------
    def open_output(self, port_name: str) -> bool:
        self.close_output()
        if not port_name:
            return False
        try:
            self._out = mido.open_output(port_name)
            self._out_name = port_name
            return True
        except Exception:
            self._out = None
            self._out_name = ""
            return False

    def close_output(self) -> None:
        if self._out is not None:
            try:
                self._out.close()
            except Exception:
                pass
            self._out = None
        self._out_name = ""

    def send(self, msg: mido.Message) -> None:
        if self._out is not None:
            try:
                self._out.send(msg)
            except Exception:
                pass

    def send_note(self, channel: int, note: int, velocity: int = 127) -> None:
        self.send(mido.Message("note_on", channel=channel, note=note,
                               velocity=velocity))

    def send_note_off(self, channel: int, note: int) -> None:
        self.send(mido.Message("note_off", channel=channel, note=note,
                               velocity=0))

    def send_cc(self, channel: int, control: int, value: int) -> None:
        self.send(mido.Message("control_change", channel=channel,
                               control=control, value=value))

    # ---- input (feedback <- Bitwig) ------------------------------------
    def open_input(self, port_name: str) -> bool:
        self.close_input()
        if not port_name:
            return False
        try:
            self._in = mido.open_input(port_name, callback=self._on_midi)
            self._in_name = port_name
            return True
        except Exception:
            self._in = None
            self._in_name = ""
            return False

    def close_input(self) -> None:
        if self._in is not None:
            try:
                self._in.close()
            except Exception:
                pass
            self._in = None
        self._in_name = ""

    def _on_midi(self, message: mido.Message, timestamp: Optional[int] = None) -> None:
        if self.on_feedback is not None:
            try:
                self.on_feedback(message)
            except Exception:
                pass

    def close(self) -> None:
        self.close_output()
        self.close_input()