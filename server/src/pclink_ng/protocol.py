"""Wire protocol constants and helpers.  The full description is in docs/DESIGN.md, section 3."""

from __future__ import annotations

from enum import IntEnum

#: SIO bus id of the H: handler (DDEVIC + DUNIT - 1, DUNIT is always 1).
DEVICE_ID = 0x6E
#: Bus id of the first disk drive, used by the optional boot disk.
DISK1_ID = 0x31
PROTO_VERSION = 1
#: Largest N the handler may ask for in one READ (the reply frame is N + 2 bytes).
MAX_READ = 254
CHANNELS = 8
UNITS = 16
EOL = 0x9B


class Cmd(IntEnum):
    HELLO = 0x49  # 'I'
    STATUS = 0x53  # 'S'
    OPEN = 0x4F  # 'O'
    CLOSE = 0x43  # 'C'
    READ = 0x52  # 'R'
    WRITE = 0x57  # 'W'
    SEEK = 0x50  # 'P'
    TELL = 0x54  # 'T'
    SPECIAL = 0x58  # 'X'
    QUERY = 0x51  # 'Q'
    POLL = 0x3F  # '?'


#: Commands whose data frame goes from the Atari to the device.
WRITE_DIR = frozenset({Cmd.OPEN, Cmd.WRITE, Cmd.SEEK, Cmd.SPECIAL})
#: Commands whose data frame goes from the device to the Atari.
READ_DIR = frozenset({Cmd.HELLO, Cmd.STATUS, Cmd.READ, Cmd.TELL, Cmd.QUERY, Cmd.POLL})
#: Commands that flip the toggle bit and are protected against SIO retries.
DEDUP = frozenset({Cmd.OPEN, Cmd.CLOSE, Cmd.READ, Cmd.WRITE, Cmd.SEEK, Cmd.SPECIAL})

HELLO_SIZE = 8
STATUS_SIZE = 4
TELL_SIZE = 9
SEEK_SIZE = 5


class Mode(IntEnum):
    """OPEN modes (ICAX1)."""

    READ = 4
    DIR = 6
    WRITE = 8
    APPEND = 9
    UPDATE = 12


#: ICAX2 bit for the machine-readable directory format.
DIR_MACHINE = 0x80


class Xio(IntEnum):
    STATUS = 0x0D
    RENAME = 0x20
    DELETE = 0x21
    LOCK = 0x23
    UNLOCK = 0x24
    POINT = 0x25
    NOTE = 0x26
    FILELEN = 0x27
    BINLOAD = 0x28
    CHDIR = 0x29
    MKDIR = 0x2A
    RMDIR = 0x2B
    GETCWD = 0x30
    DFREE = 0x31


class Whence(IntEnum):
    SET = 0
    CUR = 1
    END = 2


def pack_aux1(iocb: int, unit: int, toggle: bool) -> int:
    """DAUX1: bit 7 toggle, bits 6-3 unit, bits 2-0 IOCB number."""
    if not 0 <= iocb < CHANNELS or not 0 <= unit < UNITS:
        raise ValueError("iocb 0-7, unit 0-15")
    return (0x80 if toggle else 0) | (unit << 3) | iocb


def split_aux1(aux1: int) -> tuple[int, int, bool]:
    """Inverse of :func:`pack_aux1`: ``(iocb, unit, toggle)``."""
    return aux1 & 0x07, (aux1 >> 3) & 0x0F, bool(aux1 & 0x80)


def frame_len(aux2: int) -> int:
    """Data frame length from DAUX2 (0 means 256)."""
    return aux2 or 256


def data_size(cmd: int, aux2: int) -> int | None:
    """Size of the data frame for ``cmd``, ``None`` for no data frame, -1 if aux2 is invalid."""
    if cmd in WRITE_DIR:
        if cmd == Cmd.SEEK:
            return SEEK_SIZE if aux2 == SEEK_SIZE else -1
        return frame_len(aux2)
    if cmd == Cmd.HELLO:
        return HELLO_SIZE
    if cmd == Cmd.STATUS:
        return STATUS_SIZE
    if cmd == Cmd.TELL:
        return TELL_SIZE
    if cmd == Cmd.POLL:
        return 1
    if cmd == Cmd.READ:
        return aux2 + 2 if 1 <= aux2 <= MAX_READ else -1
    if cmd == Cmd.QUERY:
        return aux2 if aux2 >= 2 else -1
    return None
