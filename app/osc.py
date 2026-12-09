"""Minimal OSC 1.0 message sender over UDP (no external dependencies).

Used by the bridge in ``osc`` mapping mode to talk to controllers that speak
OSC natively — e.g. the DrivenByMoss Bitwig extension, which receives commands
like ``/play``, ``/stop``, ``/track/selected/volume`` on its configured UDP
port.

Message layout (OSC 1.0): address string padded to 4 bytes, type-tag string
(``,`` + ``i``/``f``/``s``) padded to 4 bytes, then 4-byte arguments.
"""
from __future__ import annotations

import socket
import struct
import threading
from typing import Callable, List, Optional, Sequence, Tuple, Union

OscValue = Union[int, float, str]


def _pad4(data: bytes) -> bytes:
    """Pad ``data`` with NUL bytes to a multiple of 4."""
    rem = len(data) % 4
    if rem:
        data += b"\x00" * (4 - rem)
    return data


def encode_message(address: str, values: Sequence[OscValue] = ()) -> bytes:
    """Encode one OSC message as bytes (address + tagged arguments)."""
    msg = _pad4(address.encode("utf-8") + b"\x00")  # NUL-terminate, then pad
    tags = ","
    payload = b""
    for v in values:
        if isinstance(v, str):
            tags += "s"
            payload += _pad4(v.encode("utf-8") + b"\x00")
        elif isinstance(v, float):
            # OSC 1.0: int32/float32 are BIG-endian ("most significant byte
            # first"). Little-endian values are read as garbage by receivers
            # such as DrivenByMoss (e.g. 103 -> 0x67000000) and discarded.
            tags += "f"
            payload += struct.pack(">f", v)
        else:
            tags += "i"
            payload += struct.pack(">i", int(v))
    return msg + _pad4(tags.encode("utf-8") + b"\x00") + payload


class OscSender:
    """Reusable UDP socket for sending OSC messages."""

    def __init__(self) -> None:
        self._sock: Optional[socket.socket] = None

    def send(self, host: str, port: int, address: str,
             *values: OscValue) -> bool:
        """Send ``address`` with optional args; False if the socket failed."""
        if not address:
            return False
        if self._sock is None:
            try:
                self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            except OSError:
                return False
        try:
            self._sock.sendto(encode_message(address, values), (host, port))
            return True
        except OSError:
            return False

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None


def _decode_at(data: bytes, pos: int = 0) -> Tuple[str, List[OscValue], int]:
    """Decode one OSC message at ``pos``; returns (address, args, next_pos)."""
    nul = data.find(b"\x00", pos)
    if nul < 0:
        raise ValueError("address not NUL-terminated")
    address = data[pos:nul].decode("utf-8", "replace")
    # The address block (NUL included) is padded to 4; the type-tag block
    # starts at the next aligned offset, where ',' sits.
    pos = -(-(nul + 1) // 4) * 4
    if pos >= len(data) or data[pos:pos + 1] != b",":
        return address, [], pos
    tags_end = data.find(b"\x00", pos)
    if tags_end < 0:
        raise ValueError("type tags not NUL-terminated")
    tags = data[pos + 1:tags_end].decode("utf-8", "replace")
    # Tag block = ',' + tags + NUL, padded to a multiple of 4.
    pos = pos + -(-(2 + len(tags)) // 4) * 4
    args: List[OscValue] = []
    for tag in tags:
        if pos + 4 > len(data):
            raise ValueError("truncated argument block")
        if tag == "i":
            # Big-endian per OSC 1.0 (network byte order).
            args.append(struct.unpack(">i", data[pos:pos + 4])[0])
            pos += 4
        elif tag == "f":
            args.append(struct.unpack(">f", data[pos:pos + 4])[0])
            pos += 4
        elif tag == "s":
            end = data.find(b"\x00", pos)
            if end < 0:
                raise ValueError("string not NUL-terminated")
            args.append(data[pos:end].decode("utf-8", "replace"))
            pos = end + 1
            pos = -(-pos // 4) * 4  # pad the string block
        elif tag in ("T", "F"):
            continue  # booleans carry no payload
        else:
            raise ValueError(f"unsupported type tag {tag!r}")
    return address, args, pos


def decode_message(data: bytes) -> Tuple[str, List[OscValue]]:
    """Decode an OSC 1.0 message into ``(address, args)``.

    Raises ``ValueError`` on malformed datagrams (truncated tags, unknown
    type tags, out-of-range offsets).
    """
    if not data:
        raise ValueError("empty datagram")
    return _decode_at(data)[:2]


def decode_messages(data: bytes) -> List[Tuple[str, List[OscValue]]]:
    """Decode a datagram, unwrapping OSC bundles.

    Senders such as DrivenByMoss batch state updates into ``#bundle``
    datagrams (header + 8-byte timetag + concatenated messages). A plain
    message decodes as a single-element list.
    """
    if not data:
        raise ValueError("empty datagram")
    address, args, pos = _decode_at(data, 0)
    if address != "#bundle":
        return [(address, args)]
    out: List[Tuple[str, List[OscValue]]] = []
    pos += 8  # bundle timetag
    while pos < len(data):
        address, args, pos = _decode_at(data, pos)
        out.append((address, args))
    return out


class OscListener:
    """Background UDP listener for incoming OSC messages.

    Used for the Moss link: the extension *sends* state (``/play {0,1}``,
    ``/record``, ``/repeat``, …) to the host/port configured in its settings;
    we bind that port and hand every decoded message to ``on_message``.
    """

    def __init__(self, port: int,
                 on_message: Callable[[str, List[OscValue]], None]) -> None:
        self.port = port
        self.on_message = on_message
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> bool:
        if self._running:
            return True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", self.port))
        except OSError:
            return False
        sock.settimeout(0.5)
        self._sock = sock
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="osc-listener")
        self._thread.start()
        return True

    def _loop(self) -> None:
        assert self._sock is not None
        while self._running:
            try:
                # 64 KB: Moss's state flushes arrive as OSC bundles well
                # over 4 KB; a too-small receive buffer raises WinError
                # 10040 and the whole flush datagram is lost.
                data, _ = self._sock.recvfrom(65536)
            except socket.timeout:
                continue
            except OSError:
                # Oversized/garbled datagram or socket teardown: skip it and
                # keep listening (the loop exits via _running on stop()).
                continue
            try:
                messages = decode_messages(data)
            except ValueError:
                continue
            for address, args in messages:
                try:
                    self.on_message(address, args)
                except Exception:
                    pass

    def stop(self) -> None:
        self._running = False
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2)
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None
