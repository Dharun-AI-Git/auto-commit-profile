"""Configuration loading and validation for the AI auto-committer."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .utils import ConfigError, parse_hhmm, weekday_index
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


VALID_CONTENT_TYPES = (
    "journal",
    "learning",
    "snippet",
    "fact",
    "book_excerpt",
    "weather",
)
VALID_PROVIDERS = ("none", "openai", "anthropic", "gemini")
VALID_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


@dataclass
class GitHubConfig:
    repository: str = ""
    token_env: str = "GH_TOKEN"
    base_branch: str = ""
    local_path: str = ".auto-committer-repo"
    author_name: str = ""
    author_email: str = ""
    remote_url: str = ""
    api_url: str = ""


@dataclass
class ScheduleConfig:
    timezone: str = "Asia/Kolkata"
    window_start: str = "09:00"
    window_end: str = "18:00"
    commits_per_day_min: int = 1
    commits_per_day_max: int = 5
    skip_weekends: bool = True
    weekend_days: list[str] = field(default_factory=lambda: ["sat", "sun"])
    min_delay_seconds: float = 2.0
    max_delay_seconds: float = 12.0
    seed: str = "change-this-seed"
    grace_hours_after_midnight: int = 6


@dataclass
class BackfillConfig:
    max_days: int = 30
    max_commits_per_run: int = 200
    delay_seconds: float = 0.5


@dataclass
class StreakConfig:
    enabled: bool = True
    lookback_days: int = 3


@dataclass
class WeeklySummaryConfig:
    enabled: bool = True
    weekday: str = "fri"


@dataclass
class LLMConfig:
    provider: str = "openai"
    model: str = ""
    api_key_env: str = "LLM_API_KEY"
    base_url: str = ""
    temperature: float = 0.9
    max_output_tokens: int = 1200
    timeout_seconds: float = 60.0
    max_retries: int = 4
    fallback_to_templates: bool = True


@dataclass
class WeatherConfig:
    enabled: bool = False
    latitude: float | None = None
    longitude: float | None = None
    location_name: str = ""
    timeout_seconds: float = 10.0


@dataclass
class ContentConfig:
    types: list[str] = field(default_factory=lambda: ["journal", "learning", "snippet", "fact"])
    weather: WeatherConfig = field(default_factory=WeatherConfig)


@dataclass
class LoggingConfig:
    level: str = "INFO"
    file: str = "logs/commits.log"
    max_bytes: int = 1_048_576
    backup_count: int = 3


@dataclass
class NotificationsConfig:
    webhook_url_env: str = "NOTIFY_WEBHOOK"
    notify_on_success: bool = False
    notify_on_error: bool = True
    email_enabled: bool = False
    smtp_host_env: str = "SMTP_HOST"
    smtp_port: int = 587
    smtp_user_env: str = "SMTP_USER"
    smtp_password_env: str = "SMTP_PASSWORD"
    email_from_env: str = "NOTIFY_EMAIL_FROM"
    email_to_env: str = "NOTIFY_EMAIL_TO"


@dataclass
class AppConfig:
    project_root: Path
    github: GitHubConfig = field(default_factory=GitHubConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    backfill: BackfillConfig = field(default_factory=BackfillConfig)
    streak_protection: StreakConfig = field(default_factory=StreakConfig)
    weekly_summary: WeeklySummaryConfig = field(default_factory=WeeklySummaryConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    content: ContentConfig = field(default_factory=ContentConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    notifications: NotificationsConfig = field(default_factory=NotificationsConfig)


def _section(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key) or {}
    if not isinstance(value, dict):
        raise ConfigError(f"config.yaml: '{key}' must be a mapping")
    return value


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def load_config(path: str | os.PathLike[str] | None = None) -> AppConfig:
    """Load ``config.yaml`` and apply environment overrides.

    Environment variables win over YAML for deployment-specific values.  Empty
    environment variables are ignored so an unset GitHub Actions variable does
    not erase a sensible value from ``config.yaml``.
    """
    config_path = Path(path or _env("AUTOCOMMIT_CONFIG") or "config.yaml")
    if not config_path.exists():
        raise ConfigError(
            f"Config file not found: {config_path}. Copy config.yaml next to the project or pass --config."
        )
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Could not parse {config_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{config_path} must contain a YAML mapping")

    gh = _section(raw, "github")
    github = GitHubConfig(
        repository=str(gh.get("repository", "") or "").strip(),
        token_env=str(gh.get("token_env", "GH_TOKEN") or "GH_TOKEN"),
        base_branch=str(gh.get("base_branch", "") or "").strip(),
        local_path=str(gh.get("local_path", ".auto-committer-repo") or ".auto-committer-repo"),
        author_name=str(gh.get("author_name", "") or "").strip(),
        author_email=str(gh.get("author_email", "") or "").strip(),
        remote_url=str(gh.get("remote_url", "") or "").strip(),
        api_url=str(gh.get("api_url", "") or "").strip(),
    )
    if not github.repository:
        github.repository = _env("GITHUB_REPOSITORY")

    sc = _section(raw, "schedule")
    schedule = ScheduleConfig(
        timezone=str(sc.get("timezone", "Asia/Kolkata") or "Asia/Kolkata"),
        window_start=str(sc.get("window_start", "09:00") or "09:00"),
        window_end=str(sc.get("window_end", "18:00") or "18:00"),
        commits_per_day_min=int(sc.get("commits_per_day_min", 1)),
        commits_per_day_max=int(sc.get("commits_per_day_max", 5)),
        skip_weekends=_bool(sc.get("skip_weekends"), True),
        weekend_days=[str(day).lower() for day in (sc.get("weekend_days") or ["sat", "sun"])],
        min_delay_seconds=float(sc.get("min_delay_seconds", 2)),
        max_delay_seconds=float(sc.get("max_delay_seconds", 12)),
        seed=str(sc.get("seed", "change-this-seed") or "change-this-seed"),
        grace_hours_after_midnight=int(sc.get("grace_hours_after_midnight", 6)),
    )
    if _env("AUTOCOMMIT_SEED"):
        schedule.seed = _env("AUTOCOMMIT_SEED")

    bf = _section(raw, "backfill")
    backfill = BackfillConfig(
        max_days=int(bf.get("max_days", 30)),
        max_commits_per_run=int(bf.get("max_commits_per_run", 200)),
        delay_seconds=float(bf.get("delay_seconds", 0.5)),
    )

    st = _section(raw, "streak_protection")
    streak = StreakConfig(
        enabled=_bool(st.get("enabled"), True),
        lookback_days=int(st.get("lookback_days", 3)),
    )

    ws = _section(raw, "weekly_summary")
    weekly = WeeklySummaryConfig(
        enabled=_bool(ws.get("enabled"), True),
        weekday=str(ws.get("weekday", "fri") or "fri"),
    )

    llm_raw = _section(raw, "llm")
    llm = LLMConfig(
        provider=str(llm_raw.get("provider", "openai") or "openai").lower(),
        model=str(llm_raw.get("model", "") or "").strip(),
        api_key_env=str(llm_raw.get("api_key_env", "LLM_API_KEY") or "LLM_API_KEY"),
        base_url=str(llm_raw.get("base_url", "") or "").strip(),
        temperature=float(llm_raw.get("temperature", 0.9)),
        max_output_tokens=int(llm_raw.get("max_output_tokens", 1200)),
        timeout_seconds=float(llm_raw.get("timeout_seconds", 60)),
        max_retries=int(llm_raw.get("max_retries", 4)),
        fallback_to_templates=_bool(llm_raw.get("fallback_to_templates"), True),
    )
    if _env("LLM_PROVIDER"):
        llm.provider = _env("LLM_PROVIDER").lower()
    if _env("LLM_MODEL"):
        llm.model = _env("LLM_MODEL")
    if _env("LLM_BASE_URL"):
        llm.base_url = _env("LLM_BASE_URL")

    content_raw = _section(raw, "content")
    weather_raw = content_raw.get("weather") or {}
    if not isinstance(weather_raw, dict):
        raise ConfigError("config.yaml: 'content.weather' must be a mapping")
    weather = WeatherConfig(
        enabled=_bool(weather_raw.get("enabled"), False),
        latitude=float(weather_raw["latitude"]) if weather_raw.get("latitude") is not None else None,
        longitude=float(weather_raw["longitude"]) if weather_raw.get("longitude") is not None else None,
        location_name=str(weather_raw.get("location_name", "") or "").strip(),
        timeout_seconds=float(weather_raw.get("timeout_seconds", 10)),
    )
    content = ContentConfig(
        types=[str(item).lower() for item in (content_raw.get("types") or ["journal", "learning", "snippet", "fact"])],
        weather=weather,
    )

    lg = _section(raw, "logging")
    logging_cfg = LoggingConfig(
        level=str(lg.get("level", "INFO") or "INFO").upper(),
        file=str(lg.get("file", "logs/commits.log") or "logs/commits.log"),
        max_bytes=int(lg.get("max_bytes", 1_048_576)),
        backup_count=int(lg.get("backup_count", 3)),
    )

    nt = _section(raw, "notifications")
    notifications = NotificationsConfig(
        webhook_url_env=str(nt.get("webhook_url_env", "NOTIFY_WEBHOOK") or "NOTIFY_WEBHOOK"),
        notify_on_success=_bool(nt.get("notify_on_success"), False),
        notify_on_error=_bool(nt.get("notify_on_error"), True),
        email_enabled=_bool(nt.get("email_enabled"), False),
        smtp_host_env=str(nt.get("smtp_host_env", "SMTP_HOST") or "SMTP_HOST"),
        smtp_port=int(nt.get("smtp_port", 587)),
        smtp_user_env=str(nt.get("smtp_user_env", "SMTP_USER") or "SMTP_USER"),
        smtp_password_env=str(nt.get("smtp_password_env", "SMTP_PASSWORD") or "SMTP_PASSWORD"),
        email_from_env=str(nt.get("email_from_env", "NOTIFY_EMAIL_FROM") or "NOTIFY_EMAIL_FROM"),
        email_to_env=str(nt.get("email_to_env", "NOTIFY_EMAIL_TO") or "NOTIFY_EMAIL_TO"),
    )

    cfg = AppConfig(
        project_root=config_path.resolve().parent,
        github=github,
        schedule=schedule,
        backfill=backfill,
        streak_protection=streak,
        weekly_summary=weekly,
        llm=llm,
        content=content,
        logging=logging_cfg,
        notifications=notifications,
    )
    validate_config(cfg)
    return cfg


def validate_config(cfg: AppConfig) -> None:
    """Raise ConfigError listing every invalid setting in one pass."""
    errors: list[str] = []

    try:
        ZoneInfo(cfg.schedule.timezone)
    except ZoneInfoNotFoundError:
        errors.append(f"schedule.timezone: unknown IANA timezone {cfg.schedule.timezone!r}")
    try:
        start = parse_hhmm(cfg.schedule.window_start)
        end = parse_hhmm(cfg.schedule.window_end)
        if start >= end:
            errors.append("schedule.window_start must be earlier than schedule.window_end (same-day window)")
    except ConfigError as exc:
        errors.append(f"schedule: {exc}")

    if not (0 <= cfg.schedule.commits_per_day_min <= cfg.schedule.commits_per_day_max <= 10):
        errors.append("schedule.commits_per_day_min/max must satisfy 0 <= min <= max <= 10")
    if cfg.schedule.min_delay_seconds < 0 or cfg.schedule.max_delay_seconds < cfg.schedule.min_delay_seconds:
        errors.append("schedule.min_delay_seconds/max_delay_seconds must be non-negative and ordered")
    if not (0 <= cfg.schedule.grace_hours_after_midnight <= 23):
        errors.append("schedule.grace_hours_after_midnight must be between 0 and 23")
    for day in cfg.schedule.weekend_days:
        try:
            weekday_index(day)
        except ConfigError as exc:
            errors.append(f"schedule.weekend_days: {exc}")

    if cfg.backfill.max_days < 0 or cfg.backfill.max_days > 365:
        errors.append("backfill.max_days must be between 0 and 365")
    if cfg.backfill.max_commits_per_run < 1:
        errors.append("backfill.max_commits_per_run must be at least 1")
    if cfg.backfill.delay_seconds < 0:
        errors.append("backfill.delay_seconds must be non-negative")

    if not (0 <= cfg.streak_protection.lookback_days <= 30):
        errors.append("streak_protection.lookback_days must be between 0 and 30")
    if cfg.weekly_summary.enabled:
        try:
            weekly_index = weekday_index(cfg.weekly_summary.weekday)
            if cfg.schedule.skip_weekends and weekly_index in {weekday_index(day) for day in cfg.schedule.weekend_days}:
                errors.append(
                    "weekly_summary.weekday is skipped by schedule.skip_weekends; "
                    "choose a weekday or disable skip_weekends"
                )
        except ConfigError as exc:
            errors.append(f"weekly_summary.weekday: {exc}")

    if cfg.llm.provider not in VALID_PROVIDERS:
        errors.append(f"llm.provider must be one of {', '.join(VALID_PROVIDERS)}")
    if cfg.llm.provider != "none" and not cfg.llm.model:
        errors.append("llm.model is required when llm.provider is not 'none' (set it to a current model ID)")
    if cfg.llm.provider != "none" and not cfg.llm.api_key_env:
        errors.append("llm.api_key_env must name an environment variable")
    if not (0.0 <= cfg.llm.temperature <= 2.0):
        errors.append("llm.temperature must be between 0 and 2")
    if cfg.llm.max_output_tokens < 200:
        errors.append("llm.max_output_tokens must be at least 200")
    if cfg.llm.max_retries < 0 or cfg.llm.max_retries > 10:
        errors.append("llm.max_retries must be between 0 and 10")

    if not cfg.content.types:
        errors.append("content.types must contain at least one type")
    for content_type in cfg.content.types:
        if content_type not in VALID_CONTENT_TYPES:
            errors.append(f"content.types: unknown type {content_type!r}; valid: {', '.join(VALID_CONTENT_TYPES)}")
    if cfg.content.weather.enabled:
        if cfg.content.weather.latitude is None or cfg.content.weather.longitude is None:
            errors.append("content.weather.enabled requires latitude and longitude")
        if not (-90 <= (cfg.content.weather.latitude or 0) <= 90):
            errors.append("content.weather.latitude must be between -90 and 90")
        if not (-180 <= (cfg.content.weather.longitude or 0) <= 180):
            errors.append("content.weather.longitude must be between -180 and 180")

    if cfg.logging.level not in VALID_LEVELS:
        errors.append(f"logging.level must be one of {', '.join(VALID_LEVELS)}")

    if errors:
        raise ConfigError("Invalid configuration:\n  - " + "\n  - ".join(errors))


def public_config(cfg: AppConfig) -> dict[str, Any]:
    """Return a log-safe summary (no token or API key values, only env names)."""
    return {
        "repository": cfg.github.repository,
        "branch": cfg.github.base_branch or "(repository default)",
        "timezone": cfg.schedule.timezone,
        "window": f"{cfg.schedule.window_start}-{cfg.schedule.window_end}",
        "commits_per_day": f"{cfg.schedule.commits_per_day_min}-{cfg.schedule.commits_per_day_max}",
        "skip_weekends": cfg.schedule.skip_weekends,
        "provider": cfg.llm.provider,
        "model": cfg.llm.model,
        "content_types": cfg.content.types,
        "backfill_max_days": cfg.backfill.max_days,
        "weekly_summary": cfg.weekly_summary.enabled,
        "streak_protection": cfg.streak_protection.enabled,
    }
