"""An in-memory serial cable (copied from pclink-server), so the server can be tested without hardware.

``LoopbackCable`` joins two ends: ``server`` implements :class:`~pclink_ng.sio.Transport`
for the server, ``atari`` is what a simulated Atari (see
:mod:`pclink_ng.client`) drives, including the /COMMAND line.
"""

from __future__ import annotations

import threading
import time


class _Pipe:
    """One direction of the cable: a byte buffer with a blocking read."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._cv = threading.Condition()

    def write(self, data: bytes) -> None:
        with self._cv:
            self._buf += data
            self._cv.notify_all()

    def read(self, size: int, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        with self._cv:
            while len(self._buf) < size:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cv.wait(left)
            out = bytes(self._buf[:size])
            del self._buf[:size]
            return out

    def clear(self) -> None:
        with self._cv:
            self._buf.clear()


class LoopbackCable:
    """Two connected ends.  ``command_line=False`` simulates an adapter without one."""

    def __init__(self, command_line: bool = True) -> None:
        self.to_server = _Pipe()
        self.to_atari = _Pipe()
        self.has_command_line = command_line
        self.command = False
        self.seen = threading.Event()  # set when the server has noticed /COMMAND
        self.server = ServerEnd(self)
        self.atari = AtariEnd(self)


class ServerEnd:
    """The peripheral's side; implements the ``Transport`` protocol."""

    def __init__(self, cable: LoopbackCable) -> None:
        self.c = cable
        self.baud = 19200

    def read(self, size: int, timeout: float) -> bytes:
        return self.c.to_server.read(size, timeout)

    def write(self, data: bytes) -> None:
        self.c.to_atari.write(data)

    def drain(self) -> None:
        pass

    def flush_input(self) -> None:
        self.c.to_server.clear()

    def command_asserted(self) -> bool | None:
        if not self.c.has_command_line:
            return None
        if self.c.command:
            self.c.seen.set()
        return self.c.command

    def set_baudrate(self, baud: int) -> None:
        self.baud = baud


class AtariEnd:
    """The computer's side of the cable."""

    def __init__(self, cable: LoopbackCable) -> None:
        self.c = cable

    def send_command(self, frame: bytes) -> None:
        """Pull /COMMAND low, send the 5-byte frame, release /COMMAND.

        Like the real t0 delay, the frame is only sent once the server has seen
        the line go low (so its input flush cannot eat the frame)."""
        if self.c.has_command_line:
            self.c.seen.clear()
            self.c.command = True
            if not self.c.seen.wait(2.0):
                raise TimeoutError("server never sampled /COMMAND")
        self.c.to_server.write(frame)
        self.c.command = False

    def write(self, data: bytes) -> None:
        self.c.to_server.write(data)

    def read(self, size: int, timeout: float = 2.0) -> bytes:
        return self.c.to_atari.read(size, timeout)
