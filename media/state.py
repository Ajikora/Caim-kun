"""Shared paths, logging setup, persistent JSON config helpers, and cached cookie loading."""

import json
import logging
import os
import sys
import tempfile
from logging.handlers import RotatingFileHandler
from pathlib import Path

CONFIG_DIR = Path("config")
LOGS_DIR = Path("logs")
LOG_FILE = LOGS_DIR / "caim.log"
MAINTENANCE_FILE = CONFIG_DIR / "maintenance.json"
IGNORED_CHANNELS_FILE = CONFIG_DIR / "ignored_channels.json"
USER_PREFS_FILE = CONFIG_DIR / "user_prefs.json"
GUILD_SETTINGS_FILE = CONFIG_DIR / "guild_settings.json"
COOKIES_FILE = CONFIG_DIR / "cookies.txt"
GDL_CONFIG_FILE = CONFIG_DIR / "gallery-dl.json"
VALID_CAPTION_POSITIONS = ("below", "above")
VALID_AUTOEMBED_POLICIES = ("respect", "force_on", "force_off")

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


def _atomic_write_json(path: Path, payload: dict | list) -> None:
    """Atomically writes JSON to disk so partial writes never corrupt state files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.stem}_", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_user_prefs(path: Path = USER_PREFS_FILE) -> dict[int, set[str]]:
    """Loads per-user disabled auto-embed platforms (default ON for missing users/platforms)."""
    from media.urls import PLATFORM_LABELS

    data = load_json_file(path, {})
    if not isinstance(data, dict):
        return {}

    result: dict[int, set[str]] = {}
    for uid_raw, entry in data.items():
        try:
            uid = int(uid_raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        disabled_raw = entry.get("disabled_platforms")
        if not isinstance(disabled_raw, list):
            continue
        disabled = {
            item
            for item in disabled_raw
            if isinstance(item, str) and item in PLATFORM_LABELS
        }
        if disabled:
            result[uid] = disabled
    return result


def save_user_prefs(
    prefs: dict[int, set[str]], path: Path = USER_PREFS_FILE
) -> None:
    """Persists per-user disabled platforms, omitting users with empty disabled sets."""
    payload = {
        str(uid): {"disabled_platforms": sorted(platforms)}
        for uid, platforms in sorted(prefs.items())
        if platforms
    }
    _atomic_write_json(path, payload)


def is_user_platform_enabled(
    prefs: dict[int, set[str]], user_id: int, platform: str
) -> bool:
    """Returns True if auto-embedding is enabled for user_id on platform (default ON)."""
    return platform not in prefs.get(user_id, set())


def set_user_platform_enabled(
    prefs: dict[int, set[str]],
    user_id: int,
    platform: str,
    enabled: bool,
    path: Path = USER_PREFS_FILE,
) -> dict[int, set[str]]:
    """Updates a user's platform auto-embed toggle and persists changes."""
    from media.urls import PLATFORM_LABELS

    if platform not in PLATFORM_LABELS:
        raise ValueError(f"Unknown platform key: {platform}")

    if enabled:
        existing = prefs.get(user_id)
        if existing is not None:
            existing.discard(platform)
            if not existing:
                prefs.pop(user_id, None)
    else:
        prefs.setdefault(user_id, set()).add(platform)

    save_user_prefs(prefs, path)
    return prefs


def load_guild_settings(
    path: Path = GUILD_SETTINGS_FILE,
) -> dict[int, dict[str, str]]:
    """Loads per-guild configuration (such as caption placement and auto-embed policy)."""
    data = load_json_file(path, {})
    if not isinstance(data, dict):
        return {}

    result: dict[int, dict[str, str]] = {}
    for gid_raw, entry in data.items():
        try:
            gid = int(gid_raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        guild_entry: dict[str, str] = {}
        pos = entry.get("caption_position")
        if isinstance(pos, str) and pos.lower() in VALID_CAPTION_POSITIONS:
            guild_entry["caption_position"] = pos.lower()
        policy = entry.get("autoembed_policy")
        if isinstance(policy, str) and policy.lower() in VALID_AUTOEMBED_POLICIES:
            guild_entry["autoembed_policy"] = policy.lower()
        if guild_entry:
            result[gid] = guild_entry
    return result


def save_guild_settings(
    settings: dict[int, dict[str, str]], path: Path = GUILD_SETTINGS_FILE
) -> None:
    """Persists per-guild configuration to disk."""
    payload = {
        str(gid): entry
        for gid, entry in sorted(settings.items())
        if isinstance(entry, dict) and entry
    }
    _atomic_write_json(path, payload)


def get_guild_caption_position(
    settings: dict[int, dict[str, str]], guild_id: int | None
) -> str:
    """Returns 'above' or 'below' (defaulting to 'below' for unconfigured guilds and DMs)."""
    if guild_id is None:
        return "below"
    entry = settings.get(guild_id)
    if isinstance(entry, dict):
        pos = entry.get("caption_position")
        if isinstance(pos, str) and pos in VALID_CAPTION_POSITIONS:
            return pos
    return "below"


def set_guild_caption_position(
    settings: dict[int, dict[str, str]],
    guild_id: int,
    position: str,
    path: Path = GUILD_SETTINGS_FILE,
) -> dict[int, dict[str, str]]:
    """Updates a guild's caption_position setting and persists to disk."""
    pos = position.lower()
    if pos not in VALID_CAPTION_POSITIONS:
        raise ValueError(
            f"Invalid caption_position {position!r}; expected one of {VALID_CAPTION_POSITIONS}"
        )
    settings[guild_id] = {**settings.get(guild_id, {}), "caption_position": pos}
    save_guild_settings(settings, path)
    return settings


def get_guild_autoembed_policy(
    settings: dict[int, dict[str, str]], guild_id: int | None
) -> str:
    """Returns 'respect', 'force_on', or 'force_off' (defaulting to 'respect')."""
    if guild_id is None:
        return "respect"
    entry = settings.get(guild_id)
    if isinstance(entry, dict):
        policy = entry.get("autoembed_policy")
        if isinstance(policy, str) and policy in VALID_AUTOEMBED_POLICIES:
            return policy
    return "respect"


def set_guild_autoembed_policy(
    settings: dict[int, dict[str, str]],
    guild_id: int,
    policy: str,
    path: Path = GUILD_SETTINGS_FILE,
) -> dict[int, dict[str, str]]:
    """Updates a guild's autoembed_policy setting and persists to disk."""
    normalized = policy.lower()
    if normalized not in VALID_AUTOEMBED_POLICIES:
        raise ValueError(
            f"Invalid autoembed_policy {policy!r}; expected one of {VALID_AUTOEMBED_POLICIES}"
        )
    settings[guild_id] = {**settings.get(guild_id, {}), "autoembed_policy": normalized}
    save_guild_settings(settings, path)
    return settings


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
