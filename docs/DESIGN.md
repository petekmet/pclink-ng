# PCLink-NG design

Status: draft v0.1 (2026-12-06). Nothing here has run on real hardware yet.

PCLink-NG gives an Atari 8-bit a host directory as a CIO device, `H:`, with long
file names and real paths. The Atari side is a small resident CIO handler. The
host side is a Python server that does all the filesystem work. They talk over the
SIO bus with a new command set, not the PCLink parameter block.

Goals:

- Long names and long paths: `OPEN #1,4,0,"H:games/Boulder Dash (1984).xex"`.
- Everything a program does through CIO works on `H:`: BASIC `LOAD`/`SAVE`/
  `ENTER`/`LIST`, `OPEN`/`GET`/`PUT`/`INPUT`/`PRINT`, `NOTE`/`POINT`, and `XIO` for
  rename, delete, lock, mkdir, rmdir, chdir.
- No DOS needed. The handler boots on its own (the server can serve it as D1:).
- The handler stays small (target: under 1.5 KB including its buffer).
- Retries on the SIO bus never repeat a write or skip data.

Non-goals: SpartaDOS X or DOS 2 compatibility, sector-level access, running
alongside a DOS that also wants `$0700`.

## 1. System overview

```
 Atari                                       Host
 ┌──────────────┐                            ┌──────────────────────────┐
 │ BASIC / app  │                            │ pclink-ng server (Python)│
 │      │ CIO   │                            │  SioBus  (from pclink-   │
 │ ┌────▼─────┐ │   SIO bus, device $6E      │           server sio.py) │
 │ │ H: hndlr │◄├────────────────────────────┤►  NgServer dispatch      │
 │ │ (resident│ │   commands I S O C R W P   │   Volume (sandbox, long  │
 │ │  $0700)  │ │   T X Q ?                  │     names, wildcards)    │
 │ └──────────┘ │                            │   channels[8] per IOCB   │
 └──────────────┘                            │   BootDisk (optional D1:)│
                                             └──────────────────────────┘
```

The handler is thin: it parses nothing but the `Hn:` prefix, buffers bytes for
GET/PUT, and forwards every other request. The server owns paths, the current
directory, name matching, open files, and error mapping.

## 2. Handler

### 2.1 Loading

Two builds come from one source (`handler/src/hng.asm`):

| Build | File | How it gets in memory | Reset survival |
|---|---|---|---|
| Boot image (default) | `build/hng.boot`, `build/hng.atr` | OS disk boot: the server answers as D1: and serves the image (`--boot`), or mount `hng.atr` on FujiNet/SIO2SD/any drive emulator | The boot header's DOSINI field points at `install`; the OS calls it on every RESET |
| XEX | `build/hng.xex` | Any DOS-less XEX loader | `xex_init` chains DOSINI and sets bit 0 of `BOOT?` |

The boot image is a standard boot record: flags, sector count, load address
(`$0700`), DOSINI address (`install`), then the boot continuation (`CLC`/`RTS`) and
the code. Because there is no DOS, `$0700` is free, so this is where it sits.

The XEX build is also assembled at `$0700` by default. That clashes with loaders
that live there themselves, so build it with `-d:CODE_ORG=$xxxx` for those. A
relocatable build is on the roadmap.

### 2.2 Install (`install`, runs at boot and on every RESET)

1. Find the `H` entry in HATABS (`$031A`, 3-byte entries) or the first empty one,
   and point it at the handler table.
2. Set MEMLO to `end_resident`. The OS resets MEMLO on RESET, so this runs every
   time. BASIC reads MEMLO after DOSINI, so it sees the raised value.
3. Clear the handler state (buffer owner, channel table, toggle bit).
4. Send `I` (HELLO). The server closes every channel it still has open. A missing
   server is not an error here: `H:` then simply returns device timeout (138).
5. Boot build only: point DOSVEC at `dos_entry`, so BASIC's `DOS` command and a
   boot without a cartridge open the menu (3.10). The XEX build leaves DOSVEC
   alone, because a real DOS may own it.

The device letter (`DEVLETTER`, default `H`) and the SIO device id (`DEVID`,
default `$6E`) are assembly-time constants.

### 2.3 Memory map (default build, BUFSIZE = 128)

