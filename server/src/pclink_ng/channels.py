"""Open channels: one per Atari IOCB (DESIGN.md 2.4)."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from .errors import CioError, Err
from .protocol import Mode, Whence


class Channel:
    readable = False
    writable = False

    def __init__(self, unit: int) -> None:
        self.unit = unit

    def read(self, n: int) -> tuple[bytes, Err]:
        raise CioError(Err.WRITE_ONLY)

    def write(self, data: bytes) -> None:
        raise CioError(Err.READ_ONLY)

    def seek(self, whence: int, offset: int) -> None:
        raise CioError(Err.NOT_IMPLEMENTED)

    def tell(self) -> tuple[int, int]:
        raise CioError(Err.NOT_IMPLEMENTED)

    def close(self) -> None:
        pass


def _result(data: bytes, pos: int, length: int) -> Err:
    if not data:
        return Err.EOF
    return Err.LAST if pos >= length else Err.OK


def _new_position(whence: int, offset: int, pos: int, length: int) -> int:
    if whence == Whence.SET:
        return offset
    if whence == Whence.CUR:
        return pos + offset
    if whence == Whence.END:
        return length + offset
    raise CioError(Err.BAD_POSITION, f"whence {whence}")


class FileChannel(Channel):
    def __init__(self, unit: int, path: Path, mode: int) -> None:
        super().__init__(unit)
        self.path = path
        self.mode = mode
        f: BinaryIO
        if mode == Mode.READ:
            f = open(path, "rb")
            self.readable = True
        elif mode == Mode.WRITE:
            f = open(path, "wb")
            self.writable = True
        elif mode == Mode.APPEND:
            if not path.exists():
                path.touch()
            f = open(path, "r+b")
            f.seek(0, os.SEEK_END)
            self.writable = True
        elif mode == Mode.UPDATE:
            f = open(path, "r+b")
            self.readable = self.writable = True
        else:
            raise CioError(Err.BAD_COMMAND, f"open mode {mode}")
        self.f = f

    def _length(self) -> int:
        self.f.flush()
        return os.fstat(self.f.fileno()).st_size

    def read(self, n: int) -> tuple[bytes, Err]:
        if not self.readable:
            raise CioError(Err.WRITE_ONLY)
        data = self.f.read(n)
        return data, _result(data, self.f.tell(), self._length())

    def write(self, data: bytes) -> None:
        if not self.writable:
            raise CioError(Err.READ_ONLY)
        self.f.write(data)

    def seek(self, whence: int, offset: int) -> None:
        length = self._length()
        new = _new_position(whence, offset, self.f.tell(), length)
        if new < 0 or (new > length and not self.writable):
            raise CioError(Err.BAD_POSITION, str(new))
        self.f.seek(new)

    def tell(self) -> tuple[int, int]:
        return self.f.tell(), self._length()

    def close(self) -> None:
        self.f.close()


class DirChannel(Channel):
    """A directory listing, rendered once at open time."""

    readable = True

    def __init__(self, unit: int, text: bytes) -> None:
        super().__init__(unit)
        self.data = text
        self.pos = 0

    def read(self, n: int) -> tuple[bytes, Err]:
        chunk = self.data[self.pos : self.pos + n]
        self.pos += len(chunk)
        return chunk, _result(chunk, self.pos, len(self.data))

    def seek(self, whence: int, offset: int) -> None:
        new = _new_position(whence, offset, self.pos, len(self.data))
        if not 0 <= new <= len(self.data):
            raise CioError(Err.BAD_POSITION, str(new))
        self.pos = new

    def tell(self) -> tuple[int, int]:
        return self.pos, len(self.data)


class MemoryChannel(Channel):
    """A file held in memory, for backends that can't stream (DOS 2 disks).

    Writable channels hand the whole content to ``commit`` when they close, so a
    full disk is reported by CLOSE."""

    def __init__(self, unit: int, data: bytes, readable: bool = False, writable: bool = False,
                 append: bool = False, commit: Callable[[bytes], None] | None = None) -> None:
        super().__init__(unit)
        self.data = bytearray(data)
        self.pos = len(self.data) if append else 0
        self.readable = readable
        self.writable = writable
        self.commit = commit

    def read(self, n: int) -> tuple[bytes, Err]:
        if not self.readable:
            raise CioError(Err.WRITE_ONLY)
        chunk = bytes(self.data[self.pos : self.pos + n])
        self.pos += len(chunk)
        return chunk, _result(chunk, self.pos, len(self.data))

    def write(self, data: bytes) -> None:
        if not self.writable:
            raise CioError(Err.READ_ONLY)
        end = self.pos + len(data)
        if self.pos > len(self.data):
            self.data += bytes(self.pos - len(self.data))
        self.data[self.pos : end] = data
        self.pos = end

    def seek(self, whence: int, offset: int) -> None:
        new = _new_position(whence, offset, self.pos, len(self.data))
        if new < 0 or (new > len(self.data) and not self.writable):
            raise CioError(Err.BAD_POSITION, str(new))
        self.pos = new

    def tell(self) -> tuple[int, int]:
        return self.pos, len(self.data)

    def close(self) -> None:
        if self.writable and self.commit is not None:
            commit, self.commit = self.commit, None
            commit(bytes(self.data))
