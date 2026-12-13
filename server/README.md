# PCLink-NG server

Serves host directories to the PCLink-NG `H:` handler over an SIO serial cable
(SIO2PC style, /COMMAND on RI by default). See
[../docs/DESIGN.md](../docs/DESIGN.md) for the protocol.

The SIO layer (`sio.py`, `transport.py`) is forked from
[pclink-server](../../pclink-server); the rest is new.

## Install and run

```
python3 -m venv venv && . venv/bin/activate
pip install -e '.[dev]'
pclink-ng-server --port /dev/cu.usbserial-XXXX --root-dir ~/atari -v
pclink-ng-server --port /dev/cu.usbserial-XXXX --root-dir ~/atari \
    --link 2=~/atari/games --boot ../handler/build/hng.boot
```

If the server sees no command frames, your cable may wire /COMMAND to another
modem line: try `--command-line dsr` (or `cts`, `cd`, `none`). The server waits
1.5 ms between ACK and COMPLETE (`--t5-us`) and 3 ms between COMPLETE and a data
frame (`--data-us`). With shorter gaps the Atari occasionally missed a COMPLETE
or a data frame over USB serial and stalled until its timeout.

`H:` and `H1:` are `--root-dir`; `--link N=DIR` adds `HN:`. `--link N=DISK.atr`
serves a DOS 2.x disk image as `HN:` (8.3 names, no folders; see DESIGN.md 4.4).
`python -m pclink_ng.atr new blank.atr` (add `--dd` or `--ed` for double or enhanced density) makes an empty one, and
`python -m pclink_ng.atr dir disk.atr` lists one, and
`python -m pclink_ng.atr put disk.atr FILE [NAME]` copies a host file onto one.

`--boot` makes the server answer as D1:, so only use it when nothing else is D1:.
Given the handler's boot image (`hng.boot`) it boots straight into H: (no DOS).
Given a `.atr` it serves that whole disk read/write, like a 1050 (single, double
and enhanced density), so a real DOS can boot from the host. To have DOS 2.5 and
H: together, copy the handler's AUTORUN build onto the DOS disk:

```
python -m pclink_ng.atr put dos25.atr ../handler/build/AUTORUN.SYS
pclink-ng-server -p PORT -r ~/atari --boot dos25.atr
```

A real drive can share the bus as D2: (or higher).

The server also answers as the APE-time clock (SIO device `$45`, command `$93`,
the same as RespeQt, APE and FujiNet): six bytes of the Mac's local time, read by
SpartaDOS X `APETIME`, BW-DOS/MyDOS APE clock drivers and similar. Turn it off
with `--no-rtime` if another device on the bus (FujiNet, RespeQt) already does.

## Test

```
pytest
mypy
```

The tests run the server against `pclink_ng.client.AtariHandler`, a Python model
of the handler, over an in-memory cable. No hardware needed.

## Layout

| Module | |
|---|---|
| `protocol.py` | Command letters, DAUX1 packing, frame sizes, XIO and open-mode numbers |
| `errors.py` | CIO result codes, `errno` mapping |
| `backend.py` | What the server needs from a unit's storage |
| `atr.py` | ATR images and the DOS 2.x file system, as a unit |
| `vfs.py` | One unit's view of a host folder: spec parsing, sandbox, case-insensitive and wildcard lookup, listings |
| `channels.py` | Open files and directory listings, one per IOCB |
| `server.py` | `NgServer`: dispatch, retry dedup, XIO |
| `rtime.py` | APE-time clock on SIO `$45` |
| `bootdisk.py` | D1: boot emulation, ATR writer (`python -m pclink_ng.bootdisk in.boot out.atr`) |
| `client.py` | Simulated handler for tests |
| `sio.py`, `transport.py` | SIO framing and the loopback cable, from pclink-server |
| `cli.py` | `pclink-ng-server` |
