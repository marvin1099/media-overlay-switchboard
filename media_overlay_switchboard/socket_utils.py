# Socket path helpers – multi-instance support via configurable suffixes.
#
# Each server instance binds a Unix socket at
#   $XDG_RUNTIME_DIR/media-overlay-switchboard/media-overlay-switchboard-<suffix>.sock
# The default suffix is "default".  If a socket is already taken the
# server auto-increments (default → default1 → default2 …).

import fcntl
import os
import re
import socket
import stat
from pathlib import Path

from .config import get_runtime_dir
from .defaults import PROJECT_NAME

_SUFFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_MAX_UNIX_SOCKET_PATH_BYTES = 107


def validate_suffix(suffix: str) -> str:
    """Return a safe socket suffix or raise ``ValueError``."""
    if not isinstance(suffix, str) or not _SUFFIX_RE.fullmatch(suffix):
        raise ValueError(
            "suffix must start with a letter or digit and contain only "
            "letters, digits, '.', '_' or '-' (max 64 characters)"
        )
    return suffix


def get_socket_path(suffix: str) -> Path:
    """Return the absolute socket path for a given *suffix*."""
    path = get_runtime_dir() / f"{PROJECT_NAME}-{validate_suffix(suffix)}.sock"
    # Linux sockaddr_un.sun_path is 108 bytes including the trailing NUL.
    # Keep one byte available for it and count encoded bytes, not characters.
    if len(os.fsencode(path)) > _MAX_UNIX_SOCKET_PATH_BYTES:
        raise ValueError(
            "Unix socket path is too long "
            f"(maximum {_MAX_UNIX_SOCKET_PATH_BYTES} encoded bytes): {path}"
        )
    return path


def is_port_alive(socket_path: Path) -> bool:
    """Return True when a working server is listening at *socket_path*.

    Does not remove stale paths; callers must verify a path is a socket
    before considering cleanup.
    """
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            s.connect(str(socket_path))
        return True
    except (ConnectionRefusedError, FileNotFoundError, OSError):
        return False


def find_available_suffix(base_suffix: str) -> str:
    """Return a suffix that is not in use, auto-incrementing when needed.

    Examples
    --------
    find_available_suffix("default") → "default"
    # (if "default" is taken)       → "default1"
    # (if "default1" is also taken) → "default2"
    """
    suffix = base_suffix
    counter = 0
    while True:
        sock_path = get_socket_path(suffix)
        if _instance_lock_is_held(sock_path):
            counter += 1
            suffix = f"{base_suffix}{counter}"
            continue
        try:
            path_stat = sock_path.lstat()
        except FileNotFoundError:
            return suffix
        if stat.S_ISSOCK(path_stat.st_mode) and not is_port_alive(sock_path):
            return suffix
        counter += 1
        suffix = f"{base_suffix}{counter}"


def _instance_lock_is_held(sock_path: Path) -> bool:
    """Check a running server's advisory lock without deleting any paths."""
    lock_path = sock_path.with_suffix(".lock")
    try:
        fd = os.open(lock_path, os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
    finally:
        os.close(fd)


def list_active_sockets() -> list[tuple[str, Path]]:
    """Scan the runtime directory and return (suffix, path) for every
    server socket that is currently accepting connections."""
    runtime_dir = get_runtime_dir()
    if not runtime_dir.exists():
        return []
    active: list[tuple[str, Path]] = []
    for entry in sorted(runtime_dir.iterdir()):
        try:
            is_socket = stat.S_ISSOCK(entry.lstat().st_mode)
        except OSError:
            continue
        if is_socket and entry.suffix == ".sock" and entry.stem.startswith(f"{PROJECT_NAME}-"):
            suffix = entry.stem[len(f"{PROJECT_NAME}-"):]
            if is_port_alive(entry):
                active.append((suffix, entry))
    return active