| Address | Size | Contents |
|---|---|---|
| `$0700` | 6 | Boot record header (boot build only) |
| `$0706` | 2 | Boot continuation `CLC`/`RTS` |
| | 16 | Handler table: OPEN-1, CLOSE-1, GET-1, PUT-1, STATUS-1, SPECIAL-1, `JMP install` |
| | ~1000 | Code, including the XIO 40 loader |
| | ~200 | Menu stub at `dos_entry` (boot build only) |
| | ~30 | State: `cur`, `owner`, `bdir`, `bidx`, `bcnt`, `tog`, loader scratch, `chmode[8]`, `chunit[8]` |
| | 4 | `stat`: STATUS reply |
| | 258 | `buf`: one shared SIO buffer |
| `end_resident` | | new MEMLO: `$0DB2` (boot build), `$0CF8` (XEX build); the AUTORUN build ends at `$9FEE` and leaves MEMLO to DOS |

The exact end is printed by the assembler (`make` prints MEMLO). An `ert` guard
stops the build if it grows past `$0E00`.

Zero page: the handler uses only CIO's ZIOCB (`$20`–`$2F`) and keeps its own
state in its own RAM, so it never collides with BASIC or an application.

Putting the handler under the OS ROM on XL/XE machines (to keep MEMLO at `$0700`)
is on the roadmap. It needs a small low-memory trampoline that banks PORTB with
interrupts and NMIs handled, so it is not in v1.

### 2.4 Channels and the shared buffer

The IOCB number (0–7, `ICIDNO/16`) is the channel number on the wire, so OPEN
never has to ask the server for a handle. The handler keeps `chmode[i]` (ICAX1 of
the open, 0 = closed) and `chunit[i]` (the `n` of `Hn:`).

CIO calls the handler's GET and PUT entries once per byte, so the handler
buffers. There is one shared data area (`buf+2`, BUFSIZE bytes) with an owner
channel and a direction:

- **GET** on the owner channel in read direction takes the next byte. Otherwise
  the handler *releases* the buffer (below) and fills it with one `R` command for
  this channel.
- **PUT** on the owner channel in write direction stores the byte, and sends `W`
  when the buffer is full. Otherwise it releases the buffer first.
- **Release**: a write buffer is flushed with `W`. A read buffer with `k` unread
  bytes sends `P` (seek, relative, −k) so the server's file position matches what
  the program actually consumed. Then nobody owns the buffer.
- **CLOSE** flushes a write buffer, drops a read buffer without seeking, and sends
  `C`.
- OPEN, XIO, NOTE and POINT release the buffer first, so the same 258 bytes also
  hold request and reply frames.

Programs that alternate between two open files pay one extra `P` per switch.
Programs that read or write one file at a time (nearly all of them) do not.

### 2.5 CIO entry points

| CIO | Handler action |
|---|---|
| OPEN | `O` with `[ICAX1, ICAX2, spec]` |
| CLOSE | flush, `C` |
| GET | buffered, `R` |
| PUT | buffered, `W` |
| STATUS | open channel: 1 locally. Closed channel: `X` with ICCOM `$0D` (does the file exist / is it locked) |
| SPECIAL (XIO) | NOTE, POINT and file length locally via `T`/`P`; everything else as `X` |

The *spec* is everything after the `:` of `H:`/`Hn:` up to EOL (`$9B`) or NUL, at
most 253 bytes. The handler does not interpret it.

## 3. SIO protocol

### 3.1 Command frame

| Byte | Field | Value |
|---|---|---|
| DDEVIC+DUNIT−1 | device | `$6E` (DUNIT is always 1) |
| DCOMND | command | one of the letters below |
| DAUX1 | channel byte | bit 7 `T` toggle, bits 6–3 unit (0–15), bits 2–0 IOCB |
| DAUX2 | length | data frame length `N`; 0 means 256 |

The unit lives in DAUX1 instead of DUNIT because DUNIT adds to the bus id: units
1–9 would occupy `$6E`–`$76` and collide with FujiNet (`$70`–`$78`).

`$6E` is not used by any device we know of (PCLink is `$6F`, FujiNet `$70`+). Both
ends make it configurable in case that turns out wrong.

### 3.2 Commands

"Write" means the Atari sends a data frame, "read" means the device does.

