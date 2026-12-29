# Configuration management for media-overlay-switchboard
# Uses XDG_CONFIG_HOME for persistent JSON config storage.
# Falls back to ~/.config/<project> when XDG_CONFIG_HOME is unset.

import fcntl
import json
import os
import tempfile
from pathlib import Path

from .defaults import (
    DEFAULT_TEXT_SEPARATOR,
    DEFAULT_TRANSPARENT_SIZE,
    PROJECT_NAME,
)

STRING_FIELDS = ("text_file", "images_folder", "target_folder", "text_separator")
BOOL_FIELDS = ("hide_to_tray_no_warn", "no_tray")
INT_FIELDS = ("transparent_width", "transparent_height", "text_index", "image_index")
CONFIG_FIELDS = (
    "text_file",
    "images_folder",
    "target_folder",
    "text_separator",
    "ask_socket",
    "transparent_width",
    "transparent_height",
    "text_index",
    "image_index",
    "hide_to_tray_no_warn",
    "no_tray",
)
_CONFIG_FIELD_SET = frozenset(CONFIG_FIELDS)
MAX_PLACEHOLDER_DIMENSION = 4096
MAX_PLACEHOLDER_PIXELS = 16_777_216


class ConfigError(ValueError):
    """Raised when persisted or user-provided configuration is invalid."""


def get_config_dir() -> Path:
    """Return the per-project XDG config directory, creating it if needed."""
    xdg_config = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    path = Path(xdg_config) / PROJECT_NAME
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    return path


def get_runtime_dir() -> Path:
    """Return the runtime directory for Unix socket files.

    Uses XDG_RUNTIME_DIR on Linux; falls back to ~/.cache/<project>.
    """
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR")
    if xdg_runtime:
        path = Path(xdg_runtime) / PROJECT_NAME
    else:
        path = Path.home() / ".cache" / PROJECT_NAME
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    return path


