# PCLink-NG

Long file names and real paths for Atari 8-bit computers, without SpartaDOS X.

- [`handler/`](handler/): a resident CIO handler (`H:`) in 6502 assembly (MADS).
  It boots on its own, hooks HATABS, and forwards CIO calls over SIO.
- [`server/`](server/): the Python server that does the filesystem work on the
  host.
- [`docs/DESIGN.md`](docs/DESIGN.md): memory layout, SIO command set and frames,
  error codes, server architecture, roadmap.

```
OPEN #1,4,0,"H:games/Boulder Dash (1984).xex"
```

Status: design draft plus a scaffold. The server passes its tests against a
simulated handler. The handler has not been assembled or run yet.
