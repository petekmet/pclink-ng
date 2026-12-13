"""Make an Atari XEX loadable when it overlaps the H: handler (DESIGN.md 3.10).

The handler's loader (XIO 40, used by the menu) can't load bytes over its own
code while it is running.  When it opens a file for loading it passes, in ICAX2,
the page where the handler starts; the server then rewrites the program:

* every byte that would land in the handler's area ``[lo, lo + HANDLER_SPAN)`` is
  loaded into a free area instead;
* a short copy routine is added there and becomes the program's RUN address: it
  copies those bytes into place, sets COLDST so RESET reboots (the handler that
  DOSINI points to is gone by then), and jumps to the original RUN address.

INIT segments still run during the load, as before.  An INIT that needs bytes in
the handler's area can't work this way; the log warns when that may happen.
Files that don't overlap, and files that aren't XEX, are served unchanged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

log = logging.getLogger("pclink_ng")

HANDLER_SPAN = 0x0700  # pages lo..lo+6: covers $0700-$0DFF and $9A00-$A000 builds
RUNAD = 0x02E0
INITAD = 0x02E2
COLDST = 0x0244
#: Where the copy area may go: above low memory, below the screen with BASIC on.
FREE_LO = 0x0E00
FREE_HI = 0x9C00


@dataclass
class Segment:
    start: int
    data: bytes

    @property
    def end(self) -> int:  # exclusive
        return self.start + len(self.data)


def parse(data: bytes) -> list[Segment] | None:
    """Segments of an XEX, or ``None`` if it isn't one."""
    if len(data) < 6 or data[:2] != b"\xff\xff":
        return None
    out: list[Segment] = []
    i = 2
    while i < len(data):
        if i + 4 > len(data):
            return out if out else None  # trailing junk: keep what parsed, as the loader does
        start = int.from_bytes(data[i : i + 2], "little")
        if start == 0xFFFF:
            i += 2
            continue
        end = int.from_bytes(data[i + 2 : i + 4], "little")
        if end < start:
            return None
        n = end - start + 1
        out.append(Segment(start, data[i + 4 : i + 4 + n]))
        i += 4 + n
    return out


def build(segments: list[Segment]) -> bytes:
    out = bytearray(b"\xff\xff")
    for s in segments:
        out += s.start.to_bytes(2, "little") + (s.end - 1).to_bytes(2, "little") + s.data
    return bytes(out)


def _word(v: int) -> bytes:
    return v.to_bytes(2, "little")


def _copy_code(src: int, dst: int, n: int) -> bytes:
    """6502: copy n bytes src -> dst (no overlap), page by page."""
    code = bytearray()
    off = 0
    while n - off >= 256:
        # LDY #0 / l: LDA src,Y / STA dst,Y / INY / BNE l
        code += b"\xa0\x00" + b"\xb9" + _word(src + off) + b"\x99" + _word(dst + off) + b"\xc8\xd0\xf7"
        off += 256
    rest = n - off
    if rest:
        # LDY #0 / l: LDA src,Y / STA dst,Y / INY / CPY #rest / BNE l
        code += (b"\xa0\x00" + b"\xb9" + _word(src + off) + b"\x99" + _word(dst + off)
                 + b"\xc8\xc0" + bytes((rest,)) + b"\xd0\xf5")
    return bytes(code)


def relocate(data: bytes, handler_page: int) -> bytes:
    """``data`` rewritten so nothing loads into the handler; unchanged if not needed."""
    segments = parse(data)
    if segments is None or handler_page == 0:
        return data
    lo = handler_page << 8
    hi = lo + HANDLER_SPAN
    moved: list[tuple[int, bytes]] = []  # (destination, bytes)
    kept: list[Segment] = []
    run: int | None = None
    for s in segments:
        if s.start == RUNAD and len(s.data) >= 2:
            run = int.from_bytes(s.data[:2], "little")
            if len(s.data) > 2:  # RUNAD and INITAD in one segment
                kept.append(Segment(s.start + 2, s.data[2:]))
            continue
        if s.end <= lo or s.start >= hi:
            kept.append(s)
            continue
        a, b = max(s.start, lo), min(s.end, hi)
        if s.start < a:
            kept.append(Segment(s.start, s.data[: a - s.start]))
        moved.append((a, s.data[a - s.start : b - s.start]))
        if b < s.end:
            kept.append(Segment(b, s.data[b - s.start :]))
    if not moved:
        return data
    if run is None:
        log.warning("XEX overlaps the handler but has no RUN address; served unchanged")
        return data

    total = sum(len(m) for _, m in moved)
    stub_len = sum(len(_copy_code(0, 0, len(m))) for _, m in moved) + 5 + 3  # COLDST + JMP
    need = total + stub_len
    used = sorted([(s.start, s.end) for s in kept] + [(lo, hi)])
    area = _free_area(used, need)
    if area is None:
        log.warning("XEX overlaps the handler and has no %d free bytes to stage it; served unchanged", need)
        return data

    staged: list[Segment] = []
    stub = bytearray()
    at = area
    for dst, chunk in moved:
        staged.append(Segment(at, chunk))
        stub += _copy_code(at, dst, len(chunk))
        at += len(chunk)
    stub_at = at
    stub += b"\xa9\x01\x8d" + _word(COLDST)  # LDA #1 / STA COLDST: RESET reboots
    stub += b"\x4c" + _word(run)  # JMP run
    if any(s.start <= INITAD < s.end for s in kept):
        log.info("XEX has INIT segments; they run before the relocated bytes are in place")
    log.info("XEX: %d bytes moved off the handler ($%04X-$%04X) to $%04X, copied back at RUN",
             total, lo, hi - 1, area)
    out = kept + staged + [Segment(stub_at, bytes(stub)), Segment(RUNAD, _word(stub_at))]
    return build(out)


def _free_area(used: list[tuple[int, int]], need: int) -> int | None:
    """Highest start address of a gap of ``need`` bytes in [FREE_LO, FREE_HI)."""
    top = FREE_HI
    for start, end in sorted(used, key=lambda r: -r[1]):
        if end <= FREE_LO:
            break
        if end < top and top - end >= need:
            return top - need
        top = min(top, start)
        if top <= FREE_LO:
            return None
    if top - FREE_LO >= need:
        return top - need
    return None
