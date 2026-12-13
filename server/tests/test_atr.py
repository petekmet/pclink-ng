"""DOS 2.x disk images (ATR) as H: units."""

from __future__ import annotations

from pathlib import Path

import pytest

from pclink_ng import atr
from pclink_ng.atr import VTOC, AtrImage, AtrVolume, Dos2Fs
from pclink_ng.errors import CioError, Err
from pclink_ng.protocol import Mode, Xio


def blank(dd: bool = False) -> AtrImage:
    img = AtrImage.blank(256 if dd else 128)
    Dos2Fs.format(img)
    return img


@pytest.fixture(params=[False, True], ids=["sd", "dd"])
def fs(request: pytest.FixtureRequest) -> Dos2Fs:
    return Dos2Fs(blank(request.param))


def test_format(fs: Dos2Fs) -> None:
    vtoc = fs.dev.read_sector(VTOC)
    assert vtoc[0] == 2
    assert fs.free_sectors() == 707
    assert fs.entries() == []


def test_write_read_round_trip(fs: Dos2Fs) -> None:
    data = bytes(range(256)) * 20  # spans many sectors, last one short
    fs.write("GAME.XEX", data)
    e = fs.find("game.xex")
    assert e is not None and e.count == -(-len(data) // fs.data_bytes)
    assert fs.read(e) == data
    assert fs.free_sectors() == 707 - e.count
    vtoc = fs.dev.read_sector(VTOC)
    for n in fs.chain(e):
        assert not Dos2Fs._is_free(vtoc, n)


def test_empty_file_takes_one_sector(fs: Dos2Fs) -> None:
    fs.write("EMPTY", b"")
    e = fs.find("EMPTY")
    assert e is not None and e.count == 1 and fs.read(e) == b""


def test_overwrite_frees_old_sectors(fs: Dos2Fs) -> None:
    fs.write("A.TXT", b"x" * 5000)
    fs.write("A.TXT", b"y" * 10)
    e = fs.find("A.TXT")
    assert e is not None and fs.read(e) == b"y" * 10
    assert fs.free_sectors() == 706
    assert len(fs.entries()) == 1


def test_delete_lock_rename(fs: Dos2Fs) -> None:
    fs.write("A.TXT", b"abc")
    e = fs.find("A.TXT")
    assert e is not None
    fs.set_locked(e, True)
    with pytest.raises(CioError) as err:
        fs.delete(e)
    assert err.value.code == Err.LOCKED
    fs.set_locked(e, False)
    fs.rename(e, "B.TXT")
    assert fs.find("A.TXT") is None and fs.find("B.TXT") is not None
    fs.delete(e)
    assert fs.entries() == [] and fs.free_sectors() == 707
    fs.write("C.TXT", b"reuses the slot")
    assert fs.entries()[0].index == 0


def test_bad_names(fs: Dos2Fs) -> None:
    for name in ("Long File Name.txt", "TOOLONGNAME", "A.TOOL", "1ABC", "A B"):
        with pytest.raises(CioError) as err:
            fs.write(name, b"")
        assert err.value.code == Err.BAD_NAME


def test_directory_full(fs: Dos2Fs) -> None:
    for i in range(64):
        fs.write(f"F{i}", b"")
    with pytest.raises(CioError) as err:
        fs.write("ONEMORE", b"")
    assert err.value.code == Err.DIR_FULL


def test_disk_full(fs: Dos2Fs) -> None:
    with pytest.raises(CioError) as err:
        fs.write("BIG", bytes(fs.data_bytes * 708))
    assert err.value.code == Err.DISK_FULL
    assert fs.free_sectors() == 707 and fs.entries() == []


def test_image_file_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "disk.atr"
    assert atr.main(["new", str(path)]) == 0
    assert path.stat().st_size == 16 + 720 * 128
    vol = AtrVolume.open_image(path)
    vol.fs.write("HELLO.TXT", b"hi")
    again = AtrVolume.open_image(path)  # flushed to the file
    e = again.fs.find("HELLO.TXT")
    assert e is not None and again.fs.read(e) == b"hi"
    dd = tmp_path / "dd.atr"
    atr.main(["new", str(dd), "--dd"])
    assert dd.stat().st_size == 16 + 3 * 128 + 717 * 256


def test_enhanced_without_vtoc2_copy_is_read_only() -> None:
    img = AtrImage.blank(128, 1040)
    sd = blank()
    for n in range(1, 721):
        img.write_sector(n, sd.read_sector(n))
    # a file whose second sector lives above 719, as DOS 2.5 writes them
    Dos2Fs(sd)  # sanity
    img.write_sector(4, b"A" * 125 + bytes(((0 << 2) | (1000 >> 8), 1000 & 0xFF, 125)))
    img.write_sector(1000, b"B" * 3 + bytes(122) + bytes((0, 0, 3)))
    img.write_sector(361, bytes((0x42, 2, 0, 4, 0)) + b"ED      DAT")
    fs = Dos2Fs(img)
    assert fs.enhanced and fs.read_only
    e = fs.find("ED.DAT")
    assert e is not None and fs.read(e) == b"A" * 125 + b"BBB"
    with pytest.raises(CioError) as err:
        fs.write("NEW", b"")
    assert err.value.code == Err.LOCKED


def test_corrupt_chain_is_an_io_error(fs: Dos2Fs) -> None:
    fs.write("A", b"x" * 300)
    e = fs.find("A")
    assert e is not None
    first = fs.chain(e)[0]
    raw = bytearray(fs.dev.read_sector(first))
    raw[fs.data_bytes] = (5 << 2) | (raw[fs.data_bytes] & 3)  # wrong file number
    fs.dev.write_sector(first, bytes(raw))
    with pytest.raises(CioError) as err:
        fs.read(e)
    assert err.value.code == Err.IO_ERROR


# ---------------------------------------------------------------- the Backend


@pytest.fixture
def vol() -> AtrVolume:
    return AtrVolume(blank(), "test")


def write(vol: AtrVolume, spec: bytes, data: bytes, mode: int = Mode.WRITE) -> None:
    ch = vol.open(1, mode, 0, spec)
    ch.write(data)
    ch.close()


def read(vol: AtrVolume, spec: bytes) -> bytes:
    ch = vol.open(1, Mode.READ, 0, spec)
    out = b""
    while True:
        data, result = ch.read(128)
        out += data
        if result != Err.OK:
            return out


def test_backend_files(vol: AtrVolume) -> None:
    write(vol, b"/hello.txt", b"one ")
    write(vol, b"HELLO.TXT", b"two", Mode.APPEND)
    assert read(vol, b"hello.txt") == b"one two"
    assert read(vol, b"H*.TXT") == b"one two"
    ch = vol.open(1, Mode.UPDATE, 0, b"HELLO.TXT")
    ch.seek(0, 4)
    ch.write(b"TWO")
    ch.close()
    assert read(vol, b"HELLO.TXT") == b"one TWO"


def test_backend_errors(vol: AtrVolume) -> None:
    for spec, mode, code in [
        (b"MISSING", Mode.READ, Err.NOT_FOUND),
        (b"dir/file", Mode.READ, Err.PATH_NOT_FOUND),
        (b"My Long Name.txt", Mode.WRITE, Err.BAD_NAME),
        (b"MISSING", Mode.UPDATE, Err.NOT_FOUND),
    ]:
        with pytest.raises(CioError) as err:
            vol.open(1, mode, 0, spec)
        assert err.value.code == code, spec


def test_backend_xio(vol: AtrVolume) -> None:
    write(vol, b"A.TXT", b"a")
    write(vol, b"B.TXT", b"b")
    vol.special(Xio.RENAME, b"A.TXT,C.TXT")
    vol.special(Xio.LOCK, b"*.TXT")
    with pytest.raises(CioError) as err:
        vol.special(Xio.STATUS, b"B.TXT")
    assert err.value.code == Err.LOCKED
    with pytest.raises(CioError):
        vol.special(Xio.DELETE, b"*.TXT")
    assert len(vol.fs.entries()) == 2  # nothing deleted when one file is locked
    vol.special(Xio.UNLOCK, b"*.*")
    vol.special(Xio.DELETE, b"*.TXT")
    assert vol.fs.entries() == []
    vol.special(Xio.CHDIR, b"/")
    for code in (Xio.MKDIR, Xio.RMDIR):
        with pytest.raises(CioError) as err:
            vol.special(code, b"SUB")
        assert err.value.code == Err.NOT_IMPLEMENTED


def test_backend_listing(vol: AtrVolume) -> None:
    write(vol, b"GAME.XEX", b"x" * 300)
    write(vol, b"README", b"r")
    vol.special(Xio.LOCK, b"README")
    human = vol.listing(b"", machine=False).split(b"\x9b")
    assert human[0] == b"  GAME     XEX 003"
    assert human[1] == b"* README       001"
    assert human[2] == b"703 FREE SECTORS"
    machine = vol.listing(b"*.XEX", machine=True).split(b"\x9b")
    assert machine[0].startswith(b"F 0000012C ") and machine[0].endswith(b" GAME.XEX")
    assert machine[1] == b""


def test_enhanced_density_write(tmp_path: Path) -> None:
    from pclink_ng.atr import VTOC2
    path = tmp_path / "ed.atr"
    assert atr.main(["new", str(path), "--ed"]) == 0
    assert path.stat().st_size == 16 + 1040 * 128
    vol = AtrVolume.open_image(path)
    fs = vol.fs
    assert fs.enhanced and not fs.read_only
    assert fs.free_sectors() == 1010
    data = bytes(range(256)) * 400  # 819 sectors: fills the low area, spills above 719
    fs.write("BIG.DAT", data)
    e = fs.find("BIG.DAT")
    assert e is not None and fs.read(e) == data
    chain = fs.chain(e)
    assert max(chain) > 719 and 720 not in chain and max(chain) <= 1023
    assert fs.free_sectors() == 1010 - len(chain)
    v1, v2 = fs.dev.read_sector(VTOC), fs.dev.read_sector(VTOC2)
    assert v1[16:100] == v2[0:84]  # DOS 2.5 keeps the shared range mirrored
    assert int.from_bytes(v1[3:5], "little") == 0  # low area full
    assert int.from_bytes(v2[122:124], "little") == 303 - sum(1 for n in chain if n > 719)
    again = AtrVolume.open_image(path).fs  # flushed, and still consistent
    assert not again.read_only
    e2 = again.find("BIG.DAT")
    assert e2 is not None
    again.delete(e2)
    assert again.free_sectors() == 1010
    with pytest.raises(CioError) as err:
        again.write("HUGE", bytes(125 * 1011))
    assert err.value.code == Err.DISK_FULL


def test_put_tool(tmp_path: Path) -> None:
    disk = tmp_path / "d.atr"
    atr.main(["new", str(disk)])
    src = tmp_path / "hng-autorun.xex"
    src.write_bytes(b"\xff\xff" + bytes(300))
    assert atr.main(["put", str(disk), str(src), "AUTORUN.SYS"]) == 0
    fs = AtrVolume.open_image(disk).fs
    e = fs.find("AUTORUN.SYS")
    assert e is not None and fs.read(e) == src.read_bytes()