| Cmd | Name | Dir | Data frame | Dedup | Meaning |
|---|---|---|---|---|---|
| `I` `$49` | HELLO | read | 8 bytes | no | DAUX1 = handler protocol version. Server closes all channels and forgets the dedup state. Reply below |
| `S` `$53` | STATUS | read | 4 bytes | no | `[last_result, flags, proto, 0]`. Never changes state |
| `O` `$4F` | OPEN | write | N | yes | `[ICAX1, ICAX2, spec…]` |
| `C` `$43` | CLOSE | none | — | yes | Close the channel. Closing a closed channel is OK |
| `R` `$52` | READ | read | N+2, N ≤ 254 | yes | Reply `[result, count, data[N]]`, data padded |
| `W` `$57` | WRITE | write | N | yes | Write N bytes at the channel's position |
| `P` `$50` | SEEK | write | 5 | yes | `[whence, offset int32 LE]`; whence 0 = start, 1 = current (signed), 2 = end |
| `T` `$54` | TELL | read | 9 | no | `[result, position u32 LE, length u32 LE]` |
| `X` `$58` | SPECIAL | write | N | yes | `[ICCOM, ICAX1, ICAX2, spec…]`, see 3.5 |
| `Q` `$51` | QUERY | read | N | no | Reply data of the last `X`: `[result, len, data…]`, padded to N |
| `?` `$3F` | HS POLL | read | 1 | no | POKEY divisor for high speed (same as PCLink, for a future fast SIO routine) |

HELLO reply: `'N' 'G' proto max_read units_lo units_hi flags 0`. `units` is a
bitmap of served units (bit n = `Hn:`). `max_read` is the largest N for `R`.

### 3.3 Results and errors

Write-direction and no-data commands report the result with the SIO
acknowledgement: `C` (COMPLETE) means result 1. On any other result the device
sends `E` (ERROR). The OS then returns 144 (device done error) to the handler,
which sends `S` and takes the real code from byte 0. So the common, successful
case costs one SIO transaction.

Read-direction commands always answer `C` and carry the result in the frame
(`R`, `T`, `Q` byte 0). This avoids relying on what the OS does with a data frame
that follows `E`.

The device NAKs only malformed command frames: unknown command, bad length, IOCB
out of range. A data frame with a bad checksum gets a data NAK and is not
executed, so the OS retry runs it.

### 3.4 Retry safety (the toggle bit)

The OS retries a whole SIO command when it misses or garbles the device's answer.
For OPEN, CLOSE, READ, WRITE, SEEK and SPECIAL a second execution would be wrong
(a write appended twice, a read that skips a block, "file exists" from a repeated
mkdir). So:

- The handler flips its `T` bit before each of those commands, and only those.
- The server remembers the last of those commands it executed: command, DAUX1,
  DAUX2 and data frame, plus its result and reply frame. If the next one of those
  commands is byte-for-byte identical, it is a retry: the server sends the stored
  answer and does not execute it again.
- HELLO clears the memory.

Two genuine, consecutive commands always differ in `T`, so they are never mistaken
for a retry. STATUS, TELL and QUERY are idempotent and neither flip `T` nor touch
the memory.

### 3.5 SPECIAL (XIO) codes

Codes 32–38 are the DOS 2 ones. Codes from 39 up follow SpartaDOS X where we are
confident of its numbering; this needs checking against the SDX manual before v1
is frozen.

| ICCOM | Name | Spec | Where | Notes |
|---|---|---|---|---|
| `$0D` 13 | STATUS | file | server | 1 exists, 167 locked, 170 not found |
| `$20` 32 | RENAME | `dir/old,new` | server | `old` may be a wildcard with exactly one match. If `new` contains `/`, the entry moves (within the unit) |
| `$21` 33 | DELETE | file or wildcard | server | Files only. 170 if nothing matched |
| `$23` 35 | LOCK | file or wildcard | server | Clears the host owner-write bit |
| `$24` 36 | UNLOCK | file or wildcard | server | Sets it |
| `$25` 37 | POINT | — | handler | Position = ICAX3 + 256·ICAX4 + 65536·ICAX5, sent as `P` |
| `$26` 38 | NOTE | — | handler | `T`, position into ICAX3–5 |
| `$27` 39 | FILE LENGTH | — | handler | `T`, length into ICAX3–5 |
| `$28` 40 | BINARY LOAD | file | handler | Loads an XEX through the XIO's own IOCB (it must be closed), calls INITAD after each segment that sets it and RUNAD at the end. 180 if not an XEX, 181 if a segment would overwrite the handler (`CODE_ORG`..MEMLO−1). The loader opens the file with ICAX2 = the handler's first page; the server (`xexfix.py`) then moves bytes aimed at that page and the next six to a free area and adds a RUN stub that copies them into place, sets COLDST and jumps to the original RUN address, so 181 only remains when there is no free area or no RUN address. See 3.10 |
| `$29` 41 | CHDIR | dir | server | Per unit, kept on the server |
| `$2A` 42 | MKDIR | dir | server | |
| `$2B` 43 | RMDIR | dir | server | 167 if not empty |
| `$30` 48 | GETCWD | `Hn:` | server + `Q` | The handler copies the path into the XIO buffer (up to ICBLL−1 bytes) plus EOL |
| `$31` 49 | DISK FREE | `Hn:` | server + `Q` | Free and total KB, two u32 LE, into the XIO buffer |

