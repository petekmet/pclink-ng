"""End-to-end: the simulated handler talks to the server over the loopback cable."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import BOOT_IMAGE, Link
from pclink_ng.client import SioError
from pclink_ng.errors import Err
from pclink_ng.protocol import DISK1_ID, Cmd, Mode, Whence, Xio, pack_aux1
from pclink_ng.sio import ACK, COMPLETE, ERROR, CommandFrame, sio_checksum

LONG = "Boulder Dash (1984) - Construction Kit.xex"


def test_hello(link: Link) -> None:
    reply = link.atari.hello()
    assert reply[:3] == b"NG\x01"
    assert reply[3] == 254
    assert reply[4] == 0b1110  # units 1, 2 and the disk image as 3


def test_write_then_read_long_name(link: Link) -> None:
    (link.root / "games").mkdir()
    data = bytes(range(256)) * 5
    assert link.atari.write_file(f"games/{LONG}", data) == 1
    assert (link.root / "games" / LONG).read_bytes() == data
    assert link.atari.read_file(f"/GAMES/{LONG.upper()}") == data


def test_read_results(link: Link) -> None:
    (link.root / "f.bin").write_bytes(b"A" * 200)
    a = link.atari
    assert a.open(1, Mode.READ, "f.bin") == 1
    assert a.read(1, 128) == (Err.OK, b"A" * 128)
    assert a.read(1, 128) == (Err.LAST, b"A" * 72)
    assert a.read(1, 128) == (Err.EOF, b"")
    assert a.close(1) == 1


def test_exact_multiple_reports_last(link: Link) -> None:
    (link.root / "f.bin").write_bytes(b"B" * 128)
    a = link.atari
    a.open(1, Mode.READ, "f.bin")
    assert a.read(1, 128)[0] == Err.LAST


def test_open_errors(link: Link) -> None:
    a = link.atari
    assert a.open(1, Mode.READ, "missing.txt") == Err.NOT_FOUND
    assert link.server.last_result == Err.NOT_FOUND
    assert a.open(1, Mode.READ, "nodir/x") == Err.PATH_NOT_FOUND
    assert a.open(1, Mode.WRITE, "bad*name") == Err.BAD_NAME
    assert a.open(1, Mode.READ, "../escape") == Err.OUTSIDE_ROOT
    assert a.open(1, 99, "x") == Err.BAD_COMMAND
    assert a.open(1, Mode.READ, "x", unit=5) == Err.BAD_UNIT


def test_channel_errors(link: Link) -> None:
    a = link.atari
    assert a.read(3)[0] == Err.NOT_OPEN
    assert a.write(3, b"x") == Err.NOT_OPEN
    (link.root / "r.txt").write_text("r")
    a.open(1, Mode.READ, "r.txt")
    assert a.write(1, b"x") == Err.READ_ONLY
    a.open(2, Mode.WRITE, "w.txt")
    assert a.read(2)[0] == Err.WRITE_ONLY


def test_unit_two(link: Link) -> None:
    a = link.atari
    assert a.open(1, Mode.WRITE, "on2.txt", unit=2) == 1
    assert a.write(1, b"x") == 1
    a.close(1)
    assert (link.root.parent / "unit2" / "on2.txt").read_bytes() == b"x"


def test_append_and_update(link: Link) -> None:
    a = link.atari
    a.write_file("log.txt", b"one ")
    a.write_file("log.txt", b"two", mode=Mode.APPEND)
    assert (link.root / "log.txt").read_bytes() == b"one two"
    assert a.open(1, Mode.UPDATE, "log.txt") == 1
    assert a.seek(1, 4) == 1
    assert a.write(1, b"TWO") == 1
    assert a.seek(1, 0) == 1
    assert a.read(1, 10) == (Err.LAST, b"one TWO")
    a.close(1)


def test_seek_and_tell(link: Link) -> None:
    (link.root / "s.bin").write_bytes(bytes(range(100)))
    a = link.atari
    a.open(1, Mode.READ, "s.bin")
    assert a.seek(1, 90) == 1
    assert a.tell(1) == (1, 90, 100)
    assert a.read(1, 5) == (Err.OK, bytes(range(90, 95)))
    assert a.seek(1, -3, Whence.CUR) == 1
    assert a.tell(1)[1] == 92
    assert a.seek(1, -1, Whence.END) == 1
    assert a.read(1, 5) == (Err.LAST, b"\x63")
    assert a.seek(1, 101) == Err.BAD_POSITION
    assert a.seek(1, -200, Whence.CUR) == Err.BAD_POSITION


def test_directory_listing(link: Link) -> None:
    (link.root / "games").mkdir()
    (link.root / LONG).write_bytes(b"x" * 12345)
    (link.root / "locked.txt").write_bytes(b"x" * 512)
    (link.root / "locked.txt").chmod(0o444)
    lines = link.atari.listing()
    assert f"   12345 {LONG}" in lines
    assert "*    512 locked.txt" in lines
    assert "   <DIR> games" in lines
    assert lines[-1].endswith("FREE")
    machine = link.atari.listing("*.xex", machine=True)
    assert len(machine) == 1 and machine[0].startswith("F 00003039 ")


def test_rename_delete_lock(link: Link) -> None:
    a = link.atari
    (link.root / "old name.txt").write_text("x")
    assert a.special(Xio.RENAME, "old name.txt,new name.txt") == 1
    assert (link.root / "new name.txt").exists()
    (link.root / "other.txt").write_text("y")
    assert a.special(Xio.RENAME, "other.txt,new name.txt") == Err.EXISTS
    assert a.special(Xio.LOCK, "new*") == 1
    assert a.special(Xio.STATUS, "new name.txt") == Err.LOCKED
    assert a.special(Xio.DELETE, "new name.txt") == Err.LOCKED
    assert a.open(1, Mode.WRITE, "new name.txt") == Err.LOCKED
    assert a.special(Xio.UNLOCK, "new name.txt") == 1
    assert a.special(Xio.DELETE, "*.txt") == 1
    assert list(link.root.iterdir()) == []
    assert a.special(Xio.DELETE, "*.txt") == Err.NOT_FOUND
    assert a.special(Xio.STATUS, "gone") == Err.NOT_FOUND


def test_rename_into_directory(link: Link) -> None:
    (link.root / "sub").mkdir()
    (link.root / "f.txt").write_text("x")
    assert link.atari.special(Xio.RENAME, "f.txt,sub/g.txt") == 1
    assert (link.root / "sub" / "g.txt").exists()


def test_directories_and_cwd(link: Link) -> None:
    a = link.atari
    assert a.special(Xio.MKDIR, "My Games") == 1
    assert a.special(Xio.MKDIR, "my games") == Err.EXISTS
    assert a.special(Xio.CHDIR, "MY GAMES") == 1
    assert a.getcwd() == "/My Games"
    assert a.write_file("inside.txt", b"x") == 1
    assert (link.root / "My Games" / "inside.txt").exists()
    assert a.special(Xio.CHDIR, "..") == 1
    assert a.getcwd() == "/"
    assert a.special(Xio.RMDIR, "My Games") == Err.LOCKED  # not empty
    a.special(Xio.DELETE, "My Games/inside.txt")
    assert a.special(Xio.RMDIR, "My Games") == 1
    assert a.special(Xio.CHDIR, "My Games") == Err.PATH_NOT_FOUND
    assert a.special(0x77, "") == Err.NOT_IMPLEMENTED


def test_dfree(link: Link) -> None:
    assert link.atari.special(Xio.DFREE) == 1
    result, data = link.atari.query()
    assert result == 1 and len(data) == 8


def test_write_retry_is_not_repeated(link: Link) -> None:
    a = link.atari
    a.open(1, Mode.WRITE, "r.bin")
    a.write(1, b"block")
    assert a.retry() == 1  # the OS resends the same frame: must not append twice
    a.write(1, b"block")  # a genuine second write differs in the toggle bit
    a.close(1)
    assert (link.root / "r.bin").read_bytes() == b"blockblock"


def test_read_retry_replays(link: Link) -> None:
    (link.root / "f.bin").write_bytes(bytes(range(20)))
    a = link.atari
    a.open(1, Mode.READ, "f.bin")
    assert a.read(1, 10) == (Err.OK, bytes(range(10)))
    again = a.retry()
    assert isinstance(again, bytes) and again[2:12] == bytes(range(10))
    assert a.read(1, 10) == (Err.LAST, bytes(range(10, 20)))


def test_mkdir_retry_reports_success(link: Link) -> None:
    assert link.atari.special(Xio.MKDIR, "d") == 1
    assert link.atari.retry() == 1  # not EXISTS


def test_status_between_does_not_break_dedup(link: Link) -> None:
    a = link.atari
    a.open(1, Mode.WRITE, "s.bin")
    a.write(1, b"x")
    a.status()
    a.write(1, b"x")
    a.close(1)
    assert (link.root / "s.bin").read_bytes() == b"xx"


def test_bad_data_checksum_is_nakked_and_not_run(link: Link) -> None:
    a = link.atari
    a.open(1, Mode.WRITE, "c.bin")
    aux1 = a.aux(Cmd.WRITE, 1)
    with pytest.raises(SioError, match="data NAK"):
        a.sio_write(Cmd.WRITE, aux1, b"bad", checksum=0)
    assert a.sio_write(Cmd.WRITE, aux1, b"bad") == 1  # the OS retry, now intact
    a.close(1)
    assert (link.root / "c.bin").read_bytes() == b"bad"


def test_malformed_commands_are_nakked(link: Link) -> None:
    with pytest.raises(SioError, match="command NAK"):
        link.atari.sio_read(Cmd.READ, pack_aux1(1, 1, True), 0, 2)
    with pytest.raises(SioError, match="command NAK"):
        link.atari.sio_none(0x7A, 0)


def test_hello_closes_channels(link: Link) -> None:
    (link.root / "f").write_text("x")
    link.atari.open(1, Mode.READ, "f")
    link.atari.hello()
    assert link.atari.read(1)[0] == Err.NOT_OPEN


def test_boot_disk(link: Link) -> None:
    port = link.cable.atari

    def sector(n: int) -> bytes:
        port.send_command(CommandFrame(DISK1_ID, 0x52, n & 0xFF, n >> 8).pack())
        assert port.read(1) == bytes((ACK,))
        assert port.read(1) == bytes((COMPLETE,))
        raw = port.read(129)
        assert sio_checksum(raw[:128]) == raw[128]
        return raw[:128]

    image = sector(1) + sector(2) + sector(3)
    assert image[: len(BOOT_IMAGE)] == BOOT_IMAGE


def test_software_framing(soft_link: Link) -> None:
    assert soft_link.atari.write_file("soft.txt", b"no command line") == 1
    assert soft_link.atari.read_file("soft.txt") == b"no command line"


def test_atr_writer(tmp_path: Path) -> None:
    from pclink_ng.bootdisk import load_image, write_atr

    img = tmp_path / "hng.boot"
    img.write_bytes(BOOT_IMAGE)
    write_atr(load_image(img), tmp_path / "hng.atr")
    atr = (tmp_path / "hng.atr").read_bytes()
    assert atr[:2] == b"\x96\x02" and len(atr) == 16 + 720 * 128
    assert atr[16 : 16 + len(BOOT_IMAGE)] == BOOT_IMAGE


def test_menu_is_served(link: Link, tmp_path: Path) -> None:
    menu = tmp_path / "menu.xex"
    menu.write_bytes(b"\xff\xff\x00\x80\x01\x80\x60\x60")
    a = link.atari
    assert a.open(1, Mode.READ, "@MENU") == Err.NOT_FOUND  # no menu configured
    link.server.menu = menu
    assert a.read_file("@MENU") == menu.read_bytes()
    assert a.open(2, Mode.READ, "@menu", unit=2) == 1  # any unit, any case
    assert a.read(2, 128)[1] == menu.read_bytes()
    assert a.close(2, unit=2) == 1
    # only a read open is special: "@MENU" in the root is an ordinary file name
    assert a.open(1, Mode.WRITE, "@MENU") == 1
    assert a.close(1) == 1
    assert (link.root / "@MENU").exists()
    assert a.read_file("@MENU") == menu.read_bytes()


def test_atr_unit_end_to_end(link: Link) -> None:
    """H3: is a DOS 2 disk image: same protocol, 8.3 names, no folders."""
    a = link.atari
    data = bytes(range(256)) * 8
    assert a.open(1, Mode.WRITE, "GAME.XEX", unit=3) == 1
    for i in range(0, len(data), 128):
        assert a.write(1, data[i : i + 128]) == 1
    assert a.close(1, unit=3) == 1
    assert a.open(1, Mode.READ, "game.xex", unit=3) == 1
    out = b""
    while True:
        result, chunk = a.read(1)
        out += chunk
        if result != 1:
            break
    a.close(1, unit=3)
    assert out == data
    assert a.open(2, Mode.DIR, "", unit=3) == 1
    result, text = a.read(2, 128)
    a.close(2, unit=3)
    assert text.split(b"\x9b")[0] == b"  GAME     XEX 017"
    assert a.open(1, Mode.WRITE, "Long Name.txt", unit=3) == Err.BAD_NAME
    assert a.special(Xio.MKDIR, "SUB", unit=3) == Err.NOT_IMPLEMENTED
    assert a.special(Xio.DELETE, "GAME.XEX", unit=3) == 1
    assert a.open(1, Mode.READ, "GAME.XEX", unit=3) == Err.NOT_FOUND


def _atr_drive(tmp_path: Path, *new_args: str) -> tuple[Any, Any, Path, Any]:
    import threading

    from pclink_ng.atr import AtrImage
    from pclink_ng.atr import main as atr_main
    from pclink_ng.bootdisk import AtrDisk
    from pclink_ng.protocol import DEVICE_ID
    from pclink_ng.server import NgServer
    from pclink_ng.sio import SioBus, Timing
    from pclink_ng.transport import LoopbackCable

    disk = tmp_path / "dos.atr"
    atr_main(["new", str(disk), *new_args])
    (tmp_path / "r").mkdir()
    cable = LoopbackCable(command_line=True)
    bus = SioBus(cable.server, {DEVICE_ID, DISK1_ID}, Timing.none())
    server = NgServer(bus, {1: tmp_path / "r"}, AtrDisk(AtrImage.load(disk)))
    stop = threading.Event()
    thread = threading.Thread(target=server.serve_forever, args=(stop,), daemon=True)
    thread.start()
    return cable.atari, stop, disk, thread


def _disk_cmd(port: Any, cmd: int, n: int = 0, send: bytes | None = None, reply: int = 0) -> tuple[int, bytes]:
    port.send_command(CommandFrame(DISK1_ID, cmd, n & 0xFF, n >> 8).pack())
    assert port.read(1) == bytes((ACK,))
    if send is not None:
        port.write(send + bytes((sio_checksum(send),)))
        assert port.read(1) == bytes((ACK,))
    done = port.read(1)[0]
    data = b""
    if reply:
        raw = port.read(reply + 1)
        assert sio_checksum(raw[:reply]) == raw[reply]
        data = raw[:reply]
    return done, data


def test_atr_as_d1_enhanced(tmp_path: Path) -> None:
    port, stop, disk, thread = _atr_drive(tmp_path, "--ed")
    try:
        done, st = _disk_cmd(port, 0x53, reply=4)
        assert done == COMPLETE and st[0] == 0x80  # enhanced, not protected
        done, percom = _disk_cmd(port, 0x4E, reply=12)
        assert percom[:4] == bytes((40, 0, 0, 26)) and percom[5] == 4 and percom[6:8] == b"\x00\x80"
        done, vtoc2 = _disk_cmd(port, 0x52, 1024, reply=128)
        assert done == COMPLETE and vtoc2[122:124] == (303).to_bytes(2, "little")
        sector = bytes(range(128))
        assert _disk_cmd(port, 0x57, 1000, send=sector)[0] == COMPLETE
        assert _disk_cmd(port, 0x52, 1000, reply=128)[1] == sector
        assert _disk_cmd(port, 0x52, 1041, reply=128)[0] == ERROR
        assert _disk_cmd(port, 0x21, reply=128)[0] == ERROR  # single-density format on an ED disk
        assert disk.read_bytes()[16 + 999 * 128 : 16 + 1000 * 128] == sector  # written through
        done, bad = _disk_cmd(port, 0x22, reply=128)
        assert done == COMPLETE and bad == b"\xff" * 128
    finally:
        stop.set()
        thread.join(2)
    assert disk.read_bytes()[16:] == bytes(1040 * 128)


def test_atr_as_d1_double_density(tmp_path: Path) -> None:
    port, stop, disk, thread = _atr_drive(tmp_path, "--dd")
    try:
        assert _disk_cmd(port, 0x53, reply=4)[1][0] == 0x20
        assert len(_disk_cmd(port, 0x52, 3, reply=128)[1]) == 128  # boot sectors stay 128 bytes
        data = bytes(range(256))
        assert _disk_cmd(port, 0x50, 400, send=data)[0] == COMPLETE
        assert _disk_cmd(port, 0x52, 400, reply=256)[1] == data
    finally:
        stop.set()
        thread.join(2)


def test_dup_directory_mode_7(link: Link) -> None:
    """DOS 2.x DUP opens the directory with ICAX1 = 7; FMS treats bit 1 as 'directory'."""
    (link.root / "seen.txt").write_bytes(b"x")
    a = link.atari
    assert a.open(1, 7, "*.*") == 1
    result, data = a.read(1)
    assert result in (1, 3, Err.EOF) and b"seen.txt" in data
    a.close(1)


def test_log_names_files(link: Link, caplog: pytest.LogCaptureFixture) -> None:
    import logging

    caplog.set_level(logging.INFO, logger="pclink_ng")
    link.atari.write_file("My Long Name.bas", b"x" * 300)
    link.atari.open(1, Mode.READ, "missing.txt")
    lines = [r.getMessage() for r in caplog.records]
    assert "OPEN    #1 H1:My Long Name.bas (write) -> OK" in lines
    assert "CLOSE   #1 H1:My Long Name.bas (300 bytes written) -> OK" in lines
    assert "OPEN    #1 H1:missing.txt (read) -> NOT_FOUND (170): missing.txt" in lines
    assert not any(line.startswith("WRITE") for line in lines)  # data calls only with -vv


def test_rtime_clock(tmp_path: Path) -> None:
    import threading
    from datetime import datetime

    from pclink_ng.protocol import DEVICE_ID
    from pclink_ng.rtime import RTIME_ID, RtimeDevice
    from pclink_ng.server import NgServer
    from pclink_ng.sio import NAK, SioBus, Timing
    from pclink_ng.transport import LoopbackCable

    cable = LoopbackCable(command_line=True)
    bus = SioBus(cable.server, {DEVICE_ID, RTIME_ID}, Timing.none())
    server = NgServer(bus, {1: tmp_path}, rtime=RtimeDevice(lambda: datetime(2026, 12, 12, 21, 30, 5)))
    stop = threading.Event()
    thread = threading.Thread(target=server.serve_forever, args=(stop,), daemon=True)
    thread.start()
    port = cable.atari
    try:
        port.send_command(CommandFrame(RTIME_ID, 0x93, 0xEE, 0xA0).pack())
        assert port.read(1) == bytes((ACK,))
        assert port.read(1) == bytes((COMPLETE,))
        raw = port.read(7)
        assert raw[:6] == bytes((12, 12, 26, 21, 30, 5)) and sio_checksum(raw[:6]) == raw[6]
        port.send_command(CommandFrame(RTIME_ID, 0x55, 0, 0).pack())  # URL submit: not supported
        assert port.read(1) == bytes((NAK,))
    finally:
        stop.set()
        thread.join(2)


def test_loader_open_relocates_xex(link: Link) -> None:
    from pclink_ng.xexfix import RUNAD, Segment, build, parse

    xex = build([Segment(0x0C00, b"\x11" * 0x800), Segment(RUNAD, b"\x00\x0c")])
    (link.root / "game.xex").write_bytes(xex)
    assert link.atari.read_file("game.xex") == xex  # plain reads are untouched
    a = link.atari
    assert a.open(1, Mode.READ, "game.xex", aux2=0x07) == 1
    data = b""
    while True:
        result, chunk = a.read(1, 128)
        data += chunk
        if result != 1:
            break
    a.close(1)
    segs = parse(data)
    assert segs is not None and all(s.end <= 0x0700 or s.start >= 0x0E00 for s in segs)
