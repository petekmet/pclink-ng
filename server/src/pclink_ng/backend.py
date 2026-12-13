"""What the server needs from a unit's storage.

Two implementations:

* :class:`pclink_ng.vfs.Volume`: a host directory (long names, folders).
* :class:`pclink_ng.atr.AtrVolume`: a DOS 2.x disk, from an ATR image file now and
  from a real drive on a second SIO port later (anything with sector read/write).
"""

from __future__ import annotations

from typing import Protocol

from .channels import Channel


class Backend(Protocol):
    def open(self, unit: int, mode: int, aux2: int, spec: bytes) -> Channel:
        """OPEN in ``mode`` (4, 6, 8, 9, 12).  Raises ``CioError``."""
        ...

    def special(self, code: int, spec: bytes) -> bytes:
        """A channel-less XIO (DESIGN.md 3.5) except GETCWD and DFREE.  Returns the
        QUERY reply, usually empty."""
        ...

    def getcwd(self) -> str: ...

    def free_kb(self) -> tuple[int, int]:
        """``(free, total)`` in KB."""
        ...

    def describe(self) -> str:
        """For the startup log."""
        ...
