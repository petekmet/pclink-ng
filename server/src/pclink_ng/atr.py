"""DOS 2.x disks as H: units: ATR images now, a real drive later.

Layers, bottom up:

* :class:`SectorDevice`: numbered sectors (1-based).  :class:`AtrImage` reads and
  writes an ATR file; a 1050 on a second SIO port will be another implementation.
* :class:`Dos2Fs`: the Atari DOS 2.0 / 2.5 file system on such a device.
* :class:`AtrVolume`: the :class:`~pclink_ng.backend.Backend` the server talks to.

DOS 2.x layout (all formats)::

    sectors 1-3      boot sectors (always 128 bytes, also on double density)
    sector  360      VTOC: [0] DOS code (2), [1:3] usable sectors, [3:5] free
                     sectors, [10:100] free bitmap for sectors 0-719 (bit 7 of
                     byte 10 = sector 0; 1 = free)
    sectors 361-368  directory: 8 entries of 16 bytes per sector (64 files)
    sector  1024     VTOC2, DOS 2.5 enhanced density only: [0:84] copy of the
                     VTOC bitmap for sectors 48-719, [84:122] bitmap for sectors
                     720-1023, [122:124] free sectors above 719.  VTOC [3:5]
                     then counts only sectors below 720.

Directory entry: [0] flags ($80 deleted, $40 in use, $20 locked, $02 made by
DOS 2, $01 open for writing, $00 = end of directory), [1:3] sector count,
[3:5] first sector, [5:13] name, [13:16] extension, space-padded.

Data sector, last 3 bytes: [n-3] file number << 2 | next sector bits 9-8,
[n-2] next sector bits 7-0, [n-1] bytes used (bit 7 = short sector on SD).
Single density keeps 125 data bytes per sector, double density 253.

Supported: reading and writing single (720 x 128), enhanced (1040 x 128) and
double (720 x 256) density.  An enhanced disk whose VTOC2 copy of the bitmap
disagrees with the VTOC is opened read-only rather than risk damaging it.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .channels import Channel, DirChannel, MemoryChannel
from .errors import CioError, Err
from .protocol import DIR_MACHINE, Mode, Xio
from .vfs import Entry, format_listing, has_wildcard, match, parse_spec, split_rename

ATR_MAGIC = 0x0296
VTOC = 360
VTOC2 = 1024
ED_LAST = 1023  # highest data sector on a DOS 2.5 enhanced disk
DIR_FIRST = 361
DIR_SECTORS = 8
DIR_ENTRIES = 64
ENTRY_SIZE = 16

F_OPEN_OUT = 0x01
F_DOS2 = 0x02
F_LOCKED = 0x20
F_IN_USE = 0x40
F_DELETED = 0x80

_NAME_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_@")


# ---------------------------------------------------------------------- sectors


class SectorDevice(Protocol):
    sector_size: int
    sector_count: int
    read_only: bool

    def read_sector(self, n: int) -> bytes: ...

    def write_sector(self, n: int, data: bytes) -> None: ...

    def flush(self) -> None: ...


def _offset(n: int, sector_size: int) -> int:
    """Byte offset of sector ``n`` in an ATR body (first 3 sectors are 128 bytes)."""
    if sector_size == 128 or n <= 3:
        return (n - 1) * 128
    return 3 * 128 + (n - 4) * sector_size


def _sector_len(n: int, sector_size: int) -> int:
    return 128 if n <= 3 else sector_size


class AtrImage:
    """An ATR file held in memory; :meth:`flush` writes it back atomically."""

    def __init__(self, data: bytes, path: Path | None = None, read_only: bool = False) -> None:
        if len(data) < 16 or int.from_bytes(data[0:2], "little") != ATR_MAGIC:
            raise ValueError("not an ATR image (bad magic)")
        self.sector_size = int.from_bytes(data[4:6], "little")
        if self.sector_size not in (128, 256):
            raise ValueError(f"unsupported sector size {self.sector_size}")
        body_len = (int.from_bytes(data[2:4], "little") | data[6] << 16) * 16
        self.body = bytearray(data[16 : 16 + body_len])
        self.header = bytes(data[:16])
        if self.sector_size == 128:
            self.sector_count = len(self.body) // 128
        else:
            self.sector_count = 3 + max(0, len(self.body) - 3 * 128) // self.sector_size
        self.path = path
        self.read_only = read_only
        self.dirty = False

    @classmethod
    def load(cls, path: Path) -> AtrImage:
        return cls(path.read_bytes(), path, read_only=not os.access(path, os.W_OK))

    @classmethod
    def blank(cls, sector_size: int = 128, sectors: int = 720) -> AtrImage:
        body = 3 * 128 + (sectors - 3) * sector_size if sector_size == 256 else sectors * 128
        paragraphs = body // 16
        header = (
            ATR_MAGIC.to_bytes(2, "little")
            + (paragraphs & 0xFFFF).to_bytes(2, "little")
            + sector_size.to_bytes(2, "little")
            + bytes((paragraphs >> 16,))
            + bytes(9)
        )
        return cls(header + bytes(body))

    def _check(self, n: int) -> None:
        if not 1 <= n <= self.sector_count:
            raise CioError(Err.IO_ERROR, f"sector {n} out of range")

    def read_sector(self, n: int) -> bytes:
        self._check(n)
        off = _offset(n, self.sector_size)
        return bytes(self.body[off : off + _sector_len(n, self.sector_size)])

    def write_sector(self, n: int, data: bytes) -> None:
        self._check(n)
        size = _sector_len(n, self.sector_size)
        off = _offset(n, self.sector_size)
        self.body[off : off + size] = data[:size].ljust(size, b"\0")
        self.dirty = True

    def to_bytes(self) -> bytes:
        return self.header + bytes(self.body)

    def flush(self) -> None:
        if not self.dirty or self.path is None:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_bytes(self.to_bytes())
        os.replace(tmp, self.path)
        self.dirty = False


# ---------------------------------------------------------------------- DOS 2


def to_dos_name(name: str) -> tuple[str, str] | None:
    """``"game.xex"`` -> ``("GAME", "XEX")``; ``None`` if it can't be an 8.3 name."""
    base, dot, ext = name.upper().partition(".")
    if not base or len(base) > 8 or len(ext) > 3 or "." in ext or (dot and not ext):
        return None
    if base[0].isdigit() or not set(base + ext) <= _NAME_CHARS:
        return None
    return base, ext