Positions are 24 bits in ICAX3–5 (16 MB). The wire carries 32 bits.

### 3.6 Open modes (ICAX1)

| Mode | Meaning |
|---|---|
| 4 | Read an existing file |
| 6 | Directory listing (text, see 3.8). Spec is a directory, a pattern, or empty |
| 8 | Write: create or truncate |
| 9 | Append: create if missing |
| 12 | Update: read and write an existing file |

### 3.7 Paths and names

- Separator `/`. `>` and `\` are accepted too. A leading separator means the unit's
  root. `..` (or a lone `<`) is the parent.
- The server holds a current directory per unit (`XIO 41`), like PCLink.
- Lookup tries the exact name, then a case-insensitive match (Atari keyboards
  type upper case by default), then a wildcard match when the name has `*` or `?`
  and matches exactly one entry.
- Names are ATASCII `$20`–`$7A` plus `|`, except `* ? / \ > :` . ATASCII and ASCII
  agree on that range except `` ` `` (`$60`, a diamond glyph on the Atari).
- A host name with characters outside that set is shown with `?` in their place.
  Because `?` is a wildcard, such a file still opens as long as the pattern is
  unique. (A proper ATASCII/UTF-8 mapping for international characters is on the
  roadmap.)
- Every resolved path is checked to stay inside the unit's root after symlinks are
  resolved, as in pclink-server's `vfs.Volume`.
- Hidden host files (leading `.`) are not listed and cannot be opened.

### 3.8 Directory listing (OPEN mode 6)

The server renders the listing as ATASCII text lines ending in EOL when the
channel opens; the handler reads it with ordinary `R` commands. ICAX2 picks the
format:

ICAX2 = 0, for people (`INPUT` or `LIST`-style viewing):

```
   12345 Boulder Dash (1984).xex
*    512 locked.txt
   <DIR> games
1234 MB FREE
```

ICAX2 = `$80`, for programs: a fixed-width prefix, then the name, which may contain
anything:

```
F 00003039 2026-12-06 21:11 Boulder Dash (1984).xex
L 00000200 2026-11-02 08:00 locked.txt
D 00000000 2026-10-01 12:00 games
```

`F` file, `L` locked file, `D` directory. Size is hex.

### 3.9 Error codes

Standard CIO codes, plus the SpartaDOS X ones for path problems.

| Code | Hex | Meaning | Typical host cause |
|---|---|---|---|
| 1 | `$01` | OK | |
| 3 | `$03` | OK, these were the last bytes (READ only) | |
| 129 | `$81` | IOCB already open | |
| 131 | `$83` | Channel is write-only | |
| 132 | `$84` | Invalid command | unknown open mode |
| 133 | `$85` | Channel not open | |
| 134 | `$86` | Bad IOCB number | |
| 135 | `$87` | Channel is read-only | |
| 136 | `$88` | End of file | |
| 138 | `$8A` | Device timeout | server not running |
| 139 | `$8B` | Device NAK | malformed command |
| 144 | `$90` | Device done error | only seen if STATUS also fails |
| 146 | `$92` | Function not implemented | unknown XIO |
| 150 | `$96` | Path not found | `ENOTDIR`, missing directory |
| 151 | `$97` | File exists | `EEXIST` |
| 160 | `$A0` | Unit not served | `Hn:` with no root |
| 162 | `$A2` | Disk full | `ENOSPC`, `EDQUOT` |
| 165 | `$A5` | Bad file name | illegal character, too long, `ENAMETOOLONG` |
| 166 | `$A6` | Bad position | seek before 0, or past end on a read-only channel |
| 167 | `$A7` | File locked / directory not empty / read-only disk image | `EACCES`, `EPERM`, `ENOTEMPTY`, `EROFS` |
| 169 | `$A9` | Directory full (64 files on a DOS 2 disk) | |
| 170 | `$AA` | File not found | `ENOENT`, no wildcard match |
| 171 | `$AB` | Access outside the root | sandbox violation |
| 173 | `$AD` | Host I/O error | `EIO` and anything unmapped |
| 180 | `$B4` | Not a binary (XEX) file | handler only, XIO 40 |
| 181 | `$B5` | Load would overwrite the handler | handler only, XIO 40 |

