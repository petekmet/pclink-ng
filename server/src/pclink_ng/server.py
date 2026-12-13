"""The PCLink-NG server: answers the H: handler's SIO commands (DESIGN.md 3 and 4)."""

from __future__ import annotations

import logging
import struct
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .backend import Backend
from .channels import Channel, FileChannel, MemoryChannel
from .errors import CioError, Err, from_oserror
from .protocol import (
    CHANNELS,
    DEDUP,
    DEVICE_ID,
    DISK1_ID,
    MAX_READ,
    PROTO_VERSION,
    READ_DIR,
    WRITE_DIR,
    Cmd,
    Mode,
    Xio,
    data_size,
    split_aux1,
)
from .rtime import RTIME_ID
from .sio import CommandFrame, SioBus
from .xexfix import relocate

if TYPE_CHECKING:
    from .bootdisk import DiskDevice
    from .rtime import RtimeDevice

log = logging.getLogger("pclink_ng")

MENU_SPEC = b"@MENU"


_MODE_NAMES = {4: "read", 6: "dir", 7: "dir", 8: "write", 9: "append", 12: "update"}


@dataclass
class _OpenFile:
    """What an IOCB has open, for the log: name, mode and bytes moved."""

    name: str
    mode: str
    read: int = 0
    written: int = 0

    def totals(self) -> str:
        parts = [f"{n} bytes {w}" for n, w in ((self.read, "read"), (self.written, "written")) if n]
        return ", ".join(parts) or "no data"


def _result_name(result: int) -> str:
    if result in (Err.OK, Err.LAST):
        return "OK"
    try:
        return f"{Err(result).name} ({result})"
    except ValueError:
        return f"error {result}"


def _spec_text(spec: bytes) -> str:
    return spec.split(b"\x9b")[0].rstrip(b"\0").decode("latin-1")


@dataclass
class _Transaction:
    """The last executed dedup command and its answer, for replaying SIO retries."""

    key: tuple[int, int, int, bytes]
    result: Err
    reply: bytes | None


