"""CIO result codes and the mapping from host ``OSError`` to them (DESIGN.md 3.9)."""

from __future__ import annotations

import errno
from enum import IntEnum


class Err(IntEnum):
    OK = 1
    LAST = 3  # READ: OK, and these are the last bytes of the file
    ALREADY_OPEN = 0x81
    WRITE_ONLY = 0x83
    BAD_COMMAND = 0x84
    NOT_OPEN = 0x85
    BAD_IOCB = 0x86
    READ_ONLY = 0x87
    EOF = 0x88
    TIMEOUT = 0x8A
    NAK = 0x8B
    DONE_ERROR = 0x90
    NOT_IMPLEMENTED = 0x92
    PATH_NOT_FOUND = 0x96
    EXISTS = 0x97
    BAD_UNIT = 0xA0
    DISK_FULL = 0xA2
    DIR_FULL = 0xA9
    BAD_NAME = 0xA5
    BAD_POSITION = 0xA6
    LOCKED = 0xA7
    NOT_FOUND = 0xAA
    OUTSIDE_ROOT = 0xAB
    IO_ERROR = 0xAD


class CioError(Exception):
    """Raised inside the server to end a request with a CIO result code."""

    def __init__(self, code: Err, why: str = "") -> None:
        super().__init__(f"{code.name}: {why}" if why else code.name)
        self.code = code
        self.why = why


_ERRNO = {
    errno.ENOENT: Err.NOT_FOUND,
    errno.ENOTDIR: Err.PATH_NOT_FOUND,
    errno.EISDIR: Err.BAD_NAME,
    errno.EEXIST: Err.EXISTS,
    errno.EACCES: Err.LOCKED,
    errno.EPERM: Err.LOCKED,
    errno.EROFS: Err.LOCKED,
    errno.ENOTEMPTY: Err.LOCKED,
    errno.ENOSPC: Err.DISK_FULL,
    errno.EDQUOT: Err.DISK_FULL,
    errno.ENAMETOOLONG: Err.BAD_NAME,
    errno.EINVAL: Err.BAD_NAME,
}


def from_oserror(e: OSError) -> Err:
    return _ERRNO.get(e.errno or 0, Err.IO_ERROR)
