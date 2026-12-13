from __future__ import annotations

import pytest

from pclink_ng.xexfix import RUNAD, Segment, build, parse, relocate


def _load(xex: bytes) -> tuple[bytearray, int | None]:
    """Load an XEX into a 64K memory image the way the handler's loader does (no INIT)."""
    mem = bytearray(65536)
    segs = parse(xex)
    assert segs is not None
    for s in segs:
        mem[s.start : s.end] = s.data
    run = int.from_bytes(mem[RUNAD : RUNAD + 2], "little")
    return mem, run


def _boulder_like() -> bytes:
    body = bytes((i * 7 + 3) & 0xFF for i in range(0x66A2 - 0x0C00))
    return build([Segment(0x0C00, body), Segment(RUNAD, (0x6676).to_bytes(2, "little"))])


def test_no_overlap_is_unchanged() -> None:
    xex = build([Segment(0x2000, b"\x60" * 10), Segment(RUNAD, b"\x00\x20")])
    assert relocate(xex, 0x07) is xex or relocate(xex, 0x07) == xex
    assert relocate(b"not an xex", 0x07) == b"not an xex"
    assert relocate(_boulder_like(), 0) == _boulder_like()  # no loader flag


def test_nothing_loads_into_the_handler() -> None:
    out = relocate(_boulder_like(), 0x07)
    segs = parse(out)
    assert segs is not None
    for s in segs:
        assert s.end <= 0x0700 or s.start >= 0x0E00, f"{s.start:04X}-{s.end:04X}"


def test_stub_restores_memory_and_runs_the_game() -> None:
    py65 = pytest.importorskip("py65.devices.mpu6502")
    original = _boulder_like()
    want, want_run = _load(original)
    mem, stub = _load(relocate(original, 0x07))
    mem[0x0700:0x0E00] = b"\xee" * 0x700  # the handler, about to be overwritten
    cpu = py65.MPU()
    cpu.memory = mem
    cpu.pc = stub
    for _ in range(200000):
        if cpu.pc == want_run:
            break
        cpu.step()
    assert cpu.pc == want_run
    assert mem[0x0C00:0x66A2] == want[0x0C00:0x66A2]
    assert mem[0x0244] == 1  # COLDST: RESET reboots


def test_partial_page_and_multiple_segments() -> None:
    py65 = pytest.importorskip("py65.devices.mpu6502")
    original = build([
        Segment(0x0600, bytes(range(256)) * 3),  # $0600-$08FF: spans into the handler
        Segment(0x0D80, b"\x42" * 0x200),  # $0D80-$0F7F: tail of the handler and beyond
        Segment(0x3000, b"\x60"),
        Segment(RUNAD, b"\x00\x30"),
    ])
    want, run = _load(original)
    mem, stub = _load(relocate(original, 0x07))
    cpu = py65.MPU()
    cpu.memory = mem
    cpu.pc = stub
    for _ in range(100000):
        if cpu.pc == run:
            break
        cpu.step()
    assert cpu.pc == run
    assert mem[0x0600:0x0F80] == want[0x0600:0x0F80]
