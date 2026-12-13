"""APE-time real-time clock on SIO device $45 (as RespeQt, APE and FujiNet answer it).

Command $93 (and $9A, FujiNet's time-zone variant, served the same here) returns
6 bytes of the host's local time: day, month, year % 100, hour, minute, second.
Read on the Atari by SpartaDOS X ``APETIME``, the R-Time 8 / APE clock drivers
of BW-DOS and MyDOS, and similar tools.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from .sio import CommandFrame, SioBus

log = logging.getLogger("pclink_ng")

RTIME_ID = 0x45
CMD_GET_TIME = 0x93
CMD_GET_TZ_TIME = 0x9A


def ape_time(now: datetime) -> bytes:
    return bytes((now.day, now.month, now.year % 100, now.hour, now.minute, now.second))


class RtimeDevice:
    def __init__(self, clock: Callable[[], datetime] = datetime.now) -> None:
        self.clock = clock

    def handle(self, bus: SioBus, frame: CommandFrame) -> None:
        if frame.command not in (CMD_GET_TIME, CMD_GET_TZ_TIME):
            bus.nak()
            return
        now = self.clock()
        bus.ack()
        bus.complete()
        bus.send_frame(ape_time(now))
        log.info("RTIME   %s", now.strftime("%Y-%m-%d %H:%M:%S"))
