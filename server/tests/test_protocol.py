from __future__ import annotations

import pytest

from pclink_ng.protocol import Cmd, data_size, frame_len, pack_aux1, split_aux1


def test_aux1_round_trip() -> None:
    for iocb in range(8):
        for unit in range(16):
            for t in (False, True):
                assert split_aux1(pack_aux1(iocb, unit, t)) == (iocb, unit, t)


def test_aux1_layout() -> None:
    assert pack_aux1(1, 1, False) == 0x09
    assert pack_aux1(7, 15, True) == 0xFF


def test_aux1_range() -> None:
    with pytest.raises(ValueError):
        pack_aux1(8, 1, False)


def test_frame_sizes() -> None:
    assert frame_len(0) == 256
    assert data_size(Cmd.OPEN, 10) == 10
    assert data_size(Cmd.WRITE, 0) == 256
    assert data_size(Cmd.READ, 128) == 130
    assert data_size(Cmd.READ, 255) == -1
    assert data_size(Cmd.READ, 0) == -1
    assert data_size(Cmd.SEEK, 5) == 5
    assert data_size(Cmd.SEEK, 4) == -1
    assert data_size(Cmd.CLOSE, 0) is None
    assert data_size(Cmd.HELLO, 0) == 8