### 3.10 Menu (`DOS`)

The boot build points DOSVEC at `dos_entry`. The OS jumps there after a boot
without a cartridge (on an XL/XE, power on holding OPTION), and Atari BASIC's
`DOS` command jumps there too.

- `DOSVEC+0`: binary-load `H:@MENU` on IOCB #1 and run it. When the server has no
  menu, print `H: LOAD ERROR nnn`, wait for a key and go back to the cartridge
  (warm start, so a BASIC program survives); without a cartridge, try again.
- `DOSVEC+6`: a byte, non-zero once a program was started through `DOSVEC+3`
  (cleared by install, so by RESET and boot).
- `DOSVEC+3`: A/Y point at a file spec ending in EOL. Binary-load and run that
  file, then show the menu again. A load error is printed, then a key returns to
  the menu. The menu starts programs this way rather than with XIO 40 itself,
  because the program usually overwrites the menu while it loads.

`@MENU` is the only special name in the protocol: a read OPEN of exactly `@MENU`
(any case, any unit, any current directory) opens the server's `--menu` file
(default: `menu.xex` next to the `--boot` image). Write OPENs and every other
command treat it as an ordinary name.

The menu (`handler/src/menu.asm`, loads at `$8000`) reads the current directory
in machine format and lists folders and `*.XEX`, `*.COM` and `*.EXE` files, 18
per screen with letters A–R. A letter enters a folder (XIO 41) or starts a
program; SPACE pages, `-` goes up a folder, ESC goes back to BASIC: a warm start (the BASIC program survives) when the
cartridge is on and no program was started (`DOSVEC+6` = 0); otherwise a reboot
(SEI, NMIEN = 0, COLDST = 1, PORTB = `$FF`, `JMP ($FFFC)`), after which the OS
switches BASIC on again and the handler boots again. Before
starting a program on an XL/XE with built-in BASIC on, it switches BASIC off
(PORTB bit 1, BASICF = 1, GINTLK = TRIG3 so the XL OS VBI does not lock up), sets
RAMTOP to `$C0` and reopens E:. A program can
return to the menu with `JMP (DOSVEC)`.

## 4. Server

### 4.1 Layout (`server/src/pclink_ng/`)

| Module | Role | Origin |
|---|---|---|
| `sio.py` | Command frames, checksum, ACK/NAK/COMPLETE/ERROR timing, /COMMAND or software framing, high-speed switch | Forked from pclink-server; now answers a *set* of device ids |
| `transport.py` | `LoopbackCable` for tests | Copied from pclink-server |
| `protocol.py` | Command letters, DAUX packing, frame sizes, XIO and mode numbers | New |
| `errors.py` | CIO codes, `errno` → code | New |
| `backend.py` | `Backend` protocol: what the server needs from a unit (open, XIO, cwd, free space) | New |
| `atr.py` | `AtrImage` (sectors of an ATR file), `Dos2Fs` (DOS 2.0/2.5 file system), `AtrVolume` (a disk as a unit); `python -m pclink_ng.atr new/dir` | New |
| `vfs.py` | `Volume`: host-directory backend: spec parsing, sandbox, case-insensitive and wildcard lookup, name mapping, listings | New, ideas from pclink-server's `vfs.Volume` |
| `channels.py` | `FileChannel`, `DirChannel`, `MemoryChannel` (whole file in memory, written back on CLOSE) | New |
| `server.py` | `NgServer`: dispatch, dedup memory, per-unit volumes, eight channels | New |
| `bootdisk.py` | Optional D1: that serves the handler boot image; ATR writer | New |
| `client.py` | Simulated handler (`AtariHandler`) speaking the wire protocol, with CIO-level helpers | New, for tests and as a reference |
| `cli.py` | `pclink-ng-server` | Adapted from pclink-server |

### 4.2 Request flow

```
SioBus.next_command() ─► NgServer.handle(frame)
   device $31 and --boot ─► BootDisk.handle
   unknown cmd / bad aux ─► NAK
   ACK
   write-dir: recv_frame(N) ─ bad ─► data NAK, stop (OS retries)
                             ─ ok ─► data ACK
   dedup cmd identical to last ─► resend stored answer, stop
   execute ─► (result, reply)
   read-dir: COMPLETE + frame
   other:    COMPLETE if result == 1 else ERROR
   remember last_result (for S) and, for dedup cmds, the transaction
```

