"""Shared paths, logging setup, persistent JSON config helpers, and cached cookie loading."""

import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

CONFIG_DIR = Path("config")
LOGS_DIR = Path("logs")
LOG_FILE = LOGS_DIR / "caim.log"
MAINTENANCE_FILE = CONFIG_DIR / "maintenance.json"
IGNORED_CHANNELS_FILE = CONFIG_DIR / "ignored_channels.json"
COOKIES_FILE = CONFIG_DIR / "cookies.txt"
GDL_CONFIG_FILE = CONFIG_DIR / "gallery-dl.json"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

logger = logging.getLogger("caim.state")

# Cache parsed Netscape cookies by (resolved_path, mtime_ns)
_COOKIE_CACHE: dict[Path, tuple[int, list[tuple[str, str, str]]]] = {}


class _ConsoleStream:
    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        try:
            return self.stream.write(text)
        except UnicodeEncodeError as error:
            encoding = getattr(self.stream, "encoding", None) or error.encoding
            escaped = text.encode(encoding, "backslashreplace").decode(encoding)
            return self.stream.write(escaped)

    def flush(self):
        flush = getattr(self.stream, "flush", None)
        if flush is not None:
            flush()


def setup_logging() -> logging.Logger:
    """Idempotently configures the root 'caim' logger and discord.py warning file logging."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    caim_logger = logging.getLogger("caim")
    caim_logger.setLevel(logging.INFO)
    caim_logger.propagate = False

    has_file = any(
        isinstance(h, RotatingFileHandler) for h in caim_logger.handlers
    )
    has_stream = any(
        type(h) is logging.StreamHandler for h in caim_logger.handlers
    )

    file_handler: RotatingFileHandler | None = None
    if not has_file:
        file_handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=512 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        caim_logger.addHandler(file_handler)
    else:
        for h in caim_logger.handlers:
            if isinstance(h, RotatingFileHandler):
                file_handler = h
                break

    if not has_stream:
        stream_handler = logging.StreamHandler(_ConsoleStream(sys.stdout))
        stream_handler.setFormatter(logging.Formatter("%(message)s"))
        caim_logger.addHandler(stream_handler)

    if file_handler is not None:
        discord_logger = logging.getLogger("discord")
        if not any(
            isinstance(h, RotatingFileHandler) for h in discord_logger.handlers
        ):
            discord_warn_handler = RotatingFileHandler(
                LOG_FILE,
                maxBytes=512 * 1024,
                backupCount=2,
                encoding="utf-8",
            )
            discord_warn_handler.setLevel(logging.WARNING)
            discord_warn_handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
            )
            discord_logger.addHandler(discord_warn_handler)

    return caim_logger


def load_json_file(path: Path, default):
    """Reads JSON from disk, logging a warning and returning default on error."""
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(f"Failed to load JSON from {path}: {type(e).__name__}: {e}")
    return default


def load_maintenance_state() -> dict:
    """Loads the bot's maintenance mode flag and notice message."""
    data = load_json_file(MAINTENANCE_FILE, {})
    if isinstance(data, dict):
        return {
            "enabled": bool(data.get("enabled", False)),
            "reason": str(data.get("reason") or ""),
        }
    return {"enabled": False, "reason": ""}


def save_maintenance_state(enabled: bool, reason: str = "") -> None:
    """Persists maintenance mode state to config/maintenance.json."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    MAINTENANCE_FILE.write_text(
        json.dumps({"enabled": enabled, "reason": reason}, indent=2),
        encoding="utf-8",
    )


def load_ignored_channels() -> set[int]:
    """Loads the set of channel IDs where auto-embedding is disabled."""
    data = load_json_file(IGNORED_CHANNELS_FILE, [])
    if isinstance(data, list):
        result: set[int] = set()
        for cid in data:
            try:
                result.add(int(cid))
            except (TypeError, ValueError):
                continue
        return result
    return set()


def save_ignored_channels(channel_ids: set[int]) -> None:
    """Persists ignored channel IDs to config/ignored_channels.json."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    IGNORED_CHANNELS_FILE.write_text(
        json.dumps(sorted(channel_ids), indent=2),
        encoding="utf-8",
    )


def _load_cookie_entries(cookies_path: Path) -> list[tuple[str, str, str]]:
    """Parses Netscape-format cookies into (domain, name, value) tuples, cached by mtime."""
    if not cookies_path.exists():
        _COOKIE_CACHE.pop(cookies_path.resolve(), None)
        return []

    resolved = cookies_path.resolve()
    try:
        mtime_ns = cookies_path.stat().st_mtime_ns
    except OSError:
        return []

    cached = _COOKIE_CACHE.get(resolved)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]

    entries: list[tuple[str, str, str]] = []
    try:
        for line in cookies_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain = parts[0].lstrip(".").lower()
            entries.append((domain, parts[5], parts[6]))
    except OSError as e:
        logger.warning(f"Failed to read cookies from {cookies_path}: {e}")
        return []

    _COOKIE_CACHE[resolved] = (mtime_ns, entries)
    return entries


def load_cookies_for_host(cookies_path: Path, host: str) -> dict[str, str]:
    """Returns matching Netscape-format cookies for a given hostname."""
    host = host.lower()
    cookies: dict[str, str] = {}
    for domain, name, value in _load_cookie_entries(cookies_path):
        if host == domain or host.endswith(f".{domain}"):
            cookies[name] = value
    return cookies


def list_cookie_domains(cookies_path: Path) -> set[str]:
    """Returns the unique domains present in a Netscape cookies file."""
    return {domain for domain, _, _ in _load_cookie_entries(cookies_path)}
