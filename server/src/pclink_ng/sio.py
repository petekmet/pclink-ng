"""SIO transport and framing layer.

Forked from pclink-server (``pclink_server/sio.py``).  The only change is that a
``SioBus`` answers a set of device ids, so one server can be ``H:`` ($6E) and,
with ``--boot``, D1: ($31) at the same time.

The Atari SIO bus is a half-duplex, 8N1 serial line shared by every peripheral.
The computer starts each transaction by pulling the ``/COMMAND`` line low and
sending a 5-byte *command frame*::

    offset  size  field
    ------  ----  ----------------------------------------------
      0      1    DDEVIC+DUNIT-1  device id ($6E for PCLink-NG)
      1      1    DCOMND          command byte ('P', 'R', 'S', '?')
      2      1    DAUX1           auxiliary byte 1
      3      1    DAUX2           auxiliary byte 2
      4      1    checksum of bytes 0..3

``/COMMAND`` is released after the last byte.  The addressed device then answers:

* ``'A'`` (ACK, $41) or ``'N'`` (NAK, $4E) to the command frame, within t2 (<16 ms);
* for a write, the Atari sends a data frame (data + checksum) and the device
  answers ``'A'``/``'N'`` again;
* ``'C'`` (COMPLETE, $43) or ``'E'`` (ERROR, $45) once the operation is done;
* for a read, the device sends a data frame (data + checksum) right after ``'C'``.

A device must stay silent for frames addressed to another device id, and it must
also stay silent for frames with a bad checksum (the Atari simply retries).

The checksum is an 8-bit sum with end-around carry: every byte is added, and any
carry out of bit 7 is added back into bit 0.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from collections.abc import Iterable
from typing import Protocol

log = logging.getLogger("pclink_ng.sio")

ACK = 0x41  # 'A'
NAK = 0x4E  # 'N'
COMPLETE = 0x43  # 'C'
ERROR = 0x45  # 'E'

#: POKEY clock used to turn a divisor index into a baud rate (NTSC; PAL is 1773447).
POKEY_CLOCK_NTSC = 1789790
#: POKEY divisor index of standard 19200-baud SIO (19040 baud exactly).
STANDARD_SPEED_INDEX = 0x28
STANDARD_BAUD = 19200


def sio_checksum(data: bytes | bytearray) -> int:
    """Return the Atari SIO checksum of ``data``.

    The sum is folded until it fits a byte, which is the same as adding each carry
    back in as it happens (what the OS ROM does with ``ADC``)::

        >>> sio_checksum(b"\\xff\\x01")
        1
    """
    total = sum(data)
    while total > 0xFF:
        total = (total & 0xFF) + (total >> 8)
    return total


def divisor_to_baud(index: int, clock: int = POKEY_CLOCK_NTSC) -> int:
    """Baud rate for a POKEY divisor index: ``clock / (2 * (index + 7))``."""
    return round(clock / (2 * (index + 7)))


def hexdump(data: bytes | bytearray, width: int = 16) -> str:
    """Format ``data`` as a classic offset / hex / ASCII dump."""
    lines = []
    for off in range(0, len(data), width):
        chunk = data[off : off + width]
        hexpart = " ".join(f"{b:02X}" for b in chunk)
        text = "".join(chr(b) if 0x20 <= b < 0x7F else "." for b in chunk)
        lines.append(f"{off:04X}  {hexpart:<{width * 3}} {text}")
    return "\n".join(lines) if lines else "(empty)"


@dataclass(frozen=True)
class CommandFrame:
    """A decoded 5-byte SIO command frame (checksum already verified)."""

    device: int
    command: int
    aux1: int
    aux2: int

    SIZE = 5

    @classmethod
    def parse(cls, raw: bytes | bytearray) -> CommandFrame | None:
        """Decode a raw frame; ``None`` if the length or checksum is wrong."""
        if len(raw) != cls.SIZE or sio_checksum(raw[:4]) != raw[4]:
            return None
        return cls(raw[0], raw[1], raw[2], raw[3])

    def pack(self) -> bytes:
        body = bytes((self.device, self.command, self.aux1, self.aux2))
        return body + bytes((sio_checksum(body),))

    def __str__(self) -> str:
        c = chr(self.command) if 0x20 <= self.command < 0x7F else "?"
        return (
            f"dev=${self.device:02X} cmd=${self.command:02X}('{c}') "
            f"aux1=${self.aux1:02X} aux2=${self.aux2:02X}"
        )


class Transport(Protocol):
    """What the SIO layer needs from a serial port (real or simulated)."""

    def read(self, size: int, timeout: float) -> bytes:
        """Read up to ``size`` bytes, waiting at most ``timeout`` seconds in total."""
        ...

    def write(self, data: bytes) -> None:
        """Queue ``data`` for transmission."""
        ...

    def drain(self) -> None:
        """Block until everything written has left the UART."""
        ...

    def flush_input(self) -> None:
        """Discard bytes already received."""
        ...

    def command_asserted(self) -> bool | None:
        """``True`` while the Atari holds /COMMAND low, ``None`` without a command line."""
        ...

    def set_baudrate(self, baud: int) -> None: ...


@dataclass
class Timing:
    """SIO turnaround delays, in seconds.

    ``t2``: end of command frame (or of a data frame) to our ACK.  The Atari
    accepts 0-16 ms; a little slack helps slow USB adapters settle.
    ``t5``: ACK (or data ACK) to COMPLETE.  The OS needs at least ~250 us, but
    over USB serial 300 us lost an occasional COMPLETE or data frame; 1.5 ms
    (with 3 ms before data) ran 700 calls without a retry on real hardware.
    ``data``: COMPLETE to the first byte of a read data frame.  The OS resets
    POKEY's receiver after reading COMPLETE, so a data byte already arriving then
    is lost and the read times out.  Over USB serial that happens whenever
    COMPLETE and the frame share a USB packet; 1.5 ms (about 3 byte times at
    19200) helped; 3 ms together with t5 = 1.5 ms cured it.
    ``poll``: how often the command line is sampled while idle.
    """

    t2: float = 0.0008
    t5: float = 0.0015
    data: float = 0.003
    poll: float = 0.0002

    @classmethod
    def none(cls) -> Timing:
        """No delays at all, for simulated transports in tests."""
        return cls(0.0, 0.0, 0.0, 0.0005)


def _pause(seconds: float) -> None:
    """Sleep precisely for short SIO delays (``time.sleep`` can overshoot by ~1 ms)."""
    if seconds <= 0:
        return
    end = time.perf_counter() + seconds
    if seconds > 0.002:
        time.sleep(seconds - 0.001)
    while time.perf_counter() < end:
        pass


class SioBus:
    """One peripheral's view of the SIO bus: waits for frames, sends replies.

    ``command_line`` selects how a command frame is found:

    * when the transport has a command line (``command_asserted`` returns a bool),
      the receive buffer is flushed when /COMMAND goes low and exactly five bytes
      are read while it is held;
    * without one (``None``), bytes are scanned for any 5-byte window whose
      checksum is valid and whose device id is ours (software framing).  This is a
      fallback: a data frame for another device can in rare cases look like one.

    ``hs_index`` enables high-speed SIO: the ``'?'`` poll reports it and the bus
    alternates between standard and high speed when it sees garbled frames.
    """

    def __init__(
        self,
        transport: Transport,
        device_ids: int | Iterable[int],
        timing: Timing | None = None,
        baud: int = STANDARD_BAUD,
        hs_index: int | None = None,
    ) -> None:
        self.t = transport
        self.device_ids = frozenset((device_ids,) if isinstance(device_ids, int) else device_ids)
        self.timing = timing or Timing()
        self.std_baud = baud
        self.hs_index = hs_index
        self.hs_baud = divisor_to_baud(hs_index) if hs_index is not None else None
        self.baud = baud
        self._soft_buf = bytearray()

    # ------------------------------------------------------------------ receive

    def next_command(self, timeout: float = 0.5) -> CommandFrame | None:
        """Wait up to ``timeout`` for a valid frame addressed to us."""
        if self.t.command_asserted() is None:
            return self._next_command_soft(timeout)
        return self._next_command_line(timeout)

    def _next_command_line(self, timeout: float) -> CommandFrame | None:
        deadline = time.monotonic() + timeout
        while not self.t.command_asserted():
            if time.monotonic() > deadline:
                return None
            time.sleep(self.timing.poll)  # sleeping, not spinning, keeps an idle server cheap
        # /COMMAND just went low: anything already buffered is stale.  The Atari waits
        # t0 (750-1600 us) before the first byte, which covers our polling latency.
        self.t.flush_input()
        raw = bytearray()
        limit = time.monotonic() + self._frame_timeout(CommandFrame.SIZE) + 0.02
        # Collect bytes while /COMMAND is held, then a little after its release (t1),
        # and keep the last five: that tolerates a stray byte caught by the flush.
        while time.monotonic() < limit:
            raw += self.t.read(CommandFrame.SIZE, 0.001)
            if not self.t.command_asserted() and len(raw) >= CommandFrame.SIZE:
                break
        return self._accept(bytes(raw[-CommandFrame.SIZE :]))

    def _next_command_soft(self, timeout: float) -> CommandFrame | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = self.t.read(1, min(0.05, max(0.0, deadline - time.monotonic())))
            if not chunk:
                continue
            self._soft_buf += chunk
            del self._soft_buf[:-CommandFrame.SIZE]
            if len(self._soft_buf) < CommandFrame.SIZE:
                continue
            frame = CommandFrame.parse(self._soft_buf)
            if frame is not None and frame.device in self.device_ids:
                self._soft_buf.clear()
                log.debug("cmd  <- %s", hexdump(frame.pack()))
                return frame
        return None

    def _accept(self, raw: bytes) -> CommandFrame | None:
        if raw:
            log.debug("cmd  <- %s", hexdump(raw))
        frame = CommandFrame.parse(raw)
        if frame is None:
            if raw:
                log.debug("bad command frame (%d bytes), ignored", len(raw))
                self._toggle_speed()
            return None
        if frame.device not in self.device_ids:
            return None  # someone else's frame: never answer it
        return frame

    def _toggle_speed(self) -> None:
        if self.hs_baud is None:
            return
        self.set_speed(self.std_baud if self.baud != self.std_baud else self.hs_baud)

    def set_speed(self, baud: int) -> None:
        if baud != self.baud:
            log.info("switching to %d baud", baud)
            self.baud = baud
            self.t.set_baudrate(baud)

    def speed_index(self) -> int:
        """POKEY divisor the Atari should use for high speed ('?' poll reply)."""
        return self.hs_index if self.hs_index is not None else STANDARD_SPEED_INDEX

    def _frame_timeout(self, size: int) -> float:
        return size * 10 / self.baud * 1.5 + 0.05

    # ------------------------------------------------------------------ replies

    def _byte(self, value: int, delay: float, name: str) -> None:
        _pause(delay)
        self.t.write(bytes((value,)))
        self.t.drain()
        log.debug("%-4s ->", name)

    def ack(self) -> None:
        """ACK the command frame."""
        self._byte(ACK, self.timing.t2, "ACK")

    def nak(self) -> None:
        """NAK the command frame."""
        self._byte(NAK, self.timing.t2, "NAK")

    def data_ack(self) -> None:
        """ACK a data frame received from the Atari."""
        self._byte(ACK, self.timing.t2, "DACK")

    def data_nak(self) -> None:
        """NAK a data frame received from the Atari (bad checksum or short)."""
        self._byte(NAK, self.timing.t2, "DNAK")

    def complete(self) -> None:
        self._byte(COMPLETE, self.timing.t5, "CMPL")

    def error(self) -> None:
        self._byte(ERROR, self.timing.t5, "ERR")

    def send_frame(self, data: bytes) -> None:
        """Send a data frame: ``data`` followed by its checksum."""
        _pause(self.timing.data)
        frame = bytes(data) + bytes((sio_checksum(data),))
        self.t.write(frame)
        self.t.drain()
        log.debug("data -> %d bytes\n%s", len(data), hexdump(frame))

    def recv_frame(self, size: int) -> bytes | None:
        """Receive a ``size``-byte data frame; ``None`` if short or the checksum fails."""
        raw = self.t.read(size + 1, self._frame_timeout(size + 1))
        log.debug("data <- %d bytes\n%s", len(raw), hexdump(raw))
        if len(raw) != size + 1 or sio_checksum(raw[:size]) != raw[size]:
            return None
        return raw[:size]


class SerialTransport:
    """``Transport`` over a real serial port, using pyserial.

    ``command_line`` is the modem-status input wired to SIO /COMMAND: ``"ri"``
    (the usual SIO2PC wiring), ``"dsr"``, ``"cts"``, ``"cd"``, or ``"none"`` for
    software framing.  Level shifters invert the signal, so a low /COMMAND reads as
    an *active* modem line; ``invert`` flips that for adapters that do not invert.
    """

    LINES = ("ri", "dsr", "cts", "cd")

    def __init__(self, port: str, baud: int, command_line: str = "ri", invert: bool = False) -> None:
        import serial  # imported here so tests do not need pyserial

        if command_line != "none" and command_line not in self.LINES:
            raise ValueError(f"unknown command line {command_line!r}")
        self._line = command_line
        self._invert = invert
        self._port = serial.Serial(port, baud, bytesize=8, parity="N", stopbits=1, timeout=0)

    def read(self, size: int, timeout: float) -> bytes:
        self._port.timeout = timeout
        data: bytes = self._port.read(size)
        return data

    def write(self, data: bytes) -> None:
        self._port.write(data)

    def drain(self) -> None:
        self._port.flush()

    def flush_input(self) -> None:
        self._port.reset_input_buffer()

    def command_asserted(self) -> bool | None:
        if self._line == "none":
            return None
        level = bool(getattr(self._port, self._line))
        return level != self._invert

    def set_baudrate(self, baud: int) -> None:
        self._port.baudrate = baud

    def close(self) -> None:
        self._port.close()
