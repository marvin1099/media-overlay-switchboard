# Client – sends JSON commands to a running server over a Unix socket.

import json
import socket
import sys

from .config import Config
from .socket_utils import get_socket_path, list_active_sockets

MAX_RESPONSE_BYTES = 8_388_608


def send_command(suffix: str, command: str, **kwargs) -> dict:
    """Connect to *suffix*, send *command* (with optional extra keyword
    arguments inside the JSON payload), and return the parsed response."""
    sock_path = get_socket_path(suffix)
    if not sock_path.exists():
        return {"status": "error", "message": f"No server found with suffix '{suffix}'"}

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5.0)
            s.connect(str(sock_path))
            payload: dict = {"command": command, **kwargs}
            s.sendall(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            # One request is sent per connection. A half-close gives the
            # server an unambiguous end-of-message while preserving its reply.
            s.shutdown(socket.SHUT_WR)
            chunks = []
            total = 0
            while True:
                chunk = s.recv(min(65536, MAX_RESPONSE_BYTES + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    return {
                        "status": "error",
                        "message": "Response exceeds the size limit",
                    }
                chunks.append(chunk)
            data = b"".join(chunks)
        if not data:
            return {"status": "error", "message": "Empty response from server"}
        return json.loads(data.decode("utf-8"))
    except (ConnectionRefusedError, FileNotFoundError, TimeoutError, OSError) as exc:
        return {"status": "error", "message": f"Cannot connect to server: {exc}"}
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {"status": "error", "message": "Invalid JSON response from server"}


def resolve_target_suffix(
    preferred_suffix: str | None = None,
    no_ask: bool = False,
) -> str | None:
    """Determine which socket suffix to connect to.

    Parameters
    ----------
    preferred_suffix :
        Explicit suffix from ``--suffix`` – used directly when given.
    no_ask :
        Temporarily overrides *ask_socket* to ``False``.

    Returns
    -------
    * A suffix string when a target is found (or assumed).
    * ``None`` when resolution fails and the caller should abort.
    """
    if preferred_suffix:
        return preferred_suffix

    active = list_active_sockets()

    if not active:
        return "default"  # will produce a clear connection error later

    if len(active) == 1:
        return active[0][0]

    # ---- multiple instances running -------------------------------------
    # Load the config for the first active suffix to get its ask_socket
    active_cfg = Config.load(active[0][0])
    ask = active_cfg.ask_socket

    if ask is None:
        # default – warn and auto-pick
        print(
            f"Warning: {len(active)} server instances running. "
            f"Using '{active[0][0]}'.",
            file=sys.stderr,
        )
        print(
            "  Set ask_socket to true for interactive selection, "
            "or false to suppress this message.",
            file=sys.stderr,
        )
        for suffix, _ in active:
            if suffix == "default":
                return suffix
        return active[0][0]

    if ask and not no_ask:
        if sys.stdin.isatty():
            print(f"Multiple server instances ({len(active)}). Pick one:")
            for i, (suffix, path) in enumerate(active, 1):
                print(f"  [{i}] {suffix}  ({path})")
            print("  [0] Cancel")
            try:
                choice = input("Number: ").strip()
                idx = int(choice)
                if idx == 0:
                    return None
                if 1 <= idx <= len(active):
                    return active[idx - 1][0]
            except (ValueError, EOFError):
                pass
            print("Invalid choice. Aborting.")
            return None

        # non‑interactive shell – list and bail
        print("Multiple server instances. Use --suffix to specify:")
        for suffix, _ in active:
            print(f"  mo-switchboard-cli <command> --suffix {suffix}")
        return None

    # ask_socket is False – auto-pick silently
    for suffix, _ in active:
        if suffix == "default":
            return suffix
    return active[0][0]
