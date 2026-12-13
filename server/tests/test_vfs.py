from __future__ import annotations

import os
from pathlib import Path

import pytest

from pclink_ng import vfs
from pclink_ng.errors import CioError, Err


@pytest.fixture
def vol(tmp_path: Path) -> vfs.Volume:
    root = tmp_path / "root"
    (root / "Games" / "Arcade").mkdir(parents=True)
    (root / "Games" / "Boulder Dash (1984).xex").write_bytes(b"x" * 10)
    (root / "readme.TXT").write_text("hi")
    (root / ".hidden").write_text("no")
    (root / "café.txt").write_text("unicode")
    return vfs.Volume(root)


def test_parse_spec() -> None:
    assert vfs.parse_spec(b"a/b>c\\d") == (False, ["a", "b", "c", "d"], False)
    assert vfs.parse_spec(b"/x/../y/\x9bjunk") == (True, ["x", "..", "y"], True)
    assert vfs.parse_spec(b"<\x00") == (False, [".."], False)
    assert vfs.parse_spec(b"./a") == (False, ["a"], False)


def test_names() -> None:
    assert vfs.is_valid_name("Boulder Dash (1984).xex")
    assert not vfs.is_valid_name(".profile")
    assert not vfs.is_valid_name("a*b")
    assert not vfs.is_valid_name("a:b")
    assert not vfs.is_valid_name("x" * 256)
    assert vfs.display_name("café.txt") == "caf?.txt"
    assert vfs.match("*.XEX", "Boulder Dash (1984).xex")
    assert vfs.match("b?ulder*", "Boulder Dash (1984).xex")
    assert not vfs.match("*.com", "x.xex")
    assert vfs.match("[a].txt", "[a].txt")  # brackets are literal


def test_case_insensitive_lookup(vol: vfs.Volume) -> None:
    assert vol.resolve(b"GAMES/BOULDER DASH (1984).XEX").name == "Boulder Dash (1984).xex"
    assert vol.resolve(b"README.txt").name == "readme.TXT"


def test_wildcard_lookup_must_be_unique(vol: vfs.Volume) -> None:
    assert vol.resolve(b"caf?.txt").name == "café.txt"
    with pytest.raises(CioError) as e:
        vol.resolve(b"*.txt")  # readme.TXT and café.txt
    assert e.value.code == Err.NOT_FOUND


def test_hidden_files_invisible(vol: vfs.Volume) -> None:
    with pytest.raises(CioError):
        vol.resolve(b".hidden")
    assert all(e.name != ".hidden" for e in vol.entries(vol.root))


def test_sandbox(vol: vfs.Volume, tmp_path: Path) -> None:
    with pytest.raises(CioError) as e:
        vol.resolve(b"../outside")
    assert e.value.code == Err.OUTSIDE_ROOT
    (tmp_path / "secret").write_text("s")
    os.symlink(tmp_path / "secret", vol.root / "link")
    with pytest.raises(CioError) as e:
        vol.resolve(b"link")
    assert e.value.code == Err.OUTSIDE_ROOT


def test_missing_directory(vol: vfs.Volume) -> None:
    with pytest.raises(CioError) as e:
        vol.resolve(b"nope/file")
    assert e.value.code == Err.PATH_NOT_FOUND


def test_chdir_and_relative(vol: vfs.Volume) -> None:
    vol.chdir(b"games/arcade")
    assert vol.getcwd() == "/Games/Arcade"
    assert vol.resolve(b"../Boulder*").name == "Boulder Dash (1984).xex"
    assert vol.resolve(b"/readme.txt").name == "readme.TXT"
    vol.chdir(b"/")
    assert vol.getcwd() == "/"


def test_resolve_new_reuses_existing_case(vol: vfs.Volume) -> None:
    assert vol.resolve_new(b"README.TXT").name == "readme.TXT"
    assert vol.resolve_new(b"Games/New File.txt") == vol.root / "Games" / "New File.txt"
    with pytest.raises(CioError) as e:
        vol.resolve_new(b"bad*name")
    assert e.value.code == Err.BAD_NAME


def test_listing_formats(vol: vfs.Volume) -> None:
    human = vol.listing(b"games", machine=False).split(b"\x9b")
    assert human[0] == b"   <DIR> Arcade"
    assert human[1] == b"      10 Boulder Dash (1984).xex"
    assert b"FREE" in human[2]
    machine = vol.listing(b"games/*.xex", machine=True).split(b"\x9b")
    assert machine[0].startswith(b"F 0000000A ")
    assert machine[0].endswith(b" Boulder Dash (1984).xex")
    assert machine[1] == b""
