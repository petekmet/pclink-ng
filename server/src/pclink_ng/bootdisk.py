"""Optional D1: emulation, and an ATR writer.

Two kinds of D1: (``--boot``):

* :class:`BootDisk`: the handler's boot build (``handler/build/hng.boot``), a
  standard boot record whose byte 1 is the number of 128-byte sectors the OS
  loads.  Read-only; only drive status and sector reads (DESIGN.md 4.3).
* :class:`AtrDisk`: a whole ATR image as a read/write drive, so a real DOS
  (e.g. DOS 2.5 with the handler as AUTORUN.SYS) boots from the host.

Usage as a tool: ``python -m pclink_ng.bootdisk hng.boot hng.atr``.
"""

from __future__ import annotations

import sys
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from .sio import CommandFrame, SioBus

if TYPE_CHECKING:
    from .atr import AtrImage

log = logging.getLogger("pclink_ng")

SECTOR = 128
ATR_MAGIC = 0x0296
#: Size of the ATR we write: a single-density 720-sector disk.
ATR_SECTORS = 720


def load_image(path: Path) -> bytes:
    data = path.read_bytes()
    if len(data) < 6:
        raise ValueError(f"{path} is too short for a boot record")
    sectors = data[1] or 256
    if len(data) > sectors * SECTOR:
        raise ValueError(f"{path}: boot record says {sectors} sectors, file has {len(data)} bytes")
    return data.ljust(-(-len(data) // SECTOR) * SECTOR, b"\0")


class BootDisk:
    """Answers D1: status and read-sector commands from an in-memory image."""

    def __init__(self, image: bytes) -> None:
        self.image = image

    def sector(self, n: int) -> bytes:
        off = (n - 1) * SECTOR
        return self.image[off : off + SECTOR].ljust(SECTOR, b"\0")

    def handle(self, bus: SioBus, frame: CommandFrame) -> None:
        if frame.command == 0x53:  # 'S' drive status: no error, single density, timeout $E0
            bus.ack()
            bus.complete()
            bus.send_frame(bytes((0x10, 0xFF, 0xE0, 0x00)))
        elif frame.command == 0x52:  # 'R' read sector
            n = frame.aux1 | frame.aux2 << 8
            bus.ack()
            if 1 <= n <= ATR_SECTORS:
                bus.complete()
                bus.send_frame(self.sector(n))
            else:
                bus.error()
                bus.send_frame(bytes(SECTOR))
        else:
            bus.nak()  # write, format, ...: this disk is read-only


class DiskDevice(Protocol):
    def handle(self, bus: SioBus, frame: CommandFrame) -> None: ...


class AtrDisk:
    """An ATR image as D1:, the way a 1050 / XF551 answers.

    Commands: status, read, write (with and without verify), format (single,
    double: whole disk zeroed), format enhanced density, read/write PERCOM.
    Every write goes to the image file at once.
    """

    # drive status byte 0
    ST_WRITE_PROTECT = 0x08
    ST_DOUBLE = 0x20
    ST_ENHANCED = 0x80

    def __init__(self, image: AtrImage) -> None:
        self.image = image

    @property
    def enhanced(self) -> bool:
        return self.image.sector_size == 128 and self.image.sector_count == 1040

    def _size(self, n: int) -> int:
        return 128 if n <= 3 else self.image.sector_size

    def _status(self) -> bytes:
        st = 0
        if self.image.read_only:
            st |= self.ST_WRITE_PROTECT
        if self.image.sector_size == 256:
            st |= self.ST_DOUBLE
        if self.enhanced:
            st |= self.ST_ENHANCED
        return bytes((st, 0xFF, 0xE0, 0x00))

    def _percom(self) -> bytes:
        img = self.image
        per_track = 26 if self.enhanced else 18
        tracks = max(1, img.sector_count // per_track) if img.sector_count in (720, 1040) else 1
        if tracks == 1:
            per_track = img.sector_count
        mfm = 4 if img.sector_size == 256 or self.enhanced else 0
        return bytes((
            tracks, 0, per_track >> 8, per_track & 0xFF, 0, mfm,
            img.sector_size >> 8, img.sector_size & 0xFF, 0xFF, 0, 0, 0,
        ))

    def _format(self, bus: SioBus, enhanced: bool) -> None:
        bus.ack()
        if self.image.read_only or enhanced != self.enhanced:
            bus.error()
            bus.send_frame(b"\xff" * self._size(4))
            return
        for n in range(1, self.image.sector_count + 1):
            self.image.write_sector(n, b"")
        self.image.flush()
        bus.complete()
        bus.send_frame(b"\xff" * self._size(4))  # bad-sector list: none

    def handle(self, bus: SioBus, frame: CommandFrame) -> None:
        cmd = frame.command
        n = frame.aux1 | frame.aux2 << 8
        valid = 1 <= n <= self.image.sector_count
        if cmd == 0x53:  # 'S' status
            bus.ack()
            bus.complete()
            bus.send_frame(self._status())
        elif cmd == 0x52:  # 'R' read sector
            bus.ack()
            if valid:
                bus.complete()
                bus.send_frame(self.image.read_sector(n))
            else:
                bus.error()
                bus.send_frame(bytes(self._size(max(n, 4))))
        elif cmd in (0x57, 0x50):  # 'W' write with verify, 'P' put
            size = self._size(n if valid else 4)
            bus.ack()
            data = bus.recv_frame(size)
            if data is None:
                bus.data_nak()
                return
            bus.data_ack()
            if not valid or self.image.read_only:
                bus.error()
                return
            self.image.write_sector(n, data)
            self.image.flush()
            bus.complete()
        elif cmd == 0x21:  # '!' format
            self._format(bus, enhanced=False)
        elif cmd == 0x22:  # '"' format enhanced density (1050)
            self._format(bus, enhanced=True)
        elif cmd == 0x4E:  # 'N' read PERCOM block
            bus.ack()
            bus.complete()
            bus.send_frame(self._percom())
        elif cmd == 0x4F:  # 'O' write PERCOM: accept only what the image already is
            bus.ack()
            data = bus.recv_frame(12)
            if data is None:
                bus.data_nak()
                return
            bus.data_ack()
            if data[6:8] == self._percom()[6:8]:
                bus.complete()
            else:
                bus.error()
        else:
            log.info("D1: NAK %s", frame)
            bus.nak()


def write_atr(image: bytes, out: Path) -> None:
    body = image.ljust(ATR_SECTORS * SECTOR, b"\0")
    paragraphs = len(body) // 16
    header = (
        ATR_MAGIC.to_bytes(2, "little")
        + (paragraphs & 0xFFFF).to_bytes(2, "little")
        + SECTOR.to_bytes(2, "little")
        + bytes((paragraphs >> 16,))
        + bytes(9)
    )
    out.write_bytes(header + body)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m pclink_ng.bootdisk BOOT_IMAGE OUT.atr", file=sys.stderr)
        return 2
    write_atr(load_image(Path(args[0])), Path(args[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