def to_dos_mask(name: str) -> str:
    """Upper-case a mask for :func:`vfs.match`; ``*.*`` style works as is."""
    return name.upper()


@dataclass
class DirEntry:
    index: int
    flags: int
    count: int
    start: int
    base: str
    ext: str

    @property
    def name(self) -> str:
        return f"{self.base}.{self.ext}" if self.ext else self.base

    @property
    def locked(self) -> bool:
        return bool(self.flags & F_LOCKED)

    def pack(self) -> bytes:
        return (
            bytes((self.flags,))
            + self.count.to_bytes(2, "little")
            + self.start.to_bytes(2, "little")
            + self.base.encode().ljust(8)
            + self.ext.encode().ljust(3)
        )


class Dos2Fs:
    def __init__(self, dev: SectorDevice) -> None:
        self.dev = dev
        vtoc = dev.read_sector(VTOC)
        if vtoc[0] != 2:
            raise ValueError(f"VTOC DOS code {vtoc[0]}, expected 2 (DOS 2.0/2.5)")
        self.data_bytes = dev.sector_size - 3
        self.enhanced = dev.sector_size == 128 and dev.sector_count >= 1040
        writable_geometry = dev.sector_count == 720 or self.enhanced
        self.read_only = dev.read_only or not writable_geometry
        self.last_sector = ED_LAST if self.enhanced else 719
        if self.enhanced and not self.read_only and not self._vtoc2_consistent():
            self.read_only = True  # unknown VTOC2 layout: read, but don't write
        self.link_bits = 0x3FF  # 10-bit sector numbers

    # -- VTOC

    def _vtoc(self) -> bytearray:
        return bytearray(self.dev.read_sector(VTOC))

    def _vtoc2_consistent(self) -> bool:
        v1, v2 = self.dev.read_sector(VTOC), self.dev.read_sector(VTOC2)
        return v1[16:100] == v2[0:84]

    def _freemap(self) -> FreeMap:
        return FreeMap(self)

    @staticmethod
    def _is_free(vtoc: bytes | bytearray, n: int) -> bool:
        return bool(vtoc[10 + n // 8] & (0x80 >> (n % 8)))

    @staticmethod
    def _set_free(vtoc: bytearray, n: int, free: bool) -> None:
        bit = 0x80 >> (n % 8)
        if free:
            vtoc[10 + n // 8] |= bit
        else:
            vtoc[10 + n // 8] &= ~bit & 0xFF

    def free_sectors(self) -> int:
        vtoc = self.dev.read_sector(VTOC)
        free = int.from_bytes(vtoc[3:5], "little")
        if self.enhanced:
            free += int.from_bytes(self.dev.read_sector(1024)[122:124], "little")
        return free

    # -- directory

    def entries(self, include_deleted: bool = False) -> list[DirEntry]:
        out = []
        for i in range(DIR_ENTRIES):
            raw = self.dev.read_sector(DIR_FIRST + i // 8)[(i % 8) * 16 : (i % 8) * 16 + 16]
            flags = raw[0]
            if flags == 0:
                break  # never used: end of directory
            if flags & F_DELETED and not include_deleted:
                continue
            if not flags & F_IN_USE and not include_deleted:
                continue
            out.append(DirEntry(
                i, flags, int.from_bytes(raw[1:3], "little"), int.from_bytes(raw[3:5], "little"),
                raw[5:13].decode("latin-1").rstrip(), raw[13:16].decode("latin-1").rstrip(),
            ))
        return out

    def _write_entry(self, e: DirEntry) -> None:
        n = DIR_FIRST + e.index // 8
        sector = bytearray(self.dev.read_sector(n))
        off = (e.index % 8) * 16
        sector[off : off + 16] = e.pack()
        self.dev.write_sector(n, bytes(sector))

    def find(self, name: str) -> DirEntry | None:
        for e in self.entries():
            if e.name == name.upper():
                return e
        return None

    def _free_slot(self) -> int:
        used = {e.index for e in self.entries()}
        for i in range(DIR_ENTRIES):
            if i not in used:
                return i
        raise CioError(Err.DIR_FULL, "64 files")

    # -- data

    def chain(self, e: DirEntry) -> list[int]:
        """Sector numbers of a file, following the links."""
        out: list[int] = []
        n = e.start
        while n and len(out) <= self.dev.sector_count:
            out.append(n)
            raw = self.dev.read_sector(n)
            link = raw[self.data_bytes]
            n = ((link & 0x03) << 8) | raw[self.data_bytes + 1]
            if (link >> 2) != e.index:
                raise CioError(Err.IO_ERROR, f"{e.name}: file number mismatch in sector {out[-1]}")
        if n:
            raise CioError(Err.IO_ERROR, f"{e.name}: sector chain loops")
        return out

    def read(self, e: DirEntry) -> bytes:
        data = bytearray()
        mask = 0x7F if self.dev.sector_size == 128 else 0xFF
        for n in self.chain(e):
            raw = self.dev.read_sector(n)
            data += raw[: raw[self.data_bytes + 2] & mask]
        return bytes(data)

    def _check_writable(self) -> None:
        if self.read_only:
            raise CioError(Err.LOCKED, "disk is read-only (no write access, or unrecognised layout)")

    def write(self, name: str, data: bytes) -> None:
        """Create or replace ``name`` with ``data``."""
        self._check_writable()
        parts = to_dos_name(name)
        if parts is None:
            raise CioError(Err.BAD_NAME, name)
        old = self.find(name)
        if old is not None and old.locked:
            raise CioError(Err.LOCKED, old.name)
        fm = self._freemap()
        old_chain = self.chain(old) if old is not None else []
        for n in old_chain:
            fm.set(n, True)
        need = max(1, -(-len(data) // self.data_bytes))
        free = [n for n in range(1, self.last_sector + 1) if fm.is_free(n)]
        if len(free) < need:
            raise CioError(Err.DISK_FULL, f"{need} sectors needed, {len(free)} free")
        index = old.index if old is not None else self._free_slot()
        sectors = free[:need]
        for i, n in enumerate(sectors):
            chunk = data[i * self.data_bytes : (i + 1) * self.data_bytes]
            nxt = sectors[i + 1] if i + 1 < need else 0
            count = len(chunk)  # bit 7 (short sector) is left clear, as DOS 2.0 does
            tail = bytes(((index << 2) | (nxt >> 8), nxt & 0xFF, count))
            self.dev.write_sector(n, chunk.ljust(self.data_bytes, b"\0") + tail)
            fm.set(n, False)
        fm.save()
        self._write_entry(DirEntry(index, F_IN_USE | F_DOS2, need, sectors[0], *parts))
        self.dev.flush()

    def delete(self, e: DirEntry) -> None:
        self._check_writable()
        if e.locked:
            raise CioError(Err.LOCKED, e.name)
        fm = self._freemap()
        for n in self.chain(e):
            fm.set(n, True)
        fm.save()
        e.flags = F_DELETED
        self._write_entry(e)
        self.dev.flush()

    def set_locked(self, e: DirEntry, lock: bool) -> None:
        self._check_writable()
        e.flags = (e.flags | F_LOCKED) if lock else (e.flags & ~F_LOCKED)
        self._write_entry(e)
        self.dev.flush()

    def rename(self, e: DirEntry, new: str) -> None:
        self._check_writable()
        parts = to_dos_name(new)
        if parts is None:
            raise CioError(Err.BAD_NAME, new)
        other = self.find(new)
        if other is not None and other.index != e.index:
            raise CioError(Err.EXISTS, new)
        if e.locked:
            raise CioError(Err.LOCKED, e.name)
        e.base, e.ext = parts
        self._write_entry(e)
        self.dev.flush()

    @staticmethod
    def format(dev: SectorDevice) -> None:
        """Write an empty DOS 2.x file system: single or double density (720
        sectors, DOS 2.0) or enhanced density (1040 x 128, DOS 2.5)."""
        enhanced = dev.sector_size == 128 and dev.sector_count == 1040
        if dev.sector_count != 720 and not enhanced:
            raise ValueError("only 720-sector or 1040-sector (enhanced) disks can be formatted")
        vtoc = bytearray(dev.sector_size)
        vtoc[0] = 2
        free = [n for n in range(4, 720) if not VTOC <= n < DIR_FIRST + DIR_SECTORS]
        high = list(range(721, ED_LAST + 1)) if enhanced else []  # DOS 2.5 leaves 720 unused
        vtoc[1:3] = (len(free) + len(high)).to_bytes(2, "little")
        vtoc[3:5] = len(free).to_bytes(2, "little")
        for n in free:
            Dos2Fs._set_free(vtoc, n, True)
        for n in range(1, dev.sector_count + 1):
            dev.write_sector(n, bytes(dev.sector_size))
        dev.write_sector(VTOC, bytes(vtoc))
        if enhanced:
            vtoc2 = bytearray(128)
            vtoc2[0:84] = vtoc[16:100]
            for n in high:
                vtoc2[(n - 48) // 8] |= 0x80 >> (n % 8)
            vtoc2[122:124] = len(high).to_bytes(2, "little")
            dev.write_sector(VTOC2, bytes(vtoc2))


class FreeMap:
    """The free-sector bitmap of a disk: the VTOC, plus VTOC2 on enhanced density.

    :meth:`set` keeps both copies of the shared range and both free counts in
    step; counts move only when a bit really changes, so a disk whose count was
    already off by one stays off by exactly one, as DOS would leave it."""

    def __init__(self, fs: Dos2Fs) -> None:
        self.dev = fs.dev
        self.v1 = bytearray(fs.dev.read_sector(VTOC))
        self.v2 = bytearray(fs.dev.read_sector(VTOC2)) if fs.enhanced else None

    def is_free(self, n: int) -> bool:
        if n < 720:
            return Dos2Fs._is_free(self.v1, n)
        assert self.v2 is not None
        return bool(self.v2[(n - 48) // 8] & (0x80 >> (n % 8)))

    def set(self, n: int, free: bool) -> None:
        if self.is_free(n) == free:
            return
        delta = 1 if free else -1
        bit = 0x80 >> (n % 8)
        if n < 720:
            Dos2Fs._set_free(self.v1, n, free)
            self.v1[3:5] = (int.from_bytes(self.v1[3:5], "little") + delta).to_bytes(2, "little")
        if self.v2 is not None and n >= 48:
            i = (n - 48) // 8
            self.v2[i] = (self.v2[i] | bit) if free else (self.v2[i] & ~bit & 0xFF)
            if n >= 720:
                self.v2[122:124] = (int.from_bytes(self.v2[122:124], "little") + delta).to_bytes(2, "little")

    def save(self) -> None:
        self.dev.write_sector(VTOC, bytes(self.v1))
        if self.v2 is not None:
            self.dev.write_sector(VTOC2, bytes(self.v2))


# ---------------------------------------------------------------------- backend


class AtrVolume:
    """A DOS 2.x disk as an H: unit.  There are no folders: specs are bare 8.3 names."""

    def __init__(self, dev: SectorDevice, label: str = "disk") -> None:
        self.dev = dev
        self.fs = Dos2Fs(dev)
        self.label = label

    @classmethod
    def open_image(cls, path: Path) -> AtrVolume:
        return cls(AtrImage.load(path), str(path))

    def describe(self) -> str:
        kind = "enhanced" if self.fs.enhanced else "double" if self.dev.sector_size == 256 else "single"
        ro = ", read-only" if self.fs.read_only else ""
        return f"{self.label} (DOS 2, {kind} density{ro})"

    # -- names

    def _leaf(self, spec: bytes) -> str | None:
        """The file name of a spec, ``None`` for the disk itself.  Folders don't exist."""
        _absolute, parts, _trailing = parse_spec(spec)
        if not parts:
            return None
        if len(parts) > 1 or parts[0] == "..":
            raise CioError(Err.PATH_NOT_FOUND, "DOS 2 disks have no folders")
        return parts[0]

    def _matches(self, spec: bytes) -> list[DirEntry]:
        leaf = self._leaf(spec)
        if leaf is None:
            raise CioError(Err.BAD_NAME, "no file name")
        if has_wildcard(leaf):
            hits = [e for e in self.fs.entries() if match(to_dos_mask(leaf), e.name)]
        else:
            one = self.fs.find(leaf)
            hits = [one] if one is not None else []
        if not hits:
            raise CioError(Err.NOT_FOUND, leaf)
        return hits

    def _one(self, spec: bytes) -> DirEntry:
        hits = self._matches(spec)
        if len(hits) > 1:
            raise CioError(Err.NOT_FOUND, "pattern matches more than one file")
        return hits[0]

    # -- Backend

    def open(self, unit: int, mode: int, aux2: int, spec: bytes) -> Channel:
        if mode == Mode.DIR:
            return DirChannel(unit, self.listing(spec, bool(aux2 & DIR_MACHINE)))
        if mode == Mode.READ:
            return MemoryChannel(unit, self.fs.read(self._one(spec)), readable=True)
        leaf = self._leaf(spec)
        if leaf is None:
            raise CioError(Err.BAD_NAME, "no file name")
        if mode in (Mode.WRITE, Mode.APPEND, Mode.UPDATE):
            self.fs._check_writable()
            existing = self._one(spec) if mode == Mode.UPDATE or has_wildcard(leaf) else self.fs.find(leaf)
            name = existing.name if existing is not None else leaf
            if existing is None and to_dos_name(leaf) is None:
                raise CioError(Err.BAD_NAME, leaf)
            if existing is not None and existing.locked:
                raise CioError(Err.LOCKED, existing.name)
            data = self.fs.read(existing) if existing is not None and mode != Mode.WRITE else b""
            return MemoryChannel(
                unit, data, readable=mode == Mode.UPDATE, writable=True,
                append=mode == Mode.APPEND, commit=lambda d: self.fs.write(name, d),
            )
        raise CioError(Err.BAD_COMMAND, f"open mode {mode}")

    def listing(self, spec: bytes, machine: bool) -> bytes:
        leaf = self._leaf(spec)
        mask = to_dos_mask(leaf) if leaf else "*"
        sector_bytes = self.dev.sector_size
        entries = [
            Entry(None, e.name, False, len(self.fs.read(e)) if machine else e.count * sector_bytes,
                  0.0, e.locked)
            for e in self.fs.entries() if match(mask, e.name)
        ]
        if not machine:
            # DOS 2 style: size in sectors, which is what the disk really knows
            lines = [f"{'*' if e.locked else ' '} {e.base:<8} {e.ext:<3} {e.count:03d}"
                     for e in self.fs.entries() if match(mask, e.name)]
            lines.append(f"{self.fs.free_sectors():03d} FREE SECTORS")
            return b"".join(line.encode("latin-1") + b"\x9b" for line in lines)
        return format_listing(entries, True, self.free_kb()[0])

    def special(self, code: int, spec: bytes) -> bytes:
        if code == Xio.STATUS:
            e = self._one(spec)
            if e.locked:
                raise CioError(Err.LOCKED, e.name)
        elif code == Xio.DELETE:
            hits = self._matches(spec)
            for e in hits:
                if e.locked:
                    raise CioError(Err.LOCKED, e.name)
            for e in hits:
                self.fs.delete(e)
        elif code in (Xio.LOCK, Xio.UNLOCK):
            for e in self._matches(spec):
                self.fs.set_locked(e, code == Xio.LOCK)
        elif code == Xio.RENAME:
            old, new = split_rename(spec)
            self.fs.rename(self._one(old), new.decode("latin-1"))
        elif code == Xio.CHDIR:
            if self._leaf(spec) is not None:
                raise CioError(Err.PATH_NOT_FOUND, "DOS 2 disks have no folders")
        elif code in (Xio.MKDIR, Xio.RMDIR):
            raise CioError(Err.NOT_IMPLEMENTED, "DOS 2 disks have no folders")
        else:
            raise CioError(Err.NOT_IMPLEMENTED, f"XIO {code}")
        return b""

    def getcwd(self) -> str:
        return "/"

    def free_kb(self) -> tuple[int, int]:
        per = self.fs.data_bytes
        total = int.from_bytes(self.dev.read_sector(VTOC)[1:3], "little")
        return self.fs.free_sectors() * per // 1024, total * per // 1024


# ---------------------------------------------------------------------- tool


def main(argv: list[str] | None = None) -> int:
    """``python -m pclink_ng.atr new disk.atr [--dd | --ed]`` makes an empty DOS 2.x disk;
    ``python -m pclink_ng.atr dir disk.atr`` lists one;
    ``python -m pclink_ng.atr put disk.atr FILE [NAME]`` copies a host file onto one."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) >= 2 and args[0] == "new":
        img = AtrImage.blank(128, 1040) if "--ed" in args else AtrImage.blank(256 if "--dd" in args else 128)
        Dos2Fs.format(img)
        Path(args[1]).write_bytes(img.to_bytes())
        return 0
    if len(args) in (3, 4) and args[0] == "put":
        vol = AtrVolume.open_image(Path(args[1]))
        src = Path(args[2])
        name = args[3] if len(args) == 4 else src.name
        vol.fs.write(name, src.read_bytes())
        print(f"{name.upper()} written, {vol.fs.free_sectors()} FREE SECTORS")
        return 0
    if len(args) == 2 and args[0] == "dir":
        vol = AtrVolume.open_image(Path(args[1]))
        print(vol.describe())
        for line in vol.listing(b"", machine=False).split(b"\x9b")[:-1]:
            print(line.decode("latin-1"))
        return 0
    print("usage: python -m pclink_ng.atr new DISK.atr [--dd | --ed] | dir DISK.atr | put DISK.atr FILE [NAME]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
