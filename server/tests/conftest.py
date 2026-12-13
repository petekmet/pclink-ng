from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from pclink_ng.atr import main as atr_main
from pclink_ng.bootdisk import BootDisk
from pclink_ng.client import AtariHandler
from pclink_ng.protocol import DEVICE_ID, DISK1_ID
from pclink_ng.server import NgServer
from pclink_ng.sio import SioBus, Timing
from pclink_ng.transport import LoopbackCable

BOOT_IMAGE = bytes((0, 3, 0x00, 0x07, 0x10, 0x07, 0x18, 0x60)) + bytes(range(256)) + b"END"


@dataclass
class Link:
    atari: AtariHandler
    root: Path
    server: NgServer
    cable: LoopbackCable


def _start(tmp_path: Path, command_line: bool) -> Iterator[Link]:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "unit2").mkdir()
    atr_main(["new", str(tmp_path / "disk.atr")])
    cable = LoopbackCable(command_line=command_line)
    bus = SioBus(cable.server, {DEVICE_ID, DISK1_ID}, Timing.none())
    server = NgServer(bus, {1: root, 2: tmp_path / "unit2", 3: tmp_path / "disk.atr"}, BootDisk(BOOT_IMAGE.ljust(384, b"\0")))
    stop = threading.Event()
    thread = threading.Thread(target=server.serve_forever, args=(stop,), daemon=True)
    thread.start()
    try:
        atari = AtariHandler(cable.atari)
        atari.hello()
        yield Link(atari, root, server, cable)
    finally:
        stop.set()
        thread.join(2)
        server.close_all()


@pytest.fixture
def link(tmp_path: Path) -> Iterator[Link]:
    yield from _start(tmp_path, command_line=True)


@pytest.fixture
def soft_link(tmp_path: Path) -> Iterator[Link]:
    yield from _start(tmp_path, command_line=False)
