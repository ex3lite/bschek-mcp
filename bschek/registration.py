"""Manage only our own stdio server in the user's Codex configuration."""

import json
import os
import re
import stat
import tomllib
from pathlib import Path, PureWindowsPath

_NAME = "bschek-mcp"
_MARKERS = re.compile(r"(?m)^[ \t]*#[ \t]*(?:BEGIN|END)[ \t]+bschek-mcp\b.*(?:\n|\Z)")


def _path() -> Path:
    home = os.environ.get("CODEX_HOME")
    return (Path(home).expanduser() if home else Path.home() / ".codex") / "config.toml"


def _quote(path: Path) -> str:
    # Resolving a venv's python symlink would bypass its installed dependencies.
    if not path.is_absolute() and not PureWindowsPath(path).is_absolute():
        path = path.absolute()
    return json.dumps(str(path), ensure_ascii=False).replace("\x7f", "\\u007f")


def _section(python: Path, run: Path, newline: str) -> str:
    return newline.join(
        [
            f"# BEGIN {_NAME}",
            f"[mcp_servers.{_NAME}]",
            f"command = {_quote(python)}",
            f'args = ["-IB", {_quote(run)}]',
            "startup_timeout_sec = 20",
            "tool_timeout_sec = 210",
            f"# END {_NAME}",
            "",
        ]
    )


def _locate(text: str) -> tuple[int, int] | None:
    servers = tomllib.loads(text).get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("Invalid mcp_servers table in config.toml")  # noqa: TRY004 - invalid TOML value
    markers = list(_MARKERS.finditer(text))
    if not markers:
        if _NAME in servers:
            raise ValueError(f"An unmanaged {_NAME} server already exists in config.toml")
        return None

    # Require the exact generated section. A moved marker, an extra setting or a
    # marker inside a TOML multiline string must never authorize deleting text.
    if len(markers) == 2:
        start, end = markers[0].start(), markers[1].end()
        tomllib.loads(text[:start])
        block = text[start:end]
        server = servers.get(_NAME)
        if isinstance(server, dict):
            command, args = server.get("command"), server.get("args")
            if (
                isinstance(command, str)
                and isinstance(args, list)
                and len(args) == 2
                and isinstance(args[1], str)
                and len(server) == 4
            ):
                newline = "\r\n" if "\r\n" in block else "\n"
                if block == _section(Path(command), Path(args[1]), newline):
                    return start, end
    raise ValueError(f"Modified or malformed {_NAME} section in config.toml")


def _read(path: Path) -> tuple[str, os.stat_result | None]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "", None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular file at {path}")
    return path.read_bytes().decode("utf-8"), info


def _write(path: Path, original: tuple[str, os.stat_result | None], text: str) -> None:
    tomllib.loads(text)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Exclusive creation also serializes competing installers. The final
    # snapshot check detects edits from other programs made while preparing.
    pending = path.with_name(".bschek-mcp.config.toml.tmp")
    try:
        fd = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise RuntimeError(f"Concurrent update or stale file at {pending}") from exc
    try:
        with os.fdopen(fd, "wb") as stream:
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            stream.write(text.encode("utf-8"))
            stream.flush()
            os.fsync(fd)
        current, info = _read(path)
        previous, old_info = original
        # Reading the config can itself change atime.
        if current != previous or _identity(info) != _identity(old_info):
            raise RuntimeError(f"Concurrent update to {path}")
        os.replace(pending, path)
    except BaseException:
        pending.unlink(missing_ok=True)
        raise


def _identity(info: os.stat_result | None):
    if info is not None:
        return info.st_dev, info.st_ino, info.st_mode, info.st_mtime_ns, info.st_ctime_ns
    return None


def install(python: Path, run: Path) -> Path:
    path = _path()
    original = _read(path)
    text, info = original
    span = _locate(text)
    newline = "\r\n" if "\r\n" in text else "\n"
    section = _section(python, run, newline)
    if span is None:
        updated = text + (newline if text else "") + section
    else:
        start, end = span
        updated = text[:start] + section + text[end:]
    if updated != text or (os.name == "posix" and info and stat.S_IMODE(info.st_mode) != 0o600):
        _write(path, original, updated)
    return path


def uninstall() -> bool:
    path = _path()
    original = _read(path)
    text, _ = original
    span = _locate(text)
    if span is None:
        return False
    start, end = span
    prefix, suffix = text[:start], text[end:]
    # Restore even a missing final newline, unless new lines now follow us.
    before = prefix.removesuffix("\n").removesuffix("\r")
    if suffix and before and not before.endswith("\n"):
        before = prefix
    _write(path, original, before + suffix)
    return True


def registered() -> bool:
    return _locate(_read(_path())[0]) is not None