Units map to host directories (`--root-dir` for `H1:`, `--link N=DIR` for more).
`H:` with no number is unit 1 (CIO sets ICDNO to 1).

### 4.3 Boot disk

With `--boot build/hng.boot` the server also answers device `$31` (D1:) for
status and sector reads, serving the image as 128-byte sectors. Only use it when no
real D1: is on the bus. `python -m pclink_ng.bootdisk build/hng.boot hng.atr` wraps
the image in an ATR for FujiNet or SIO2SD instead.

### 4.4 Disk-image units (DOS 2.x)

A unit can be a DOS 2.x disk instead of a host folder: `--link 2=games.atr`
serves the image as `H2:`. The server talks to every unit through the `Backend`
protocol (`backend.py`), so the handler and the wire protocol don't change.

`atr.py` has three layers. `AtrImage` is a `SectorDevice` (1-based sector read and
write). A real 1050 on a second SIO port, with the server as the bus host, will be a
second `SectorDevice`, which is roadmap item 8. `Dos2Fs` is the DOS 2 file system on
any sector device. `AtrVolume` maps H: requests onto it.

| Format | Read | Write |
|---|---|---|
| Single density, 720 × 128 | yes | yes |
| Double density, 720 × 256 (first 3 sectors 128) | yes | yes |
| Enhanced density, 1040 × 128 (DOS 2.5) | yes | yes: VTOC2 (sector 1024) kept in step; a disk whose VTOC2 copy of the bitmap disagrees with the VTOC is opened read-only |
| MyDOS, SpartaDOS, larger disks | no | no |

Behaviour on a DOS 2 unit:

- Names are 8.3, A–Z, 0–9, `_` and `@`, first character not a digit, matched case-insensitively. Anything else is 165 (bad name).
- There are no folders. A spec with a folder is 150, MKDIR/RMDIR are 146, CHDIR accepts only `/`, and GETCWD is `/`.
- Files are read whole at OPEN and written back whole at CLOSE (`MemoryChannel`). So a full disk (162) or a full directory (169) is reported by CLOSE, and the disk is untouched.
- Each change is written to the image file at once (temporary file, then rename). An image without write permission on the host is served read-only.
- Listing mode 6 in human format looks like DOS 2's own: `* NAME     EXT 012` with the size in sectors and `NNN FREE SECTORS` at the end. The machine format (`$80`) is the same as for host folders, with the size in bytes, so the menu works unchanged.
- A sector chain with the wrong file number or a loop is 173 (I/O error), not wrong data.

`python -m pclink_ng.atr new disk.atr [--dd | --ed]` creates an empty DOS 2.x disk (not
bootable, no DOS.SYS). `python -m pclink_ng.atr dir disk.atr` lists one.

Checked against three real DOS 2 single-density disks from the FujiNet repository:
every chain is complete, and each file starts with the XEX `$FFFF` header.

### 4.5 Testing

`pytest` runs the server against `client.AtariHandler` over `LoopbackCable`, the
same pattern as pclink-server's tests: hello, long-name files in nested
directories, EOF results, listings, rename/delete/lock/mkdir/rmdir/chdir/getcwd,
error codes, the sandbox, seek/tell, retry dedup and data-frame NAKs, and the boot
disk.

The handler has no automated tests yet. The next step is running it in Altirra
(or atari800) against the server over a NetSIO or SIO2PC bridge.

## 5. Roadmap

1. Assemble and debug the handler in an emulator; measure the real MEMLO.
2. ~~`XIO 40` binary load, then a tiny menu/command shell set as DOSVEC.~~ Done
   (3.10); not yet tested on hardware.
3. A built-in high-speed SIO routine (the server already answers `?`).
4. Relocatable XEX build, and an under-ROM build for XL/XE.
5. ATASCII ↔ UTF-8 name mapping.
6. NetSIO/TCP transport so emulators can talk to the server directly.
7. Port the server side to the ESP32 PCLink firmware.
8. Real drives: a host-side SIO driver that sends commands to a 1050 on a second
   serial port, as a `SectorDevice` for `Dos2Fs`. Prototype in Python, then move it to
   the ESP32 together with item 7. Also: MyDOS.
