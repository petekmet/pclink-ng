# PCLink-NG handler (`H:`)

A resident CIO handler in 6502 assembly (MADS). It installs itself in HATABS as
`H:`, raises MEMLO, and forwards every CIO call over SIO to the pclink-ng server.
See [../docs/DESIGN.md](../docs/DESIGN.md) for the memory map and the protocol.

**Status:** first draft. It has not been assembled or run yet.

## Build

```
make            # build/hng.boot, build/hng.xex, build/hng.atr, build/AUTORUN.SYS
make MADS=~/bin/mads
```

Assembly options (pass to MADS with `-d:`): `CODE_ORG` (default `$0700`),
`DEVID` (SIO id, default `$6E`), `DEVLETTER` (default `'H'`), `BUFSIZE`
(default 128).

## Load

- **Server as boot disk:** `pclink-ng-server --boot handler/build/hng.boot ...`,
  with no other D1: on the bus, then power on the Atari (with BASIC if you want it).
- **ATR:** mount `build/hng.atr` as D1: on FujiNet, SIO2SD or any drive emulator.
- **XEX:** `build/hng.xex` from a DOS-less loader that does not use `$0700`
  (otherwise rebuild with `-d:CODE_ORG=...`).
- **With DOS 2.x:** copy `build/AUTORUN.SYS` onto the DOS disk. DOS loads it at
  $3000; it lowers RAMTOP to $9A, reopens the screen below it and moves the
  handler to $9A00-$9FFF, so DUP (which overwrites memory above DOS) can't hit
  it. MEMLO stays DOS's. Needs RAMTOP $A0 or higher at load time (BASIC on or
  off); otherwise it quietly installs nothing. No DOSVEC menu in this build.

Then, in BASIC:

```
10 OPEN #1,8,0,"H:My Long File Name.txt"
20 PRINT #1;"HELLO FROM THE ATARI"
30 CLOSE #1
LIST "H:programs/test listing.lst"
XIO 42,#2,0,0,"H:New Folder"
```

## Files

| File | |
|---|---|
| `src/hng.asm` | The handler: boot record, HATABS install, CIO entry points, buffering, SIO |
| `src/atari.inc` | OS equates |
