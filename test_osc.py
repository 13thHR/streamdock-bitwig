"""OSC tests: 1.0 encoding/decoding, bridge osc mode, Moss state feedback,
and the UDP listener. Headless; no external network needed (loopback only)."""
from __future__ import annotations

import socket
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.bridge import Bridge  # noqa: E402
from app.config import default_config  # noqa: E402
from app.device import MockDevice  # noqa: E402
from app.midi import MidiBridge  # noqa: E402
from app.osc import (OscListener, OscSender, decode_message,  # noqa: E402
                     decode_messages, encode_message)


class CapturingOsc(OscSender):
    def __init__(self):
        super().__init__()
        self.sent = []

    def send(self, host, port, address, *values):
        self.sent.append((host, port, address, values))
        return True


def check(label, cond):
    status = "PASS" if cond else "FAIL"
    print(f"  [{status}] {label}")
    return bool(cond)


def main() -> int:
    ok = True

    # --- OSC 1.0 encoding ---
    b = encode_message("/play")
    ok &= check("no-arg message is address + empty tags",
                b == b"/play\x00\x00\x00" + b",\x00\x00\x00")
    b = encode_message("/track/selected/volume", (64,))
    ok &= check("int argument appended as 4-byte big endian",
                b.endswith(struct.pack(">i", 64)))
    # Canonical OSC 1.0 spec examples — guards against an endian regression
    # (little-endian values are read as garbage by receivers like Moss).
    ok &= check("spec example: int 1000 == 00 00 03 e8",
                encode_message("/x", (1000,)).endswith(b"\x00\x00\x03\xe8"))
    ok &= check("spec example: float 440.0 == 43 dc 00 00",
                encode_message("/x", (440.0,)).endswith(b"\x43\xdc\x00\x00"))
    b = encode_message("/x", (1, "ab", 2.0))
    ok &= check("mixed tags in value order", b[4:8] == b",isf")

    # --- decoding round-trips ---
    ok &= check("decode no-args", decode_message(encode_message("/play"))
                == ("/play", []))
    ok &= check("decode int", decode_message(encode_message("/a/b", (7,)))
                == ("/a/b", [7]))
    ok &= check("decode string", decode_message(encode_message("/n", ("hi",)))
                == ("/n", ["hi"]))
    ok &= check("decode mixed",
                decode_message(encode_message("/m", (1, "xy", 2.5)))
                == ("/m", [1, "xy", 2.5]))
    # Moss batches its state feedback into #bundle datagrams; the listener
    # must unwrap them or every feedback message is dropped.
    bundle = (b"#bundle\x00" + struct.pack(">q", 1)
              + encode_message("/a", (1,)) + encode_message("/b", ("x",))
              + encode_message("/play", (1,)))
    ok &= check("decode bundle unwraps all messages",
                decode_messages(bundle)
                == [("/a", [1]), ("/b", ["x"]), ("/play", [1])])
    ok &= check("plain datagram decodes as one message",
                decode_messages(encode_message("/play", (0,)))
                == [("/play", [0])])

    # --- bridge osc mode (any page) ---
    config = default_config()
    config.buttons["key_5"].mode = "osc"
    config.buttons["key_5"].osc_address = "/play"
    config.encoders["knob_1"].mode = "osc"
    config.encoders["knob_1"].osc_address = "/track/selected/volume"
    # No ranges: exercise the legacy single-address path (range-driven
    # addresses are covered in test_bridge).
    config.encoders["knob_1"].ranges = []
    midi = MidiBridge()
    device = MockDevice()
    bridge = Bridge(config, midi, device)
    bridge.osc = CapturingOsc()
    bridge.attach()
    bridge.osc.sent.clear()  # drop the startup /refresh flush

    device.simulate_button(5, True)
    device.simulate_button(5, False)
    ok &= check("osc button fires on press only",
                bridge.osc.sent == [("127.0.0.1", 8000, "/play", ())])

    bridge.osc.sent.clear()
    device.simulate_knob_rotate(1, "right")
    sent = bridge.osc.sent
    ok &= check("osc encoder sends scaled value",
                len(sent) == 1 and sent[0][2] == "/track/selected/volume"
                and sent[0][3][0] <= config.osc_max_value - 1)

    # Moss's value range is 0 .. (resolution - 1); the top detent must never
    # exceed it (it used to send 128 and trip Moss's "range - 1" clamp).
    config.encoders["knob_1"].value = 127
    bridge.osc.sent.clear()
    device.simulate_knob_rotate(1, "right")
    ok &= check("osc encoder top detent stays inside Moss range",
                bridge.osc.sent[-1][3][0] == config.osc_max_value - 1)

    config.buttons["key_10"].mode = "osc"
    config.buttons["key_10"].osc_address = "/action"
    config.buttons["key_10"].osc_arg = 3
    bridge.osc.sent.clear()
    device.simulate_button(10, True)
    ok &= check("osc button carries its arg",
                bridge.osc.sent == [("127.0.0.1", 8000, "/action", (3,))])

    # "/layout/<name>" must go out as "/layout" + the name as a string value:
    # Moss reads the layout from the message value, not the address path.
    config.buttons["key_13"].mode = "osc"
    config.buttons["key_13"].osc_address = "/layout/mix"
    config.buttons["key_13"].osc_arg = None
    bridge.osc.sent.clear()
    device.simulate_button(13, True)
    ok &= check("/layout/mix sent as /layout + string arg",
                bridge.osc.sent == [("127.0.0.1", 8000, "/layout", ("mix",))])

    # --- Moss state feedback lights the keys ---
    bridge._handle_osc_message("/play", [127])
    ok &= check("osc /play lights play state", bridge.state.playing)
    bridge._handle_osc_message("/record", [127])
    ok &= check("osc /record lights rec state", bridge.state.recording)
    bridge._handle_osc_message("/repeat", [1])
    ok &= check("osc /repeat lights loop state", bridge.state.looping)
    bridge._handle_osc_message("/overdub", [1])
    ok &= check("osc /overdub lights overdub state", bridge.state.overdubbing)
    bridge._handle_osc_message("/click", [1])
    ok &= check("osc /click lights metronome state", bridge.state.clicking)
    bridge._handle_osc_message("/play", [0])
    ok &= check("osc /play clears play state", not bridge.state.playing)
    bridge.detach()

    # --- UDP listener ---
    received = []
    port = 47654
    listener = OscListener(port, lambda addr, args: received.append((addr, args)))
    ok &= check("listener starts", listener.start())
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.sendto(encode_message("/play", (1,)), ("127.0.0.1", port))
    deadline = time.time() + 3
    while not received and time.time() < deadline:
        time.sleep(0.05)
    listener.stop()
    sock.close()
    ok &= check("listener receives + decodes",
                received == [("/play", [1])])

    # --- oversized bundles must not kill the listener ---
    # Moss's state flushes are #bundle datagrams well over 4 KB; a small
    # receive buffer raised WinError 10040 and the listener thread died.
    received = []
    listener = OscListener(port, lambda addr, args: received.append((addr, args)))
    ok &= check("listener restarts for oversize test", listener.start())
    # Project bundle convention: header + timetag + concatenated messages
    # (no per-element size prefixes — matches how Moss batches feedback).
    big = b"#bundle\x00" + struct.pack(">q", 1)
    for i in range(300):
        big += encode_message(f"/bulk/{i}", (i,))
    ok &= check("test bundle exceeds the old 4 KB buffer", len(big) > 4096)
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sender.sendto(big, ("127.0.0.1", port))
    sender.sendto(encode_message("/play", (1,)), ("127.0.0.1", port))
    sender.close()
    deadline = time.time() + 3
    while len(received) < 301 and time.time() < deadline:
        time.sleep(0.05)
    listener.stop()
    ok &= check("oversized bundle delivered and listener survives",
                len(received) == 301 and received[-1] == ("/play", [1]))

    print("ALL PASS" if ok else "SOME FAILURES")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
