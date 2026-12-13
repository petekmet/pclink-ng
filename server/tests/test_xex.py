"""Checks on the 6502 build outputs (skipped when the handler is not built)."""

from __future__ import annotations

import re
import struct
from pathlib import Path

import pytest

BUILD = Path(__file__).resolve().parents[2] / "handler" / "build"
RUNAD, INITAD = 0x02E0, 0x02E2


def segments(data: bytes) -> list[tuple[int, int]]:
    """(start, end) of each segment, the way the handler's XIO 40 parses them."""
    assert data[:2] == b"\xff\xff"
    pos, out = 2, []
    while pos < len(data):
        start, = struct.unpack_from("<H", data, pos)
        pos += 2
        if start == 0xFFFF:
            start, = struct.unpack_from("<H", data, pos)
            pos += 2
        end, = struct.unpack_from("<H", data, pos)
        pos += 2
        assert end >= start
        out.append((start, end))
        pos += end - start + 1
    assert pos == len(data)
    return out


def labels() -> dict[str, int]:
    text = (BUILD / "hng.lab").read_text()
    return {m[2]: int(m[1], 16) for m in re.finditer(r"^\S+\s+([0-9A-F]{4})\s+(\S+)$", text, re.M)}


@pytest.mark.skipif(not (BUILD / "menu.xex").exists(), reason="handler not built")
def test_menu_xex_loads_clear_of_the_handler() -> None:
    lab = labels()
    lo, hi = lab["BOOT_HDR"], lab["END_RESIDENT"]
    segs = segments((BUILD / "menu.xex").read_bytes())
    assert (RUNAD, RUNAD + 1) in segs
    for start, end in segs:
        if (start, end) in ((RUNAD, RUNAD + 1), (INITAD, INITAD + 1)):
            continue
        assert end < lo or start >= hi, f"segment {start:04X}-{end:04X} hits the handler"