class NgServer:
    def __init__(self, bus: SioBus, roots: Mapping[int, Path | Backend], boot: DiskDevice | None = None,
                 device_id: int = DEVICE_ID, menu: Path | None = None,
                 rtime: RtimeDevice | None = None) -> None:
        self.bus = bus
        self.menu = menu  # served read-only as "@MENU" on every unit (DESIGN.md 3.10)
        self.device_id = device_id
        self.volumes: dict[int, Backend] = {n: make_backend(p) for n, p in roots.items()}
        self.boot = boot
        self.rtime = rtime
        self.channels: list[Channel | None] = [None] * CHANNELS
        self.files: list[_OpenFile | None] = [None] * CHANNELS  # log names per IOCB
        self.detail = ""  # message of the last CioError/OSError, for the log
        self.last_result: Err = Err.OK
        self.last: _Transaction | None = None
        self.query: bytes = b""

    # ------------------------------------------------------------------ loop

    def serve_forever(self, stop: threading.Event | None = None) -> None:
        while stop is None or not stop.is_set():
            frame = self.bus.next_command()
            if frame is not None:
                self.handle(frame)

    def handle(self, frame: CommandFrame) -> None:
        if self.rtime is not None and frame.device == RTIME_ID:
            self.rtime.handle(self.bus, frame)
            return
        if frame.device == DISK1_ID:
            if self.boot is not None:
                self.boot.handle(self.bus, frame)
            return
        if frame.device != self.device_id:
            return
        cmd, aux1, aux2 = frame.command, frame.aux1, frame.aux2
        size = data_size(cmd, aux2)
        if cmd not in Cmd._value2member_map_ or size == -1:
            log.warning("NAK %s", frame)
            self.bus.nak()
            return
        command = Cmd(cmd)
        self.bus.ack()

        data = b""
        if command in WRITE_DIR:
            assert size is not None
            got = self.bus.recv_frame(size)
            if got is None:
                self.bus.data_nak()
                return
            self.bus.data_ack()
            data = got

        if command in DEDUP:
            key = (cmd, aux1, aux2, data)
            if self.last is not None and self.last.key == key:
                log.debug("retry of %s, replaying", command.name)
                self._answer(command, self.last.result, self.last.reply)
                return

        iocb, unit, _ = split_aux1(aux1)
        before = self.files[iocb]
        self.detail = ""
        result, reply = self._execute(command, aux1, aux2, data, size)
        self._log(command, iocb, unit, data, reply, result, before)
        if command != Cmd.STATUS:
            self.last_result = result
        if command in DEDUP:
            self.last = _Transaction(key, result, reply)
        self._answer(command, result, reply)

    def _answer(self, command: Cmd, result: Err, reply: bytes | None) -> None:
        if command in READ_DIR:
            self.bus.complete()
            self.bus.send_frame(reply or b"")
            if command == Cmd.POLL and self.bus.hs_baud is not None:
                self.bus.set_speed(self.bus.hs_baud)
        elif result == Err.OK:
            self.bus.complete()
        else:
            self.bus.error()

    # ------------------------------------------------------------------ commands

    def _execute(self, cmd: Cmd, aux1: int, aux2: int, data: bytes, size: int | None) -> tuple[Err, bytes | None]:
        iocb, unit, _ = split_aux1(aux1)
        try:
            if cmd == Cmd.HELLO:
                return Err.OK, self._hello()
            if cmd == Cmd.STATUS:
                return Err.OK, bytes((self.last_result, 0, PROTO_VERSION, 0))
            if cmd == Cmd.POLL:
                return Err.OK, bytes((self.bus.speed_index(),))
            if cmd == Cmd.READ:
                return self._read(iocb, aux2)
            if cmd == Cmd.TELL:
                return self._tell(iocb)
            if cmd == Cmd.QUERY:
                assert size is not None
                body = bytes((Err.OK, len(self.query))) + self.query
                return Err.OK, body[:size].ljust(size, b"\0")
            if cmd == Cmd.OPEN:
                self._open(iocb, unit, data)
            elif cmd == Cmd.CLOSE:
                self._close(iocb)
            elif cmd == Cmd.WRITE:
                self._channel(iocb).write(data)
            elif cmd == Cmd.SEEK:
                whence, offset = struct.unpack("<Bi", data)
                self._channel(iocb).seek(whence, offset)
            elif cmd == Cmd.SPECIAL:
                self._special(unit, data)
            return Err.OK, None
        except CioError as e:
            self.detail = e.why
            return e.code, self._error_reply(cmd, e.code, aux2, size)
        except OSError as e:
            self.detail = str(e)
            code = from_oserror(e)
            return code, self._error_reply(cmd, code, aux2, size)

    def _log(self, cmd: Cmd, iocb: int, unit: int, data: bytes, reply: bytes | None,
             result: Err, before: _OpenFile | None) -> None:
        """One line per call: what, on which IOCB and file, and how it went.

        -v (INFO) shows OPEN, CLOSE (with byte totals), XIO and every error;
        -vv (DEBUG) also every READ, WRITE, SEEK, TELL and STATUS."""
        dev = f"H{unit or 1}:"
        ok = result in (Err.OK, Err.LAST)
        if cmd == Cmd.READ and reply is not None and reply[0] in (Err.OK, Err.LAST, Err.EOF):
            if before is not None:
                before.read += reply[1]
            result, ok = Err(reply[0]), True
        elif cmd == Cmd.READ and reply is not None:
            result, ok = Err(reply[0]) if reply[0] in Err._value2member_map_ else result, False
        if cmd == Cmd.WRITE and ok and before is not None:
            before.written += len(data)

        name = before.name if before is not None else "(not open)"
        level = logging.INFO
        if cmd == Cmd.OPEN:
            mode = _MODE_NAMES.get(data[0], f"mode {data[0]}") if data else "?"
            name = dev + _spec_text(data[2:])
            if ok:
                self.files[iocb] = _OpenFile(name, mode)
            text = f"#{iocb} {name} ({mode})"
        elif cmd == Cmd.CLOSE:
            self.files[iocb] = None
            text = f"#{iocb} {name}" + (f" ({before.totals()})" if before is not None else "")
        elif cmd == Cmd.SPECIAL and len(data) >= 3:
            try:
                xio = Xio(data[0]).name
            except ValueError:
                xio = str(data[0])
            text = f"XIO {xio} {dev}{_spec_text(data[3:])}"
        elif cmd == Cmd.HELLO:
            self.files = [None] * CHANNELS
            text = "(Atari reset or booted: all channels closed)"
        elif cmd in (Cmd.READ, Cmd.WRITE):
            n = reply[1] if cmd == Cmd.READ and reply is not None and ok else len(data)
            text = f"#{iocb} {name} {n} bytes"
            level = logging.DEBUG
        else:
            text = f"#{iocb} {name}" if before is not None else ""
            level = logging.DEBUG
        if not ok:
            level = logging.INFO
        outcome = _result_name(result) + (f": {self.detail}" if self.detail and not ok else "")
        log.log(level, "%-7s %s -> %s", cmd.name, text, outcome)

    @staticmethod
    def _error_reply(cmd: Cmd, code: Err, aux2: int, size: int | None) -> bytes | None:
        """Read-direction commands still answer with a frame; byte 0 is the result."""
        if cmd in READ_DIR and size:
            return bytes((code,)).ljust(size, b"\0")
        return None

    def _hello(self) -> bytes:
        self.close_all()
        self.last = None
        units = sum(1 << n for n in self.volumes)
        return b"NG" + bytes((PROTO_VERSION, MAX_READ, units & 0xFF, units >> 8, 0, 0))

    def _volume(self, unit: int) -> Backend:
        vol = self.volumes.get(unit or 1)
        if vol is None:
            raise CioError(Err.BAD_UNIT, f"H{unit}: not served")
        return vol

    def _channel(self, iocb: int) -> Channel:
        ch = self.channels[iocb]
        if ch is None:
            raise CioError(Err.NOT_OPEN, f"iocb {iocb}")
        return ch

    def _open(self, iocb: int, unit: int, data: bytes) -> None:
        if len(data) < 2:
            raise CioError(Err.BAD_NAME, "short OPEN frame")
        mode, aux2, spec = data[0], data[1], data[2:]
        if mode == Mode.DIR | 1:  # DOS 2.x DUP opens the directory with 7
            mode = Mode.DIR
        vol = self._volume(unit)
        if self.channels[iocb] is not None:  # the Atari lost track (e.g. RESET without HELLO)
            self._close(iocb)
        ch: Channel
        if mode == Mode.READ and spec.upper() == MENU_SPEC:
            if self.menu is None:
                raise CioError(Err.NOT_FOUND, "no --menu")
            ch = FileChannel(unit, self.menu, mode)
        else:
            ch = vol.open(unit, mode, aux2, spec)
            if mode == Mode.READ and aux2:  # the handler's loader: aux2 = its first page
                ch = self._for_loader(ch, unit, aux2)
        self.channels[iocb] = ch

    @staticmethod
    def _for_loader(ch: Channel, unit: int, handler_page: int) -> Channel:
        """Serve an XEX so that it loads around the handler (xexfix)."""
        parts: list[bytes] = []
        while True:
            chunk, result = ch.read(4096)
            parts.append(chunk)
            if result != Err.OK or not chunk:
                break
        ch.close()
        data = b"".join(parts)
        return MemoryChannel(unit, relocate(data, handler_page), readable=True)

    def _close(self, iocb: int) -> None:
        ch = self.channels[iocb]
        self.channels[iocb] = None
        if ch is not None:
            ch.close()

    def close_all(self) -> None:
        for i in range(CHANNELS):
            try:
                self._close(i)
            except (CioError, OSError) as e:  # a disk-full commit on HELLO: log, carry on
                log.warning("closing channel %d: %s", i, e)

    def _read(self, iocb: int, n: int) -> tuple[Err, bytes]:
        data, result = self._channel(iocb).read(n)
        return Err.OK, bytes((result, len(data))) + data.ljust(n, b"\0")

    def _tell(self, iocb: int) -> tuple[Err, bytes]:
        pos, length = self._channel(iocb).tell()
        return Err.OK, struct.pack("<BII", Err.OK, pos & 0xFFFFFFFF, length & 0xFFFFFFFF)

    # ------------------------------------------------------------------ XIO

    def _special(self, unit: int, data: bytes) -> None:
        if len(data) < 3:
            raise CioError(Err.BAD_NAME, "short SPECIAL frame")
        code, _ax1, _ax2, spec = data[0], data[1], data[2], data[3:]
        vol = self._volume(unit)
        self.query = b""
        if code == Xio.GETCWD:
            self.query = vol.getcwd().encode("latin-1", "replace")
        elif code == Xio.DFREE:
            free, total = vol.free_kb()
            self.query = struct.pack("<II", min(free, 0xFFFFFFFF), min(total, 0xFFFFFFFF))
        else:
            self.query = vol.special(code, spec)


def make_backend(root: Path | Backend) -> Backend:
    """A host directory, or a DOS 2.x disk for a ``.atr`` file."""
    if not isinstance(root, Path):
        return root
    if root.suffix.lower() == ".atr":
        from .atr import AtrVolume

        return AtrVolume.open_image(root)
    from .vfs import Volume

    return Volume(root)
