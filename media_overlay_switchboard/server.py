# Server – maintains overlay state, handles client commands over a Unix
# socket, and writes the two output files (overlay_text.txt and
# overlay_image.png) into the configured target folder whenever
# something changes.

import copy
import fcntl
import json
import logging
import os
import re
import socket
import stat
import tempfile
import threading
from pathlib import Path

from PIL import Image

from .config import Config
from .defaults import (
    IMAGE_EXTENSIONS,
    OUTPUT_IMAGE_FILE,
    OUTPUT_TEXT_FILE,
    OUTPUT_TEXT_HTML_FILE,
)
from .socket_utils import get_socket_path, is_port_alive

logger = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 8_388_608


class ServerInstanceConflict(RuntimeError):
    """Raised when another process already owns the requested server suffix."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _atomic_replace(path: Path, writer) -> None:
    """Write one output to a same-directory temporary file, then replace it."""
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except FileNotFoundError:
            mode = 0o644
        with os.fdopen(fd, "wb") as temp_file:
            os.fchmod(temp_file.fileno(), mode)
            writer(temp_file)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def create_transparent_png(width: int, height: int, output_path: Path) -> None:
    """Write a fully-transparent RGBA PNG to *output_path*."""
    def write_png(file_obj) -> None:
        Image.new("RGBA", (width, height), (0, 0, 0, 0)).save(file_obj, "PNG")

    _atomic_replace(output_path, write_png)


def _recv_request(conn: socket.socket, max_bytes: int) -> object | None:
    data = bytearray()
    while True:
        chunk = conn.recv(min(65536, max_bytes + 1 - len(data)))
        if not chunk:
            if not data:
                return None
            return json.loads(data.decode("utf-8"))
        data.extend(chunk)
        if len(data) > max_bytes:
            raise ValueError(f"Message exceeds the {max_bytes}-byte limit")
        try:
            return json.loads(data.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            # A request is one JSON value on one connection. If the sender
            # is an older client without a write-half-close, JSON completion
            # still provides a message boundary.
            continue


def _send_json(conn: socket.socket, payload: dict) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_RESPONSE_BYTES:
        data = json.dumps(
            {"status": "error", "message": "Response exceeds the size limit"}
        ).encode("utf-8")
    conn.sendall(data)


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

class Server:
    """Manages overlay state (text + image indices, visibility) and
    triggers file writes on every change.

    Safe to call from multiple threads – uses a ``threading.Lock``.
    """

    def __init__(
        self,
        config: Config,
        suffix: str = "default",
        persisted_config: Config | None = None,
    ) -> None:
        self.config = config
        self.suffix = suffix
        self._persisted_config = persisted_config or copy.copy(config)

        # --- state --------------------------------------------------------
        self._lock = threading.RLock()
        self.text_entries: list[tuple[str, str | None]] = []
        self.image_files: list[Path] = []
        self.text_index = 0
        self.image_index = 0
        self.text_hidden = True   # start hidden – first Show reveals content
        self.image_hidden = True

        # ensure the target output directory exists
        if config.target_folder:
            Path(config.target_folder).mkdir(parents=True, exist_ok=True)

        self._load_text()
        self._load_images()
        # restore persisted indices and clamp to valid range
        self.text_index = config.text_index if config.text_index is not None else 0
        self.image_index = config.image_index if config.image_index is not None else 0
        self._clamp_indices()

        # --- window control callback (set by GUI) -------------------------
        self.window_callback: dict[str, callable] | None = None

        # --- networking ---------------------------------------------------
        self._socket: socket.socket | None = None
        self._running = False
        self._startup_event = threading.Event()
        self._startup_error: Exception | None = None
        self._instance_lock_fd: int | None = None
        self._socket_identity: tuple[int, int] | None = None

    # ---- source loading --------------------------------------------------

    _HEX_COLOR_RE = re.compile(r"^#([0-9A-Fa-f]{6})$")

    def _load_text(self) -> None:
        """Read the text file, split on the configured separator, and
        extract optional hex colours per entry.

        Each entry may start with a hex colour line (e.g. ``#FF0000``) on
        its own line.  The colour applies to that entry only.  If absent,
        the default colour (white) is used::

            First entry (default colour)

            -- TEXTSPLIT --

            #FF0000
            Second entry in red

            -- TEXTSPLIT --

            #00FF00
            Third entry in green
        """
        path_str = self.config.text_file
        if not path_str:
            self.text_entries = []
            return
        path = Path(path_str)
        if not path.exists():
            logger.warning("Text file not found: %s", path)
            self.text_entries = []
            return
        content = path.read_text(encoding="utf-8")
        sep = self.config.text_separator
        if not sep:
            raw = [content.strip()] if content.strip() else []
        else:
            # consume at most one \n before and after the separator
            pattern = re.compile(r'\n?' + re.escape(sep) + r'\n?')
            raw = pattern.split(content)
            # drop leading/trailing empty strings from split artefacts
            while raw and not raw[0]:
                raw.pop(0)
            while raw and not raw[-1]:
                raw.pop()

        self.text_entries = []
        for entry in raw:
            # skip leading blank lines for colour detection
            body = entry.lstrip("\n")
            lines = body.split("\n", 1)
            first = lines[0].strip()
            m = self._HEX_COLOR_RE.match(first)
            if m:
                colour = m.group(0)
                text = (lines[1] if len(lines) > 1 else "").lstrip("\n")
            else:
                colour = None
                text = entry.lstrip("\n")
            self.text_entries.append((text, colour))
        logger.info("Loaded %d text entries from %s", len(self.text_entries), path)

    def _load_images(self) -> None:
        """Scan the images folder and sort recognised image files."""
        path_str = self.config.images_folder
        if not path_str:
            self.image_files = []
            return
        folder = Path(path_str)
        if not folder.is_dir():
            logger.warning("Images folder not found: %s", folder)
            self.image_files = []
            return
        self.image_files = sorted(
            p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTENSIONS
        )
        logger.info("Found %d image files in %s", len(self.image_files), folder)

    def _clamp_indices(self) -> None:
        """Clamp text/image indices to valid range (caller must hold lock)."""
        self.text_index = (
            max(0, min(self.text_index, len(self.text_entries) - 1))
            if self.text_entries
            else 0
        )
        self.image_index = (
            max(0, min(self.image_index, len(self.image_files) - 1))
            if self.image_files
            else 0
        )

    def _persist_indices(self) -> None:
        """Persist indices without persisting command-line session overrides."""
        self.config.text_index = self.text_index
        self.config.image_index = self.image_index
        self.persist_config({"text_index", "image_index"})

    def persist_config(self, keys: set[str] | None = None) -> None:
        """Persist explicitly changed settings plus the current indices."""
        with self._lock:
            candidate = copy.copy(self._persisted_config)
            for key in keys or ():
                if not hasattr(self.config, key) or key.startswith("_"):
                    raise ValueError(f"Unknown config key '{key}'")
                setattr(candidate, key, getattr(self.config, key))
            candidate.text_index = self.text_index
            candidate.image_index = self.image_index
            candidate.save(self.suffix)
            self._persisted_config = candidate

    def update_config(self, values: dict[str, object]) -> None:
        """Apply, reload, and persist config changes as one rollback-safe action."""
        with self._lock:
            previous_values = {
                key: getattr(self.config, key)
                for key in values
                if hasattr(self.config, key) and not key.startswith("_")
            }
            previous_persisted = copy.copy(self._persisted_config)
            previous_indices = (self.text_index, self.image_index)
            changed = False
            persist_attempted = False
            try:
                self.config.set_values(values)
                changed = True
                self.reload()
                persist_attempted = True
                self.persist_config(set(values))
            except Exception:
                if changed:
                    self.config.set_values(previous_values)
                    self.text_index, self.image_index = previous_indices
                    self._persisted_config = previous_persisted
                    if persist_attempted:
                        try:
                            previous_persisted.save(self.suffix)
                        except Exception as rollback_error:  # noqa: BLE001 - preserve the original failure
                            logger.error(
                                "Could not restore persisted config after a failed update: %s",
                                rollback_error,
                            )
                    try:
                        self.reload()
                    except Exception as rollback_error:  # noqa: BLE001 - preserve the original failure
                        logger.error(
                            "Could not restore overlay state after a failed config update: %s",
                            rollback_error,
                        )
                raise

    def reload(self) -> None:
        """Re-read source files and clamp indices (thread-safe)."""
        with self._lock:
            self._load_text()
            self._load_images()
            self._clamp_indices()
            self._write_outputs()

    # ---- output file writing ---------------------------------------------

    def _write_outputs(self) -> None:
        """Write the current state to the three target files (no lock –
        caller must hold ``_lock`` when appropriate)."""
        target = self.config.target_folder
        if not target:
            return
        target_path = Path(target)
        target_path.mkdir(parents=True, exist_ok=True)

        # text output – plain text
        text_out = target_path / OUTPUT_TEXT_FILE
        html_out = target_path / OUTPUT_TEXT_HTML_FILE
        if self.text_hidden or not self.text_entries:
            _atomic_replace(text_out, lambda out: None)
            _atomic_replace(html_out, lambda out: None)
        else:
            idx = max(0, min(self.text_index, len(self.text_entries) - 1))
            entry_text, entry_colour = self.text_entries[idx]
            _atomic_replace(
                text_out,
                lambda out: out.write(entry_text.encode("utf-8")),
            )

            # text output – HTML (for OBS Browser source with colour)
            colour = entry_colour or "#FFFFFF"
            safe_text = (
                entry_text
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            html_lines = [
                "<!DOCTYPE html>",
                "<html><head><meta charset=\"utf-8\">",
                "<style>",
                "  body {",
                "    margin: 0; padding: 0;",
                "    background: transparent;",
                "    font-family: sans-serif;",
                "    font-size: 24px;",
                f"    color: {colour};",
                "  }",
                "  div {",
                "    white-space: pre-wrap;",
                "  }",
                "</style></head><body>",
                f"<div>{safe_text}</div>",
                "</body></html>",
            ]
            _atomic_replace(
                html_out,
                lambda out: out.write("\n".join(html_lines).encode("utf-8")),
            )

        # image output
        image_out = target_path / OUTPUT_IMAGE_FILE
        if self.image_hidden or not self.image_files:
            create_transparent_png(
                self.config.transparent_width,
                self.config.transparent_height,
                image_out,
            )
        else:
            idx = max(0, min(self.image_index, len(self.image_files) - 1))
            source = self.image_files[idx]
            # Always write RGBA PNG so the overlay doesn't have to guess
            # the source format.
            def write_image(file_obj) -> None:
                try:
                    with Image.open(source) as source_image:
                        source_image.convert("RGBA").save(file_obj, "PNG")
                except (OSError, ValueError, Image.DecompressionBombError) as exc:
                    raise OSError(f"Cannot read image '{source}': {exc}") from exc

            _atomic_replace(image_out, write_image)

    # ---- status ----------------------------------------------------------

    def get_status(self) -> dict:
        """Return a serialisable snapshot of the current state."""
        with self._lock:
            text_entry, text_colour = (
                self.text_entries[self.text_index]
                if self.text_entries and not self.text_hidden
                else ("", None)
            )
            image_name = (
                self.image_files[self.image_index].name
                if self.image_files and not self.image_hidden
                else ""
            )
            return {
                "text_index": self.text_index if self.text_entries else -1,
                "text_total": len(self.text_entries),
                "text_hidden": self.text_hidden,
                "text_entry": text_entry,
                "text_colour": text_colour,
                "image_index": self.image_index if self.image_files else -1,
                "image_total": len(self.image_files),
                "image_hidden": self.image_hidden,
                "image_file": image_name,
                "suffix": self.suffix,
            }

    # ---- command handlers ------------------------------------------------

    # Each cmd_* method holds the lock, modifies state, writes outputs
    # and returns a response dict.

    def cmd_text_next(self) -> dict:
        with self._lock:
            if not self.text_entries:
                return {"status": "error", "message": "No text entries loaded"}
            self.text_index = (self.text_index + 1) % len(self.text_entries)
            self._write_outputs()
        return {"status": "ok"}

    def cmd_text_prev(self) -> dict:
        with self._lock:
            if not self.text_entries:
                return {"status": "error", "message": "No text entries loaded"}
            self.text_index = (self.text_index - 1) % len(self.text_entries)
            self._write_outputs()
        return {"status": "ok"}

    def cmd_text_set(self, index: int) -> dict:
        with self._lock:
            if not self.text_entries:
                return {"status": "error", "message": "No text entries loaded"}
            if index < 0 or index >= len(self.text_entries):
                return {
                    "status": "error",
                    "message": f"Index {index} out of range "
                    f"(0 – {len(self.text_entries) - 1})",
                }
            self.text_index = index
            self._write_outputs()
        return {"status": "ok"}

    def cmd_text_hide(self) -> dict:
        with self._lock:
            self.text_hidden = True
            self._write_outputs()
        return {"status": "ok"}

    def cmd_text_show(self) -> dict:
        with self._lock:
            self.text_hidden = False
            self._write_outputs()
        return {"status": "ok"}

    def cmd_text_toggle(self) -> dict:
        with self._lock:
            self.text_hidden = not self.text_hidden
            self._write_outputs()
        return {"status": "ok"}

    def cmd_image_next(self) -> dict:
        with self._lock:
            if not self.image_files:
                return {"status": "error", "message": "No image files loaded"}
            self.image_index = (self.image_index + 1) % len(self.image_files)
            self._write_outputs()
        return {"status": "ok"}

    def cmd_image_prev(self) -> dict:
        with self._lock:
            if not self.image_files:
                return {"status": "error", "message": "No image files loaded"}
            self.image_index = (self.image_index - 1) % len(self.image_files)
            self._write_outputs()
        return {"status": "ok"}

    def cmd_image_set(self, index: int) -> dict:
        with self._lock:
            if not self.image_files:
                return {"status": "error", "message": "No image files loaded"}
            if index < 0 or index >= len(self.image_files):
                return {
                    "status": "error",
                    "message": f"Index {index} out of range "
                    f"(0 – {len(self.image_files) - 1})",
                }
            self.image_index = index
            self._write_outputs()
        return {"status": "ok"}

    def cmd_image_hide(self) -> dict:
        with self._lock:
            self.image_hidden = True
            self._write_outputs()
        return {"status": "ok"}

    def cmd_image_show(self) -> dict:
        with self._lock:
            self.image_hidden = False
            self._write_outputs()
        return {"status": "ok"}

    def cmd_image_toggle(self) -> dict:
        with self._lock:
            self.image_hidden = not self.image_hidden
            self._write_outputs()
        return {"status": "ok"}

    def cmd_reload(self) -> dict:
        self.reload()
        return {"status": "ok"}

    # ---- socket dispatch ------------------------------------------------

    def _handle_client(self, conn: socket.socket) -> None:
        """Read one JSON command from *conn* and write a JSON response."""
        try:
            conn.settimeout(5.0)
            msg = _recv_request(conn, MAX_REQUEST_BYTES)
            if msg is None:
                return
            if not isinstance(msg, dict):
                _send_json(
                    conn,
                    {"status": "error", "message": "Request must be a JSON object"},
                )
                return
            command = msg.get("command", "")
            response = self._dispatch(command, msg)
            _send_json(conn, response)
        except Exception as exc:  # noqa: BLE001 - keep request threads isolated
            logger.error("Error handling client: %s", exc)
            try:
                _send_json(conn, {"status": "error", "message": str(exc)})
            except OSError:
                pass
        finally:
            conn.close()

    def _dispatch(self, command: str, msg: dict) -> dict:
        handlers = {
            "text-next": lambda: self.cmd_text_next(),
            "text-prev": lambda: self.cmd_text_prev(),
            "text-set": lambda: self.cmd_text_set(msg.get("index", 0)),
            "text-hide": lambda: self.cmd_text_hide(),
            "text-show": lambda: self.cmd_text_show(),
            "text-toggle": lambda: self.cmd_text_toggle(),
            "image-next": lambda: self.cmd_image_next(),
            "image-prev": lambda: self.cmd_image_prev(),
            "image-set": lambda: self.cmd_image_set(msg.get("index", 0)),
            "image-hide": lambda: self.cmd_image_hide(),
            "image-show": lambda: self.cmd_image_show(),
            "image-toggle": lambda: self.cmd_image_toggle(),
            "reload": lambda: self.cmd_reload(),
            "status": lambda: {"status": "ok", **self.get_status()},
            "window-show": lambda: self._window_show(),
            "window-hide": lambda: self._window_hide(),
            "window-toggle": lambda: self._window_toggle(),
            "window-quit": lambda: self._window_quit(),
        }
        handler = handlers.get(command)
        if handler is None:
            return {"status": "error", "message": f"Unknown command: {command}"}
        return handler()

    def _window_show(self) -> dict:
        cb = self.window_callback
        if cb and "show" in cb:
            cb["show"]()
            return {"status": "ok", "message": "Window shown"}
        return {"status": "error", "message": "No GUI window attached"}

    def _window_hide(self) -> dict:
        cb = self.window_callback
        if cb and "hide" in cb:
            cb["hide"]()
            return {"status": "ok", "message": "Window hidden"}
        return {"status": "error", "message": "No GUI window attached"}

    def _window_toggle(self) -> dict:
        cb = self.window_callback
        if cb and "toggle" in cb:
            cb["toggle"]()
            return {"status": "ok", "message": "Window toggled"}
        return {"status": "error", "message": "No GUI window attached"}

    def _window_quit(self) -> dict:
        cb = self.window_callback
        if cb and "quit" in cb:
            cb["quit"]()
            return {"status": "ok", "message": "Quitting"}
        return {"status": "error", "message": "No GUI window attached"}

    # ---- lifecycle ------------------------------------------------------

    def wait_until_ready(self, timeout: float = 5.0) -> None:
        """Wait for the listener thread to bind or report its startup error."""
        if not self._startup_event.wait(timeout):
            raise TimeoutError("Timed out waiting for the server socket to start")
        if isinstance(self._startup_error, ServerInstanceConflict):
            raise self._startup_error
        if self._startup_error is not None:
            raise RuntimeError(f"Could not start server: {self._startup_error}") from self._startup_error

    def start(self) -> None:
        """Bind the Unix socket and enter the accept-loop (blocks)."""
        sock_path: Path | None = None
        listener: socket.socket | None = None
        try:
            sock_path = get_socket_path(self.suffix)
            sock_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            lock_path = sock_path.with_suffix(".lock")
            self._instance_lock_fd = os.open(
                lock_path, os.O_CREAT | os.O_RDWR, 0o600
            )
            try:
                fcntl.flock(
                    self._instance_lock_fd,
                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                )
            except BlockingIOError as exc:
                raise ServerInstanceConflict(
                    f"Another server is starting or running with suffix '{self.suffix}'"
                ) from exc

            if sock_path.exists():
                if is_port_alive(sock_path):
                    raise RuntimeError(
                        f"Server socket is already active: {sock_path}"
                    )
                if not stat.S_ISSOCK(sock_path.lstat().st_mode):
                    raise RuntimeError(
                        f"Refusing to replace non-socket path: {sock_path}"
                    )
                sock_path.unlink()

            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(sock_path))
            listener.listen(5)
            listener.settimeout(1.0)
            socket_stat = sock_path.lstat()
            self._socket_identity = (socket_stat.st_dev, socket_stat.st_ino)
            self._socket = listener
            with self._lock:
                self._write_outputs()
            self._running = True
            self._startup_event.set()
            logger.info("Server listening on %s", sock_path)
        except Exception as exc:  # noqa: BLE001 - report any bind/startup failure
            self._startup_error = exc
            self._startup_event.set()
            if listener is not None:
                listener.close()
            if sock_path is not None:
                self._cleanup_socket(sock_path)
            self._release_instance_lock()
            logger.error("Server failed to start: %s", exc)
            return

        assert sock_path is not None and listener is not None
        try:
            while self._running:
                try:
                    conn, _ = listener.accept()
                    threading.Thread(
                        target=self._handle_client, args=(conn,), daemon=True
                    ).start()
                except TimeoutError:
                    continue
                except OSError:
                    break
        finally:
            self._running = False
            try:
                listener.close()
            except OSError:
                pass
            self._cleanup_socket(sock_path)
            self._release_instance_lock()

    def _cleanup_socket(self, sock_path: Path) -> None:
        try:
            socket_stat = sock_path.lstat()
        except OSError:
            return
        if (
            stat.S_ISSOCK(socket_stat.st_mode)
            and self._socket_identity == (socket_stat.st_dev, socket_stat.st_ino)
        ):
            try:
                sock_path.unlink()
            except OSError:
                pass

    def _release_instance_lock(self) -> None:
        if self._instance_lock_fd is not None:
            try:
                fcntl.flock(self._instance_lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(self._instance_lock_fd)
                self._instance_lock_fd = None

    def stop(self) -> None:
        """Signal the server loop to exit and clean up the socket file."""
        self._running = False
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:
                pass

        with self._lock:
            self._persist_indices()
