"""Host filesystem view for one unit: specs, long names, wildcards, sandbox, listings.

A *spec* is what the Atari program wrote after ``Hn:``, for example
``games/Boulder Dash (1984).xex``.  Rules (DESIGN.md 3.7):

* ``/`` separates components; ``>`` and ``\\`` work too.  A leading separator means
  the unit's root, otherwise the spec is relative to the unit's current directory.
* ``..`` or a lone ``<`` is the parent directory; ``.`` is ignored.
* Lookup tries the exact host name, then a case-insensitive match, then (for names
  with ``*`` or ``?``) a wildcard that must match exactly one entry.
* Host names are shown to the Atari with every character it cannot use replaced
  by ``?``; since ``?`` is a wildcard, such files still open when unambiguous.
* Hidden entries (leading ``.``) are invisible, and every path is checked to stay
  inside the root after symlinks are resolved.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from .channels import Channel, DirChannel, FileChannel
from .errors import CioError, Err
from .protocol import DIR_MACHINE, EOL, Mode, Xio

SEPARATORS = "/>\\"
WILDCARDS = "*?"
MAX_NAME = 255
#: Characters a name may contain: ATASCII $20-$7A and '|', minus separators,
#: wildcards and ':' (which macOS and Windows reject).
_LEGAL = frozenset(chr(c) for c in [*range(0x20, 0x7B), 0x7C]) - set(SEPARATORS + WILDCARDS + ":")


# ---------------------------------------------------------------------- names


def display_name(host_name: str) -> str:
    """The name as the Atari sees it: unusable characters become ``?``."""
    return "".join(c if c in _LEGAL else "?" for c in host_name)


def is_valid_name(name: str) -> bool:
    """True if ``name`` may be created on the host from the Atari."""
    if not name or name in (".", "..") or name.startswith(".") or len(name.encode()) > MAX_NAME:
        return False
    return all(c in _LEGAL for c in name)


def has_wildcard(name: str) -> bool:
    return any(c in WILDCARDS for c in name)


def _pattern(mask: str) -> re.Pattern[str]:
    parts = [".*" if c == "*" else "." if c == "?" else re.escape(c) for c in mask]
    return re.compile("".join(parts), re.IGNORECASE | re.DOTALL)


def match(mask: str, name: str) -> bool:
    """Case-insensitive match of a display name against a ``*``/``?`` mask."""
    return _pattern(mask).fullmatch(name) is not None


def parse_spec(spec: bytes) -> tuple[bool, list[str], bool]:
    """Split a spec into ``(absolute, components, trailing_separator)``.

    The spec ends at the first EOL ($9B) or NUL.  ``<`` becomes ``..`` and ``.`` is
    dropped.
    """
    end = len(spec)
    for i, c in enumerate(spec):
        if c in (0, EOL):
            end = i
            break
    text = spec[:end].decode("latin-1")
    absolute = text[:1] in tuple(SEPARATORS)
    trailing = len(text) > 1 and text[-1] in SEPARATORS
    parts: list[str] = []
    for token in re.split(f"[{re.escape(SEPARATORS)}]", text):
        if token in ("", "."):
            continue
        parts.append(".." if token == "<" else token)
    return absolute, parts, trailing


# ------------------------------------------------------------------ listings


@dataclass
class Entry:
    path: Path | None  # None for entries that are not host files (ATR disks)
    name: str  # display name
    is_dir: bool
    size: int
    mtime: float
    locked: bool


def _listdir(directory: Path) -> list[str]:
    try:
        return os.listdir(directory)
    except OSError:
        return []


def _entry(p: Path) -> Entry | None:
    try:
        st = p.stat()
    except OSError:
        return None
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
        return None
    return Entry(p, display_name(p.name), stat.S_ISDIR(st.st_mode), st.st_size, st.st_mtime,
                 not st.st_mode & stat.S_IWUSR)


def is_locked(p: Path) -> bool:
    return not p.stat().st_mode & stat.S_IWUSR


def set_locked(p: Path, lock: bool) -> None:
    mode = p.stat().st_mode
    p.chmod(mode & ~stat.S_IWUSR if lock else mode | stat.S_IWUSR)


def format_listing(entries: list[Entry], machine: bool, free_kb: int) -> bytes:
    """Render a directory listing as ATASCII lines (DESIGN.md 3.8)."""
    lines: list[str] = []
    for e in entries:
        if machine:
            kind = "D" if e.is_dir else "L" if e.locked else "F"
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.mtime))
            nbytes = 0 if e.is_dir else e.size
            lines.append(f"{kind} {min(nbytes, 0xFFFFFFFF):08X} {stamp} {e.name}")
        else:
            flag = "*" if e.locked and not e.is_dir else " "
            size = "<DIR>" if e.is_dir else str(e.size)
            lines.append(f"{flag}{size:>7} {e.name}")
    if not machine:
        lines.append(f"{free_kb // 1024} MB FREE" if free_kb >= 10240 else f"{free_kb} KB FREE")
    eol = bytes((EOL,))
    return b"".join(line.encode("latin-1", "replace") + eol for line in lines)


# ---------------------------------------------------------------------- volume


class Volume:
    """One unit backed by a host directory (see :class:`~pclink_ng.backend.Backend`),
    plus the unit's current directory.

    ``cwd`` holds exact host names of the directories below ``root``.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise NotADirectoryError(str(self.root))
        self.cwd: list[str] = []

    # -- sandbox

    def check_inside(self, p: Path) -> Path:
        real = p.resolve()
        if real != self.root and not real.is_relative_to(self.root):
            raise CioError(Err.OUTSIDE_ROOT, str(p))
        return p

    # -- directory contents

    def entries(self, directory: Path) -> list[Entry]:
        """Visible entries of ``directory``, sorted case-insensitively."""
        try:
            names = os.listdir(directory)
        except OSError:
            return []
        out = []
        for n in sorted(names, key=lambda s: (s.lower(), s)):
            if n.startswith("."):
                continue
            e = _entry(directory / n)
            if e is not None:
                out.append(e)
        return out

    def lookup(self, directory: Path, name: str) -> Path | None:
        """Host path of the entry of ``directory`` that ``name`` refers to."""
        if name.startswith("."):
            return None
        exact = directory / name
        # lexists() alone is not enough: on a case-insensitive file system (macOS
        # APFS default) "README.TXT" "exists" for readme.txt, and we would hand back
        # the Atari's spelling instead of the real one.
        if (
            not has_wildcard(name)
            and os.path.lexists(exact)
            and _entry(exact) is not None
            and name in _listdir(directory)
        ):
            return exact
        entries = self.entries(directory)
        if has_wildcard(name):
            hits = [e for e in entries if match(name, e.name)]
            return _host(hits[0]) if len(hits) == 1 else None
        low = name.lower()
        for e in entries:
            if _host(e).name.lower() == low:
                return _host(e)
        return None

    # -- specs

    def _walk(self, absolute: bool, parts: list[str]) -> list[str]:
        comps = [] if absolute else list(self.cwd)
        for part in parts:
            if part == "..":
                if not comps:
                    raise CioError(Err.OUTSIDE_ROOT, "above the root")
                comps.pop()
                continue
            hit = self.lookup(self.root.joinpath(*comps), part)
            if hit is None or not hit.is_dir():
                raise CioError(Err.PATH_NOT_FOUND, part)
            comps.append(hit.name)
        self.check_inside(self.root.joinpath(*comps))
        return comps

    def split(self, spec: bytes) -> tuple[Path, str | None]:
        """Resolve all but the last component.  Returns ``(directory, leaf)``;
        ``leaf`` is ``None`` when the spec names a directory (empty, ``..``, or a
        trailing separator)."""
        absolute, parts, trailing = parse_spec(spec)
        if not parts or trailing or parts[-1] == "..":
            return self.root.joinpath(*self._walk(absolute, parts)), None
        directory = self.root.joinpath(*self._walk(absolute, parts[:-1]))
        return directory, parts[-1]

    def resolve_dir(self, spec: bytes) -> Path:
        directory, leaf = self.split(spec)
        if leaf is None:
            return directory
        hit = self.lookup(directory, leaf)
        if hit is None or not hit.is_dir():
            raise CioError(Err.PATH_NOT_FOUND, leaf)
        return self.check_inside(hit)

    def resolve(self, spec: bytes) -> Path:
        """An existing file or directory."""
        directory, leaf = self.split(spec)
        if leaf is None:
            return directory
        hit = self.lookup(directory, leaf)
        if hit is None:
            raise CioError(Err.NOT_FOUND, leaf)
        return self.check_inside(hit)

    def resolve_new(self, spec: bytes) -> Path:
        """Path for a file to create: an existing entry with the same name (any
        case) is reused, otherwise the name must be valid."""
        directory, leaf = self.split(spec)
        if leaf is None:
            raise CioError(Err.BAD_NAME, "no file name")
        if not has_wildcard(leaf):
            hit = self.lookup(directory, leaf)
            if hit is not None:
                return self.check_inside(hit)
        if not is_valid_name(leaf):
            raise CioError(Err.BAD_NAME, leaf)
        return self.check_inside(directory / leaf)

    def matches(self, spec: bytes) -> list[Path]:
        """Every entry a (possibly wildcard) spec names; ``NOT_FOUND`` if none."""
        directory, leaf = self.split(spec)
        if leaf is None:
            raise CioError(Err.BAD_NAME, "no file name")
        if has_wildcard(leaf):
            hits = [_host(e) for e in self.entries(directory) if match(leaf, e.name)]
        else:
            one = self.lookup(directory, leaf)
            hits = [one] if one is not None else []
        if not hits:
            raise CioError(Err.NOT_FOUND, leaf)
        return [self.check_inside(h) for h in hits]

    def listing(self, spec: bytes, machine: bool) -> bytes:
        directory, leaf = self.split(spec)
        mask = "*"
        if leaf is not None:
            hit = None if has_wildcard(leaf) else self.lookup(directory, leaf)
            if hit is not None and hit.is_dir():
                directory = self.check_inside(hit)
            else:
                mask = leaf
        entries = [e for e in self.entries(directory) if match(mask, e.name)]
        return format_listing(entries, machine, self.free_kb()[0])

    # -- current directory, space

    def chdir(self, spec: bytes) -> None:
        directory = self.resolve_dir(spec)
        self.cwd = list(directory.relative_to(self.root).parts)

    def getcwd(self) -> str:
        return "/" + "/".join(display_name(c) for c in self.cwd)

    def free_kb(self) -> tuple[int, int]:
        usage = shutil.disk_usage(self.root)
        return usage.free // 1024, usage.total // 1024

    def describe(self) -> str:
        return str(self.root)

    # -- Backend operations used by the server

    def open(self, unit: int, mode: int, aux2: int, spec: bytes) -> Channel:
        if mode == Mode.DIR:
            return DirChannel(unit, self.listing(spec, machine=bool(aux2 & DIR_MACHINE)))
        if mode in (Mode.READ, Mode.UPDATE):
            path = self.resolve(spec)
        elif mode in (Mode.WRITE, Mode.APPEND):
            path = self.resolve_new(spec)
            if path.exists() and not path.is_dir() and is_locked(path):
                raise CioError(Err.LOCKED, path.name)
        else:
            raise CioError(Err.BAD_COMMAND, f"open mode {mode}")
        if path.is_dir():
            raise CioError(Err.BAD_NAME, "is a directory")
        return FileChannel(unit, path, mode)

    def special(self, code: int, spec: bytes) -> bytes:
        """Run a channel-less XIO.  Returns the QUERY reply (empty for most)."""
        if code == Xio.STATUS:
            path = self.resolve(spec)
            if not path.is_dir() and is_locked(path):
                raise CioError(Err.LOCKED, path.name)
        elif code == Xio.RENAME:
            self._rename(spec)
        elif code == Xio.DELETE:
            files = [p for p in self.matches(spec) if not p.is_dir()]
            if not files:
                raise CioError(Err.NOT_FOUND, "no files matched")
            for p in files:
                if is_locked(p):
                    raise CioError(Err.LOCKED, p.name)
                p.unlink()
        elif code in (Xio.LOCK, Xio.UNLOCK):
            for p in self.matches(spec):
                set_locked(p, code == Xio.LOCK)
        elif code == Xio.CHDIR:
            self.chdir(spec)
        elif code == Xio.MKDIR:
            path = self.resolve_new(spec)
            if path.exists():
                raise CioError(Err.EXISTS, path.name)
            path.mkdir()
        elif code == Xio.RMDIR:
            path = self.resolve_dir(spec)
            if path == self.root:
                raise CioError(Err.LOCKED, "root")
            if any(path.iterdir()):
                raise CioError(Err.LOCKED, "not empty")
            path.rmdir()
            cwd = self.root.joinpath(*self.cwd)
            if cwd == path or path in cwd.parents:
                self.cwd = list(path.parent.relative_to(self.root).parts)
        else:
            raise CioError(Err.NOT_IMPLEMENTED, f"XIO {code}")
        return b""

    def _rename(self, spec: bytes) -> None:
        old, new = split_rename(spec)
        src = self.resolve(old)
        if any(c in new.decode("latin-1") for c in SEPARATORS):
            dst = self.resolve_new(new)  # a path: relative to cwd or root, like any spec
        else:
            name = new.decode("latin-1")
            if not is_valid_name(name):
                raise CioError(Err.BAD_NAME, name)
            dst = self.check_inside(src.parent / name)
        if dst.exists() and not _same_file(src, dst):
            raise CioError(Err.EXISTS, dst.name)
        if is_locked(src) and not src.is_dir():
            raise CioError(Err.LOCKED, src.name)
        os.rename(src, dst)


def split_rename(spec: bytes) -> tuple[bytes, bytes]:
    """``b"dir/old,new"`` -> ``(b"dir/old", b"new")``; BAD_NAME without a comma."""
    text = spec.split(bytes((EOL,)))[0].split(b"\0")[0]
    old, comma, new = text.partition(b",")
    if not comma or not new.strip():
        raise CioError(Err.BAD_NAME, "RENAME needs old,new")
    return old, new


def _host(e: Entry) -> Path:
    assert e.path is not None, "host entries always have a path"
    return e.path


def _same_file(a: Path, b: Path) -> bool:
    """True when ``b`` is ``a`` itself (a case-only rename on a case-insensitive host)."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False
