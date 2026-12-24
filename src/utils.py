"""Shared utilities for the AI auto-committer.

Everything in this module is deliberately dependency-light so the rest of the
bot can be tested without GitHub or an LLM.  The only third-party import is
``requests`` (used for webhooks and the optional weather lookup).
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import random
import re
import smtplib
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class ConfigError(RuntimeError):
    """Raised when config.yaml or the environment is invalid."""


class SecretDetectedError(RuntimeError):
    """Raised when the secret scanner finds a credential before a commit."""


class GitError(RuntimeError):
    """Raised for a failed git operation."""


class LLMError(RuntimeError):
    """Raised when an LLM response is missing, malformed, or unsafe."""


# ---------------------------------------------------------------------------
# Date / time helpers
# ---------------------------------------------------------------------------

WEEKDAYS = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}


def parse_hhmm(value: str) -> dt_time:
    """Parse ``HH:MM`` (24-hour) into a ``datetime.time``."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,2}:\d{2}", value.strip()):
        raise ConfigError(f"Expected a 24-hour time like '09:00', got {value!r}")
    hour_s, minute_s = value.strip().split(":")
    hour, minute = int(hour_s), int(minute_s)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ConfigError(f"Time out of range: {value!r}")
    return dt_time(hour=hour, minute=minute)


def weekday_index(value: str) -> int:
    """Return Monday=0 ... Sunday=6 for a short or long weekday name."""
    key = str(value).strip().lower()[:3]
    if key not in WEEKDAYS:
        raise ConfigError(f"Unknown weekday {value!r}; use mon/tue/wed/thu/fri/sat/sun")
    return WEEKDAYS[key]


def local_now(tz_name: str) -> datetime:
    return datetime.now(ZoneInfo(tz_name))


def minute_key(dt: datetime) -> str:
    """Stable key used for the 'never the same minute twice' rule."""
    return dt.strftime("%Y-%m-%dT%H:%M")


def pretty_date(value: date) -> str:
    return value.strftime("%a %d %b %Y")


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def atomic_write_text(path: Path, text: str) -> None:
    """Write a file atomically so a crash cannot leave a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{random.randint(0, 99999)}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def append_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)


def safe_slug(text: str, max_len: int = 48) -> str:
    """Turn a title into a lowercase ASCII filename fragment."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", str(text).lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if not slug:
        slug = "note"
    return slug[:max_len].rstrip("-") or "note"


# ---------------------------------------------------------------------------
# Secret scanner
# ---------------------------------------------------------------------------

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("github_token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
    ("discord_webhook", re.compile(r"https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]+")),
    ("slack_webhook", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]+")),
    (
        "generic_secret",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|token|password|passwd|authorization)\b"
            r"\s*[:=]\s*[\"']?(?!<|\$\{|YOUR_|xxx|changeme)[A-Za-z0-9_\-./+]{20,}"
        ),
    ),
]


def find_secrets(text: str) -> list[str]:
    """Return the names of credential patterns found in *text* (never values)."""
    if not text:
        return []
    found: list[str] = []
    for name, pattern in _SECRET_PATTERNS:
        if pattern.search(text) and name not in found:
            found.append(name)
    return found


def assert_no_secrets(text: str, where: str = "content") -> None:
    names = find_secrets(text)
    if names:
        raise SecretDetectedError(f"Refusing to commit: secret-like pattern(s) in {where}: {', '.join(names)}")


# ---------------------------------------------------------------------------
# Retry with exponential backoff
# ---------------------------------------------------------------------------

