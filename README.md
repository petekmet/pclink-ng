# PCLink-NG

Long file names and real folders for Atari 8-bit computers, served from a Mac or
PC over an SIO2PC cable, with no SpartaDOS X needed.

```
SAVE "H:My Programs/Boulder Dash notes.bas"
OPEN #1,4,0,"H:games/Boulder Dash (1984).xex"
```

- [`handler/`](handler/): the resident CIO handler `H:` in 6502 assembly (MADS),
  a program menu, and small BASIC tools (directory, clock).
- [`server/`](server/): the Python server that does the filesystem work on the host.
- [`docs/DESIGN.md`](docs/DESIGN.md): memory map, SIO command set and frames,
  error codes, server architecture, roadmap.

## What it does

- **`H:` device, `H1:`–`H9:` units.** Any CIO program (BASIC `SAVE`/`LOAD`/`LIST`/
  `ENTER`, `OPEN`/`GET`/`PUT`, `XIO`) reaches host files with long names, spaces,
  folders, rename, delete, lock, MKDIR/RMDIR/CHDIR, NOTE/POINT.
- **Three ways to load the handler.**
  - Boot without DOS: the server answers as D1: and boots `hng.boot` (handler at
    $0700, MEMLO $0DB2).
  - Under DOS 2.5: `AUTORUN.SYS` moves the handler to $9A00 under RAMTOP, out of
    DUP's way.
  - `hng.xex` for DOS-less loaders.
- **Program menu.** Typing `DOS` (or booting without BASIC) lists folders and
  XEX files. Picking one loads and runs it (XIO 40). Programs that load over the
  handler are moved around it by the server and copied into place at RUN time.
- **DOS 2.x disk images as units.** `--link 2=disk.atr` serves an ATR as `H2:`
  (8.3 names). Single, double and enhanced density can be read and written.
- **Disk images as D1:.** `--boot disk.atr` serves a whole ATR as a
  read/write drive, so e.g. DOS 2.5 boots from the host. A real 1050 can sit on
  the bus as D2:.
- **Real-time clock.** The server answers APE-time requests (SIO $45) with the
  host's local time (`APETIME` under SDX, `handler/basic/CLOCK.LST` in BASIC).
- **Readable log.** `-v` logs every OPEN/CLOSE/XIO with IOCB number, file name,
  mode, bytes moved and result. `-vv` adds every READ/WRITE.

## Releases

GitHub Actions builds the handler and menu with MADS 2.1.8 on every push. A tag
`vX.Y.Z` (matching `version` in `server/pyproject.toml`) publishes `hng.boot`,
`hng.xex`, `hng.atr`, `AUTORUN.SYS`, `menu.xex` and `SHA256SUMS` as a
[release](https://github.com/petekmet/pclink-ng/releases).
[esp32-pclink](https://github.com/petekmet/esp32-pclink) pins one release and puts
`hng.boot` and `menu.xex` into the ESP32's flash.

## Quick start

```
cd handler && make MADS=/path/to/mads            # build/hng.boot, AUTORUN.SYS, menu.xex ...
cd ../server && python3 -m venv venv && . venv/bin/activate && pip install -e '.[dev]'
pclink-ng-server -p /dev/cu.usbserial-XXXX -r ~/atari \
    --boot ../handler/build/hng.boot --command-line dsr -v
```

Then power on the Atari with BASIC. `--command-line` must name the modem line your
cable wires to /COMMAND (`ri` by default). See [`server/README.md`](server/README.md)
for all options and [`handler/README.md`](handler/README.md) for build variants.

## Tested on real hardware

All on an Atari with Atari BASIC, a USB SIO2PC cable (FTDI, /COMMAND on DSR) and
the server on macOS, December 2026:

| What | Result |
|---|---|
| Boot from the server (`--boot hng.boot`), H: installed | works |
| `SAVE`/`LOAD`/`LIST`/`ENTER` with long names and spaces | works |
| `NGTEST.LST`: MKDIR, write/read, RENAME, directory, DELETE, RMDIR | all pass |
| Stress test, 709 SIO calls | 0 retries after the timing fix below |
| Program menu: list, load XEX, OPTION-boot straight to menu, ESC back to BASIC or reboot | works |
| XEX overlapping the handler (Boulder Dash, $0C00–$66A1) | loads and runs; RESET reboots to BASIC + H: |
| DOS 2.5 booted from an ATR served as D1:, `AUTORUN.SYS` installs H: | works |
| DUP menu option A (directory) on `H:` | works |
| `SAVE "H2:..."` to a DOS 2 single-density ATR linked as H2: | works |
| APE-time clock read from BASIC (`CLOCK.LST`, `CLOCKDSP.LST`) | works |

Timing: over USB serial the Atari sometimes missed a COMPLETE or data frame and
stalled until its timeout. The server now waits 1.5 ms between ACK and COMPLETE
and 3 ms before a data frame. The handler's SIO timeout is 3 s.

Not yet tested on hardware: a real 1050 as D2: alongside the server, writes to
enhanced-density ATRs checked by real DOS 2.5, RESET while files are open, NOTE/POINT,
and high-speed SIO.

The server has 77 unit and session tests (`pytest` in `server/`, plus `mypy --strict`).
They include a simulated handler on a loopback cable, and the XEX relocation code
run in a 6502 emulator.

## Roadmap

See [`docs/DESIGN.md`](docs/DESIGN.md). Next up is real 1050 drives through the host
(a Python SIO host driver, then an ESP32 or small Linux board), high-speed SIO,
and ATASCII/LF translation for text files.
