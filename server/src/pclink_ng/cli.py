"""Command-line entry point: ``pclink-ng-server --port /dev/cu.usbserial-XXXX --root-dir ~/atari``."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from . import __version__
from .atr import AtrImage
from .bootdisk import AtrDisk, BootDisk, DiskDevice, load_image
from .protocol import DEVICE_ID, DISK1_ID
from .rtime import RTIME_ID, RtimeDevice
from .server import NgServer, make_backend
from .sio import STANDARD_BAUD, SerialTransport, SioBus, Timing, divisor_to_baud


def _link(text: str) -> tuple[int, Path]:
    unit, sep, path = text.partition("=")
    if not sep or not unit.isdigit() or not 1 <= int(unit) <= 15:
        raise argparse.ArgumentTypeError("expected N=DIR or N=DISK.atr with N from 1 to 15")
    return int(unit), Path(path).expanduser()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pclink-ng-server",
        description="Serve host directories to the PCLink-NG H: handler over SIO (H1: .. H15:).",
    )
    p.add_argument("-p", "--port", required=True, help="serial device, e.g. /dev/cu.usbserial-A10KJ3")
    p.add_argument("-r", "--root-dir", type=Path, help="directory served as unit 1 (H: and H1:)")
    p.add_argument("--link", type=_link, action="append", default=[], metavar="N=DIR",
                   help="serve DIR, or a DOS 2.x disk image N=DISK.atr, as unit N (repeatable)")
    p.add_argument("--device-id", type=lambda s: int(s, 0), default=DEVICE_ID,
                   help=f"SIO bus id (default ${DEVICE_ID:02X}; must match the handler build)")
    p.add_argument("--boot", type=Path, metavar="IMAGE",
                   help="also act as D1: (only with no real D1:): a handler boot image (hng.boot) "
                        "or a whole disk image (.atr, read/write, e.g. DOS 2.5)")
    p.add_argument("--no-rtime", action="store_true",
                   help="don't answer as the APE-time clock (SIO $45, e.g. SDX APETIME); "
                        "use when another device on the bus already does")
    p.add_argument("--menu", type=Path, metavar="XEX",
                   help="menu program served as H:@MENU (default: menu.xex next to the --boot image)")
    p.add_argument("-b", "--baud", type=int, default=STANDARD_BAUD, help="standard speed (default 19200)")
    p.add_argument("--hs-index", type=int, metavar="DIV", help="answer the high-speed poll with this POKEY divisor")
    p.add_argument("--command-line", choices=("ri", "dsr", "cts", "cd", "none"), default="ri",
                   help="modem line wired to SIO /COMMAND (default ri; none = software framing)")
    p.add_argument("--invert-command", action="store_true",
                   help="treat an inactive modem line as /COMMAND asserted")
    p.add_argument("--t2-us", type=int, default=800, help="delay before ACK in microseconds")
    p.add_argument("--t5-us", type=int, default=1500,
                   help="delay between ACK and COMPLETE in microseconds (default 1500)")
    p.add_argument("--data-us", type=int, default=3000,
                   help="delay between COMPLETE and a data frame in microseconds (default 3000)")
    p.add_argument("-v", "--verbose", action="count", default=0,
                   help="-v logs requests, -vv adds SIO hex dumps")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    level = logging.WARNING if args.verbose == 0 else logging.INFO if args.verbose == 1 else logging.DEBUG
    logging.basicConfig(level=level, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    roots: dict[int, Path] = dict(args.link)
    if args.root_dir is not None:
        roots[1] = args.root_dir.expanduser()
    if not roots:
        parser.error("give --root-dir and/or --link N=DIR")
    for n, path in roots.items():
        is_atr = path.suffix.lower() == ".atr" and path.is_file()
        if not (path.is_dir() or is_atr):
            parser.error(f"H{n}: {path} is not a directory or an .atr file")

    boot: DiskDevice | None = None
    boot_atr = args.boot is not None and args.boot.suffix.lower() == ".atr"
    if args.boot is not None:
        boot_path = args.boot.expanduser()
        if boot_atr:
            if any(p.expanduser().resolve() == boot_path.resolve() for p in roots.values()):
                parser.error(f"{boot_path} can't be both D1: (--boot) and an H: unit (--link)")
            try:
                boot = AtrDisk(AtrImage.load(boot_path))
            except (OSError, ValueError) as e:
                parser.error(f"--boot {boot_path}: {e}")
        else:
            boot = BootDisk(load_image(boot_path))
    menu: Path | None = args.menu.expanduser() if args.menu else None
    if menu is None and args.boot and not boot_atr:
        candidate = args.boot.expanduser().parent / "menu.xex"
        menu = candidate if candidate.is_file() else None
    if menu is not None and not menu.is_file():
        parser.error(f"--menu {menu} is not a file")
    rtime = None if args.no_rtime else RtimeDevice()
    ids = {args.device_id} | ({DISK1_ID} if boot else set()) | ({RTIME_ID} if rtime else set())
    transport = SerialTransport(args.port, args.baud, args.command_line, args.invert_command)
    timing = Timing(t2=args.t2_us / 1e6, t5=args.t5_us / 1e6, data=args.data_us / 1e6)
    bus = SioBus(transport, ids, timing, args.baud, args.hs_index)
    try:
        backends = {n: make_backend(p) for n, p in roots.items()}
    except ValueError as e:
        parser.error(str(e))
    server = NgServer(bus, backends, boot, args.device_id, menu, rtime)
    log = logging.getLogger("pclink_ng")
    for n, vol in sorted(backends.items()):
        log.warning("H%d: is %s", n, vol.describe())
    if boot:
        if boot_atr:
            log.warning("D1: is the disk image %s%s", args.boot,
                        ", read-only" if isinstance(boot, AtrDisk) and boot.image.read_only else "")
        else:
            log.warning("booting the handler as D1: from %s", args.boot)
    if rtime:
        log.warning("clock: answering APE-time requests (SIO $45) with this Mac's local time")
    if menu:
        log.warning("menu (H:@MENU) is %s", menu)
    if args.hs_index is not None:
        log.warning("high speed: divisor %d, %d baud", args.hs_index, divisor_to_baud(args.hs_index))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close_all()
        transport.close()
    return 0
