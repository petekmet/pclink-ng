# PCLink-NG

Two parts that share one protocol, described in `docs/DESIGN.md` (keep it in sync
with the code):

- `handler/`: MADS 6502 source for the resident `H:` CIO handler. Build with `make`.
- `server/`: Python 3.10+ package `pclink_ng`. Run `pytest` and `mypy` in `server/`.

`server/src/pclink_ng/client.py` models the handler's wire behaviour (toggle bit,
STATUS after ERROR). When the handler's protocol use changes, change the model too.

The SIO layer is forked from `../pclink-server`. Do not push to a remote unless asked.