def http_status(exc: BaseException) -> Optional[int]:
    """Best-effort HTTP status extraction for requests/PyGithub/SDK errors."""
    for attr in ("status", "status_code", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if isinstance(value, int):
        return value
    return None


def _header_value(exc: BaseException, name: str) -> Optional[str]:
    for obj in (exc, getattr(exc, "response", None)):
        headers = getattr(obj, "headers", None)
        if not headers:
            continue
        try:
            value = headers.get(name)
        except Exception:
            value = None
        if value:
            return str(value)
    return None


def is_retryable_http(exc: BaseException) -> bool:
    """Retry rate limits, timeouts, and 5xx responses; not auth/validation errors."""
    status = http_status(exc)
    if status in (408, 409, 425, 429):
        return True
    if status == 403:
        remaining = _header_value(exc, "X-RateLimit-Remaining")
        if remaining == "0" or "rate limit" in str(exc).lower():
            return True
        return False
    if status is not None and status >= 500:
        return True
    name = type(exc).__name__.lower()
    return any(token in name for token in ("ratelimit", "timeout", "connection", "serviceunavailable", "temporarilyunavailable"))


def retry_delay(exc: BaseException, attempt: int, base_delay: float, max_delay: float) -> float:
    """Honour Retry-After / rate-limit reset, otherwise exponential backoff + jitter."""
    retry_after = _header_value(exc, "Retry-After")
    if retry_after:
        try:
            return min(max_delay, max(0.0, float(retry_after)))
        except ValueError:
            pass
    reset = getattr(exc, "reset", None)
    if isinstance(reset, (int, float)):
        wait = float(reset) - time.time()
        if wait > 0:
            return min(max_delay, wait)
    delay = min(max_delay, base_delay * (2 ** attempt))
    return random.uniform(delay * 0.5, delay)


def retry_call(
    fn: Callable[[], T],
    *,
    attempts: int = 4,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    retry_if: Optional[Callable[[BaseException], bool]] = None,
    description: str = "operation",
    logger: Optional[logging.Logger] = None,
) -> T:
    """Call *fn* with bounded exponential backoff.

    ``attempts`` includes the first call.  A non-retryable exception is raised
    immediately.  The final exception is re-raised unchanged.
    """
    attempts = max(1, int(attempts))
    last: Optional[BaseException] = None
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - intentionally classify below
            last = exc
            if attempt >= attempts - 1:
                raise
            if retry_if is not None and not retry_if(exc):
                raise
            delay = retry_delay(exc, attempt, base_delay, max_delay)
            if logger:
                logger.warning(
                    "%s failed (%s: %s); retrying in %.1fs (%d/%d)",
                    description,
                    type(exc).__name__,
                    exc,
                    delay,
                    attempt + 1,
                    attempts - 1,
                )
            time.sleep(delay)
    assert last is not None
    raise last


# ---------------------------------------------------------------------------
# State store
# ---------------------------------------------------------------------------

class StateStore:
    """JSON-backed state kept inside the repository at ``data/state.json``."""

    VERSION = 1

    def __init__(self, path: Path, tz_name: str = "Asia/Kolkata") -> None:
        self.path = Path(path)
        self.tz = ZoneInfo(tz_name)
        self.data: dict[str, Any] = self._empty()

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {
            "version": StateStore.VERSION,
            "days": {},
            "recent_messages": [],
            "last_run": None,
        }

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            self.data = self._empty()
            return self.data
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Could not read state file {self.path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"State file {self.path} must contain a JSON object")
        raw.setdefault("version", self.VERSION)
        raw.setdefault("days", {})
        raw.setdefault("recent_messages", [])
        raw.setdefault("last_run", None)
        if not isinstance(raw["days"], dict):
            raise ConfigError("state.days must be an object")
        if not isinstance(raw["recent_messages"], list):
            raw["recent_messages"] = []
        self.data = raw
        return self.data

    def save(self) -> None:
        atomic_write_text(self.path, json.dumps(self.data, indent=2, ensure_ascii=False) + "\n")

    def day(self, date_str: str, create: bool = True) -> Optional[dict[str, Any]]:
        days = self.data.setdefault("days", {})
        if date_str not in days:
            if not create:
                return None
            days[date_str] = {
                "planned": None,
                "slots": [],
                "done": [],
                "weekly_summary": False,
            }
        day = days[date_str]
        if not isinstance(day, dict):
            day = {"planned": None, "slots": [], "done": [], "weekly_summary": False}
            days[date_str] = day
        day.setdefault("planned", None)
        day.setdefault("slots", [])
        day.setdefault("done", [])
        day.setdefault("weekly_summary", False)
        return day

    def prune(self, today: date, keep_days: int = 120) -> None:
        cutoff = today - timedelta(days=keep_days)
        days = self.data.get("days", {})
        for key in list(days.keys()):
            try:
                value = date.fromisoformat(key)
            except ValueError:
                del days[key]
                continue
            if value < cutoff:
                del days[key]
        messages = self.data.get("recent_messages", [])
        if len(messages) > 100:
            self.data["recent_messages"] = messages[-100:]


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def setup_logging(log_file: str | Path, level: str = "INFO", max_bytes: int = 1_048_576, backup_count: int = 3) -> logging.Logger:
    """Configure console + rotating-file logging on the root logger."""
    log_path = Path(log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    numeric = getattr(logging, str(level).upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(numeric)
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    file_handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=int(max_bytes), backupCount=int(backup_count), encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root.addHandler(stream)
    root.addHandler(file_handler)
    return logging.getLogger("auto_committer")


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------

def send_webhook(url: str, title: str, text: str, timeout: float = 15.0) -> bool:
    """Post a notification to Slack, Discord, or a generic JSON webhook."""
    if not url:
        return False
    if "hooks.slack.com" in url:
        payload: dict[str, Any] = {"text": f"*{title}*\n{text}"}
    elif "discord" in url:
        payload = {"content": f"**{title}**\n{text}"[:1900]}
    else:
        payload = {"title": title, "text": text}
    logger = logging.getLogger(__name__)
    try:
        response = requests.post(url, json=payload, timeout=timeout)
        response.raise_for_status()
        return True
    except Exception as exc:  # noqa: BLE001 - notifications must never crash a run
        # Do not log the URL: webhook URLs are credentials.
        logger.error("Webhook notification failed: %s", exc)
        return False


def send_email(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    sender: str,
    recipient: str,
    subject: str,
    body: str,
    timeout: float = 20.0,
) -> bool:
    """Send a plain-text email through SMTP (SSL on 465, STARTTLS otherwise)."""
    if not (host and sender and recipient):
        return False
    logger = logging.getLogger(__name__)
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(body)
    try:
        if int(port) == 465:
            with smtplib.SMTP_SSL(host, int(port), timeout=timeout) as smtp:
                if username:
                    smtp.login(username, password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(host, int(port), timeout=timeout) as smtp:
                smtp.ehlo()
                if smtp.has_extn("starttls"):
                    smtp.starttls()
                    smtp.ehlo()
                if username:
                    smtp.login(username, password)
                smtp.send_message(message)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("Email notification failed: %s", exc)
        return False
