"""A simulated H: handler: the Atari side of the protocol, in Python.

The tests drive the server with it over a :class:`~pclink_ng.transport.LoopbackCable`,
and it doubles as an executable reference for what ``handler/src/hng.asm`` sends.
It mirrors the handler's rules: the toggle bit flips before every dedup command
(and only those), and an ``E`` answer is followed by ``S`` to fetch the result.
"""

from __future__ import annotations

import struct

from .protocol import (
    DEDUP,
    DEVICE_ID,
    DIR_MACHINE,
    EOL,
    HELLO_SIZE,
    PROTO_VERSION,
    SEEK_SIZE,
    STATUS_SIZE,
    TELL_SIZE,
    Cmd,
    Mode,
    Whence,
    Xio,
    pack_aux1,
)
from .sio import ACK, COMPLETE, ERROR, NAK, CommandFrame, sio_checksum
from .transport import AtariEnd


class SioError(Exception):
    """The device NAKed, stayed silent, or sent a bad frame."""


class AtariHandler:
    def __init__(self, port: AtariEnd, device: int = DEVICE_ID) -> None:
        self.port = port
        self.device = device
        self.toggle = False
        self._last: tuple[int, int, int, bytes | int] | None = None

    # ------------------------------------------------------------- raw SIO

    def _byte(self) -> int:
        got = self.port.read(1)
        if not got:
            raise SioError("device timeout")
        return got[0]

    def _command(self, cmd: int, aux1: int, aux2: int, device: int | None = None) -> None:
        self.port.send_command(CommandFrame(device or self.device, cmd, aux1, aux2).pack())
        b = self._byte()
        if b == NAK:
            raise SioError("command NAK")
        if b != ACK:
            raise SioError(f"expected ACK, got ${b:02X}")

    def _done(self) -> int:
        """Wait for COMPLETE/ERROR; on ERROR ask STATUS for the real result."""
        b = self._byte()
        if b == COMPLETE:
            return 1
        if b == ERROR:
            return self.status()[0]
        raise SioError(f"expected COMPLETE or ERROR, got ${b:02X}")

    def _frame(self, size: int) -> bytes:
        b = self._byte()
        if b != COMPLETE:
            raise SioError(f"expected COMPLETE before data, got ${b:02X}")
        raw = self.port.read(size + 1)
        if len(raw) != size + 1 or sio_checksum(raw[:size]) != raw[size]:
            raise SioError(f"bad data frame {raw!r}")
        return raw[:size]

    def sio_write(self, cmd: int, aux1: int, data: bytes, checksum: int | None = None) -> int:
        self._last = (cmd, aux1, len(data) & 0xFF, data)
        self._command(cmd, aux1, len(data) & 0xFF)
        cs = sio_checksum(data) if checksum is None else checksum
        self.port.write(data + bytes((cs,)))
        b = self._byte()
        if b == NAK:
            raise SioError("data NAK")
        if b != ACK:
            raise SioError(f"expected data ACK, got ${b:02X}")
        return self._done()

    def sio_none(self, cmd: int, aux1: int) -> int:
        self._last = (cmd, aux1, 0, 0)
        self._command(cmd, aux1, 0)
        return self._done()

    def sio_read(self, cmd: int, aux1: int, aux2: int, size: int) -> bytes:
        self._last = (cmd, aux1, aux2, size)
        self._command(cmd, aux1, aux2)
        return self._frame(size)

    def retry(self) -> int | bytes:
        """Send the previous transaction again, byte for byte (an OS SIO retry)."""
        assert self._last is not None
        cmd, aux1, aux2, payload = self._last
        if isinstance(payload, bytes):
            return self.sio_write(cmd, aux1, payload)
        if payload == 0:
            return self.sio_none(cmd, aux1)
        return self.sio_read(cmd, aux1, aux2, payload)

    def aux(self, cmd: Cmd, iocb: int = 0, unit: int = 1) -> int:
        if cmd in DEDUP:
            self.toggle = not self.toggle
        return pack_aux1(iocb, unit, self.toggle)

    # ------------------------------------------------------------- protocol

    def status(self) -> bytes:
        return self.sio_read(Cmd.STATUS, 0, 0, STATUS_SIZE)

    def hello(self) -> bytes:
        self.toggle = False
        return self.sio_read(Cmd.HELLO, PROTO_VERSION, 0, HELLO_SIZE)

    def open(self, iocb: int, mode: int, spec: str, aux2: int = 0, unit: int = 1) -> int:
        data = bytes((mode, aux2)) + spec.encode("latin-1")
        return self.sio_write(Cmd.OPEN, self.aux(Cmd.OPEN, iocb, unit), data)

    def close(self, iocb: int, unit: int = 1) -> int:
        return self.sio_none(Cmd.CLOSE, self.aux(Cmd.CLOSE, iocb, unit))

    def read(self, iocb: int, n: int = 128) -> tuple[int, bytes]:
        reply = self.sio_read(Cmd.READ, self.aux(Cmd.READ, iocb), n, n + 2)
        return reply[0], reply[2 : 2 + reply[1]]

    def write(self, iocb: int, data: bytes) -> int:
        return self.sio_write(Cmd.WRITE, self.aux(Cmd.WRITE, iocb), data)

    def seek(self, iocb: int, offset: int, whence: Whence = Whence.SET) -> int:
        data = struct.pack("<Bi", whence, offset)
        assert len(data) == SEEK_SIZE
        return self.sio_write(Cmd.SEEK, self.aux(Cmd.SEEK, iocb), data)

    def tell(self, iocb: int) -> tuple[int, int, int]:
        reply = self.sio_read(Cmd.TELL, self.aux(Cmd.TELL, iocb), 0, TELL_SIZE)
        result, pos, length = struct.unpack("<BII", reply)
        return result, pos, length

    def special(self, code: int, spec: str = "", unit: int = 1, iocb: int = 1,
                ax1: int = 0, ax2: int = 0) -> int:
        data = bytes((code, ax1, ax2)) + spec.encode("latin-1")
        return self.sio_write(Cmd.SPECIAL, self.aux(Cmd.SPECIAL, iocb, unit), data)

    def query(self, n: int = 64) -> tuple[int, bytes]:
        reply = self.sio_read(Cmd.QUERY, 0, n & 0xFF, n)
        return reply[0], reply[2 : 2 + reply[1]]

    # ------------------------------------------------------------- CIO-level helpers

    def read_file(self, spec: str, iocb: int = 1, block: int = 128) -> bytes:
        err = self.open(iocb, Mode.READ, spec)
        if err != 1:
            raise SioError(f"open {spec!r} failed with {err}")
        out = b""
        while True:
            result, data = self.read(iocb, block)
            out += data
            if result != 1:
                break
        self.close(iocb)
        return out

    def write_file(self, spec: str, data: bytes, iocb: int = 1, block: int = 128,
                   mode: int = Mode.WRITE) -> int:
        err = self.open(iocb, mode, spec)
        if err != 1:
            return err
        for i in range(0, len(data), block):
            err = self.write(iocb, data[i : i + block])
            if err != 1:
                return err
        return self.close(iocb)

    def listing(self, spec: str = "", machine: bool = False, iocb: int = 2) -> list[str]:
        err = self.open(iocb, Mode.DIR, spec, DIR_MACHINE if machine else 0)
        if err != 1:
            raise SioError(f"directory open failed with {err}")
        text = b""
        while True:
            result, data = self.read(iocb)
            text += data
            if result != 1:
                break
        self.close(iocb)
        return [line.decode("latin-1") for line in text.split(bytes((EOL,)))[:-1]]

    def getcwd(self, unit: int = 1) -> str:
        err = self.special(Xio.GETCWD, unit=unit)
        if err != 1:
            raise SioError(f"GETCWD failed with {err}")
        return self.query()[1].decode("latin-1")
