"""StreamDock N4 -> Bitwig Studio MIDI bridge.

Reads the Mirabox/AJAZZ StreamDock N4 over USB HID (via the vendored Mirabox
StreamDock Device SDK), maps its keys / rotary encoders / touch strip to MIDI,
and routes it through loopMIDI virtual ports into Bitwig Studio. A companion
Bitwig controller script pushes transport / mixer / parameter state back so the
deck's LCD keys can show live feedback.
"""

__version__ = "0.1.0"