def _config_lock(config_path: Path):
    """Lock config read/modify/write operations across processes."""
    lock_path = config_path.with_name(config_path.name + ".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd
    except Exception:
        os.close(fd)
        raise


def _read_config_file(config_path: Path) -> dict:
    if not config_path.exists():
        return {}
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Invalid JSON in config file {config_path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Cannot read config file {config_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Config file must contain a JSON object: {config_path}")
    return data


def _normalize_loaded_values(values: dict[str, object]) -> dict[str, object]:
    """Repair types previously emitted by the permissive config-set parser."""
    normalized = dict(values)

    for key in STRING_FIELDS:
        if key not in normalized:
            continue
        value = normalized[key]
        if value is None:
            normalized[key] = ""
        elif type(value) is bool:
            normalized[key] = "1" if value else ""
        elif type(value) in (int, float):
            normalized[key] = str(value)

    for key in INT_FIELDS:
        if key not in normalized:
            continue
        value = normalized[key]
        if type(value) is bool:
            normalized[key] = int(value)
        elif value is None:
            if key == "transparent_width":
                normalized[key] = DEFAULT_TRANSPARENT_SIZE[0]
            elif key == "transparent_height":
                normalized[key] = DEFAULT_TRANSPARENT_SIZE[1]
            else:
                normalized[key] = 0
        elif type(value) is float and value.is_integer():
            normalized[key] = int(value)

    for key, default in (
        ("transparent_width", DEFAULT_TRANSPARENT_SIZE[0]),
        ("transparent_height", DEFAULT_TRANSPARENT_SIZE[1]),
    ):
        value = normalized.get(key)
        if type(value) is int and not 1 <= value <= MAX_PLACEHOLDER_DIMENSION:
            normalized[key] = default

    for key in (*BOOL_FIELDS, "ask_socket"):
        if key not in normalized:
            continue
        value = normalized[key]
        if value is None and key in BOOL_FIELDS:
            normalized[key] = False
        elif type(value) in (int, float):
            normalized[key] = bool(value)

    return normalized


def _atomic_write_json(config_path: Path, data: dict) -> None:
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{config_path.name}.", dir=config_path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as temp_file:
            temp_file.write(json.dumps(data, indent=2, ensure_ascii=False))
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_name, config_path)
        dir_fd = os.open(config_path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def parse_config_value(value: str):
    """Parse a CLI-provided string into the appropriate Python type.

    Handles null/None, booleans, ints, and falls back to plain string.
    """
    v = value.strip()
    if v.lower() in ("", "null", "none"):
        return None
    if v.lower() in ("true", "yes", "1"):
        return True
    if v.lower() in ("false", "no", "0"):
        return False
    try:
        return int(v)
    except ValueError:
        try:
            return float(v)
        except ValueError:
            return v


class Config:
    """Persistent configuration stored as JSON inside XDG_CONFIG_HOME.

    The file uses a per-suffix structure::

        {"default": {…}, "myshow": {…}}

    Each top-level key is a socket suffix, and its value is the full set
    of config fields for that instance.  The ``"default"`` entry is used
    as a fallback when no suffix-specific config exists.

    Fields
    ------
    text_file       – path to the text entries file
    images_folder   – path to the folder with overlay images
    target_folder   – path where output files (overlay_text.txt,
                      overlay_image.png) are written
    text_separator  – string that separates entries in the text file
    ask_socket      – multi-instance socket selection (true=prompt,
                      false=auto-pick, null=warn)
    transparent_width / transparent_height – dimensions of the generated
                      transparent placeholder image
    """

    def __init__(self):
        self.text_file: str = ""
        self.images_folder: str = ""
        self.target_folder: str = ""
        self.text_separator: str = DEFAULT_TEXT_SEPARATOR
        self.ask_socket: bool | None = None
        self.transparent_width: int = DEFAULT_TRANSPARENT_SIZE[0]
        self.transparent_height: int = DEFAULT_TRANSPARENT_SIZE[1]
        self.text_index: int = 0
        self.image_index: int = 0
        self.hide_to_tray_no_warn: bool = False
        self.no_tray: bool = False
        self._used_fallback: bool = False

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------
    @classmethod
    def load(cls, suffix: str = "default") -> "Config":
        """Load the config for *suffix* from disk.

        Falls back to ``"default"`` when no entry for *suffix* exists.
        Automatically migrates a legacy flat config into the per-suffix
        structure on first access.
        """
        cfg = cls()
        config_path = get_config_dir() / "config.json"
        lock_fd = _config_lock(config_path)
        try:
            data = _read_config_file(config_path)
            if data and not _is_suffixed(data):
                if _is_legacy_flat(data):
                    data = {"default": data}
                else:
                    raise ConfigError(
                        f"Config sections must be JSON objects: {config_path}"
                    )
                _atomic_write_json(config_path, data)

            section_key = suffix
            section = data.get(section_key)
            if section is None and suffix != "default":
                section_key = "default"
                section = data.get("default")
                cfg._used_fallback = True
            if section is not None:
                if not isinstance(section, dict):
                    raise ConfigError(
                        f"Config section '{suffix}' must contain a JSON object"
                    )
                raw_values = {
                    key: value for key, value in section.items()
                    if key in _CONFIG_FIELD_SET
                }
                known_values = _normalize_loaded_values(raw_values)
                try:
                    cfg.set_values(known_values)
                except ConfigError as exc:
                    raise ConfigError(
                        f"Invalid config section '{suffix}': {exc}"
                    ) from exc
                if any(
                    type(raw_values[key]) is not type(value)
                    or raw_values[key] != value
                    for key, value in known_values.items()
                ):
                    section.update(known_values)
                    data[section_key] = section
                    _atomic_write_json(config_path, data)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        return cfg

    def save(self, suffix: str = "default") -> None:
        """Write the current config under *suffix* to disk."""
        self.validate()
        config_path = get_config_dir() / "config.json"
        lock_fd = _config_lock(config_path)
        try:
            data = _read_config_file(config_path)
            if data and not _is_suffixed(data):
                if _is_legacy_flat(data):
                    data = {"default": data}
                else:
                    raise ConfigError(
                        f"Config sections must be JSON objects: {config_path}"
                    )
            data[suffix] = self.to_dict()
            _atomic_write_json(config_path, data)
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    # ------------------------------------------------------------------
    # CLI override helper
    # ------------------------------------------------------------------
    def update_from_cli(self, ns: object) -> None:
        """Overlay CLI-parsed attributes on the current config values.

        Keys that were *not* provided by the user are left untouched.
        """
        updates = {}
        for key in (
            "text_file",
            "images_folder",
            "target_folder",
            "text_separator",
            "ask_socket",
            "transparent_width",
            "transparent_height",
            "no_tray",
        ):
            val = getattr(ns, key, None)
            if val is not None:
                updates[key] = val
        self.set_values(updates)

    def set_values(self, values: dict[str, object]) -> None:
        """Validate and apply a group of known configuration values."""
        original = {
            key: getattr(self, key) for key in values if key in _CONFIG_FIELD_SET
        }
        try:
            for key, value in values.items():
                if key not in _CONFIG_FIELD_SET:
                    raise ConfigError(f"Unknown config key '{key}'")
                setattr(self, key, value)
            self.validate()
        except Exception:
            for key, value in original.items():
                setattr(self, key, value)
            raise

    def validate(self) -> None:
        """Validate field types and bounds before using or saving config."""
        for key in STRING_FIELDS:
            if type(getattr(self, key)) is not str:
                raise ConfigError(f"'{key}' must be a string")
        for key in BOOL_FIELDS:
            if type(getattr(self, key)) is not bool:
                raise ConfigError(f"'{key}' must be true or false")
        if self.ask_socket is not None and type(self.ask_socket) is not bool:
            raise ConfigError("'ask_socket' must be true, false, or null")
        for key in INT_FIELDS:
            value = getattr(self, key)
            if type(value) is not int:
                raise ConfigError(f"'{key}' must be an integer")
            if key in {"text_index", "image_index"} and value < 0:
                raise ConfigError(f"'{key}' cannot be negative")
        for key in ("transparent_width", "transparent_height"):
            value = getattr(self, key)
            if not 1 <= value <= MAX_PLACEHOLDER_DIMENSION:
                raise ConfigError(
                    f"'{key}' must be between 1 and {MAX_PLACEHOLDER_DIMENSION}"
                )
        if self.transparent_width * self.transparent_height > MAX_PLACEHOLDER_PIXELS:
            raise ConfigError(
                "placeholder image may not exceed "
                f"{MAX_PLACEHOLDER_PIXELS:,} pixels"
            )

    def to_dict(self) -> dict:
        """Return the serializable public config fields."""
        return {
            key: getattr(self, key)
            for key in CONFIG_FIELDS
        }

    # ------------------------------------------------------------------
    # Convenience accessors
    # ------------------------------------------------------------------
    @property
    def transparent_size(self) -> tuple[int, int]:
        return (self.transparent_width, self.transparent_height)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _is_suffixed(data: dict) -> bool:
    """Return True if *data* looks like a per-suffix config structure."""
    if not data:
        return True
    # Suffixed format: every top-level value is itself a dict.
    return all(isinstance(v, dict) for v in data.values())


def _is_legacy_flat(data: dict) -> bool:
    """Recognize the prior one-level config by its known field names."""
    return any(key in _CONFIG_FIELD_SET for key in data)
