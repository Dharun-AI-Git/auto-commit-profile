"""Git workspace, GitHub API wrapper, and the commit planner.

The planner is deterministic per day: a seed + date chooses the daily target
(1-5 by default) and the exact minute slots inside the configured window.  A
GitHub Actions job can run every few hours, and each run commits any slots
that are due.  Because the slots live in ``data/state.json``, every run agrees
on the plan and no minute is reused.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from .ai_generator import AIGenerator, GeneratedContent
from .config import AppConfig
from .utils import (
    ConfigError,
    GitError,
    SecretDetectedError,
    StateStore,
    append_text,
    assert_no_secrets,
    atomic_write_text,
    find_secrets,
    http_status,
    is_retryable_http,
    minute_key,
    parse_hhmm,
    retry_call,
    safe_slug,
    weekday_index,
)


# ---------------------------------------------------------------------------
# GitHub API wrapper (PyGithub)
# ---------------------------------------------------------------------------

@dataclass
class RemoteInfo:
    repository: str
    default_branch: str
    clone_url: str
    author_name: str
    author_email: str
    is_fork: bool = False
    private: bool = False


class GitHubRemote:
    """Small PyGithub wrapper used for repo metadata and the commit identity."""

    def __init__(self, cfg: AppConfig, token: str, logger: Optional[logging.Logger] = None) -> None:
        self.cfg = cfg
        self.token = token
        self.logger = logger or logging.getLogger(__name__)

    def info(self) -> RemoteInfo:
        try:
            from github import Auth, Github
        except ImportError as exc:  # pragma: no cover
            raise GitError("PyGithub is not installed; run pip install -r requirements.txt") from exc

        api_url = self.cfg.github.api_url or "https://api.github.com"
        gh = Github(auth=Auth.Token(self.token), base_url=api_url, timeout=30, retry=0)

        def get_repo() -> Any:
            return gh.get_repo(self.cfg.github.repository)

        try:
            repo = retry_call(
                get_repo,
                attempts=5,
                base_delay=2.0,
                max_delay=60.0,
                retry_if=is_retryable_http,
                description="GitHub get_repo",
                logger=self.logger,
            )
        except Exception as exc:  # noqa: BLE001
            raise GitError(
                f"Could not open GitHub repository {self.cfg.github.repository!r}. "
                "Check the repo name, the token's repository access, and that the token has Contents: Read and write."
            ) from exc

        default_branch = self.cfg.github.base_branch
        if not default_branch:
            try:
                default_branch = retry_call(
                    lambda: repo.default_branch,
                    attempts=4,
                    base_delay=2.0,
                    max_delay=60.0,
                    retry_if=is_retryable_http,
                    description="GitHub default_branch",
                    logger=self.logger,
                )
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("Could not read default branch (%s); falling back to 'main'", exc)
                default_branch = None
        default_branch = default_branch or "main"

        user_name = ""
        user_email = ""
        user_login = ""
        user_id: Optional[int] = None
        try:
            user = retry_call(
                lambda: gh.get_user(),
                attempts=4,
                base_delay=2.0,
                max_delay=60.0,
                retry_if=is_retryable_http,
                description="GitHub get_user",
                logger=self.logger,
            )
            user_name = getattr(user, "name", None) or ""
            user_email = getattr(user, "email", None) or ""
            user_login = getattr(user, "login", None) or ""
            user_id = getattr(user, "id", None)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("Could not read the authenticated GitHub user (%s); using repository owner", exc)
            owner = repo.owner
            user_name = getattr(owner, "name", None) or getattr(owner, "login", "") or ""
            user_login = getattr(owner, "login", "") or ""
            user_id = getattr(owner, "id", None)

        author_name = self.cfg.github.author_name or user_name or user_login
        author_email = self.cfg.github.author_email
        if not author_email:
            if user_login and user_id:
                author_email = f"{user_id}+{user_login}@users.noreply.github.com"
            elif user_login:
                author_email = f"{user_login}@users.noreply.github.com"
            else:
                author_email = user_email
        if not author_name or not author_email:
            raise GitError(
                "Could not determine a git author identity. Set github.author_name and github.author_email in config.yaml."
            )

        is_fork = bool(getattr(repo, "fork", False))
        if is_fork:
            self.logger.warning(
                "Repository %s is a fork. Commits in forks do not count toward the contribution graph; "
                "use a standalone repository instead.",
                self.cfg.github.repository,
            )

        return RemoteInfo(
            repository=self.cfg.github.repository,
            default_branch=default_branch,
            clone_url=getattr(repo, "clone_url", "") or f"https://github.com/{self.cfg.github.repository}.git",
            author_name=author_name,
            author_email=author_email,
            is_fork=is_fork,
            private=bool(getattr(repo, "private", False)),
        )


# ---------------------------------------------------------------------------
# Git workspace
# ---------------------------------------------------------------------------

class GitWorkspace:
    """A thin, auditable wrapper around the git CLI."""

    def __init__(
        self,
        path: str | Path,
        remote_url: str,
        branch: str,
        author_name: str,
        author_email: str,
        *,
        token: str = "",
        fresh_cache: bool = False,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.path = Path(path).resolve()
        self.remote_url = remote_url
        self.branch = branch or "main"
        self.author_name = author_name
        self.author_email = author_email
        self.token = token
        self.fresh_cache = fresh_cache
        self.logger = logger or logging.getLogger(__name__)
        self._askpass_dir: Optional[Path] = None
        self._askpass_path: Optional[Path] = None

    # -- process helpers -------------------------------------------------

    def _askpass(self) -> Path:
        if self._askpass_path and self._askpass_path.exists():
            return self._askpass_path
        self._askpass_dir = Path(tempfile.mkdtemp(prefix="auto-committer-askpass-"))
        script = self._askpass_dir / "askpass.sh"
        script.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  *sername*) printf '%s\\n' 'x-access-token' ;;\n"
            "  *) printf '%s\\n' \"$GH_TOKEN\" ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        script.chmod(0o700)
        self._askpass_path = script
        return script

    def _env(self, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        if self.token:
            env["GH_TOKEN"] = self.token
            env["GIT_ASKPASS"] = str(self._askpass())
        if extra:
            env.update(extra)
        return env

    def _scrub(self, text: str) -> str:
        if not text:
            return ""
        if self.token:
            text = text.replace(self.token, "***")
        text = re.sub(r"https://[^@\s]+@github\.com", "https://***@github.com", text)
        return text

    def run(
        self,
        args: list[str],
        *,
        check: bool = True,
        env_extra: Optional[dict[str, str]] = None,
        timeout: int = 180,
        cwd: Optional[Path] = None,
    ) -> subprocess.CompletedProcess[str]:
        command = ["git", *args]
        try:
            proc = subprocess.run(
                command,
                cwd=str(cwd or self.path),
                env=self._env(env_extra),
                text=True,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"git command timed out after {timeout}s") from exc
        if check and proc.returncode != 0:
            detail = self._scrub((proc.stderr or proc.stdout or "").strip())
            raise GitError(f"git {' '.join(args[:3])} failed: {detail[-2000:]}")
        return proc

    # -- repository lifecycle -------------------------------------------

    def _has_remote_branch(self) -> bool:
        return self.run(
            ["rev-parse", "--verify", f"refs/remotes/origin/{self.branch}"],
            check=False,
        ).returncode == 0

    def _current_branch(self) -> str:
        proc = self.run(["rev-parse", "--abbrev-ref", "HEAD"], check=False)
        return proc.stdout.strip() if proc.returncode == 0 else ""

    def ensure(self) -> None:
        """Clone the repo if needed, then bring the working tree up to date."""
        if not (self.path / ".git").exists():
            if not self.remote_url:
                raise GitError("No remote URL is available. Set github.repository or github.remote_url.")
            if self.path.exists() and any(self.path.iterdir()):
                raise GitError(f"{self.path} exists but is not a git repository; choose an empty local_path")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            proc = self.run(
                ["clone", "--no-tags", self.remote_url, str(self.path)],
                check=False,
                timeout=300,
                cwd=self.path.parent,
            )
            if proc.returncode != 0:
                detail = self._scrub((proc.stderr or proc.stdout or "").strip())
                raise GitError(f"git clone failed: {detail[-2000:]}")
            self.path = self.path.resolve()
            self.logger.info("Cloned repository into %s", self.path)
            # An empty repository has no branch yet.
            if not self._has_remote_branch():
                self.run(["checkout", "-B", self.branch])
            elif self._current_branch() != self.branch:
                self.run(["checkout", "-B", self.branch, f"origin/{self.branch}"])
            return

        # Existing clone.
        self.run(["fetch", "origin", "--prune"])
        has_remote = self._has_remote_branch()
        if self.fresh_cache:
            # This is the bot's private cache: make it exactly match the remote.
            if has_remote:
                self.run(["checkout", "-f", "-B", self.branch, f"origin/{self.branch}"])
                self.run(["reset", "--hard", f"origin/{self.branch}"])
            else:
                self.run(["checkout", "-f", "-B", self.branch])
            self.run(["clean", "-fd"])
            return

        # External checkout (e.g. actions/checkout or a user-supplied path).
        if has_remote:
            if self._current_branch() != self.branch:
                self.run(["checkout", "-B", self.branch, f"origin/{self.branch}"])
            else:
                self.run(["merge", "--ff-only", f"origin/{self.branch}"], check=False)
        else:
            self.run(["checkout", "-B", self.branch])
        dirty = self.run(["status", "--porcelain"]).stdout.strip()
        if dirty:
            raise GitError(
                "The checkout has uncommitted changes. Commit/stash them, or use the bot's dedicated cache instead. "
                f"Path: {self.path}"
            )

    # -- commits ---------------------------------------------------------

    def commit(self, paths: list[str], message: str, when: datetime) -> Optional[str]:
        """Stage *paths*, scan the staged diff, and commit with *when* as both dates."""
        if not paths:
            return None
        assert_no_secrets(message, "commit message")
        self.run(["add", "--", *paths])
        if not self.run(["diff", "--cached", "--name-only"]).stdout.strip():
            self.logger.warning("Nothing staged for commit %r; skipping", message)
            return None
        diff = self.run(["diff", "--cached", "--unified=0", "--no-color"]).stdout
        names = find_secrets(diff)
        if names:
            self.run(["reset", "--quiet"], check=False)
            raise SecretDetectedError(f"Refusing to commit: staged diff contains secret-like pattern(s): {', '.join(names)}")
        stamp = when.isoformat(timespec="seconds")
        env_extra = {
            "GIT_AUTHOR_NAME": self.author_name,
            "GIT_AUTHOR_EMAIL": self.author_email,
            "GIT_COMMITTER_NAME": self.author_name,
            "GIT_COMMITTER_EMAIL": self.author_email,
            "GIT_AUTHOR_DATE": stamp,
            "GIT_COMMITTER_DATE": stamp,
        }
        self.run(["commit", "-m", message], env_extra=env_extra)
        return self.run(["rev-parse", "HEAD"]).stdout.strip()

    @staticmethod
    def _retryable_push_error(exc: BaseException) -> bool:
        text = str(exc).lower()
        for marker in (
            "authentication failed",
            "could not read username",
            "repository not found",
            "permission denied",
            "403",
            "401",
        ):
            if marker in text:
                return False
        return True

    def push(self) -> None:
        """Push HEAD to the configured branch, with rebase recovery and backoff."""
        def attempt() -> None:
            proc = self.run(["push", "origin", f"HEAD:{self.branch}"], check=False, timeout=180)
            if proc.returncode == 0:
                return
            detail = self._scrub((proc.stderr or proc.stdout or "").strip())
            lowered = detail.lower()
            if "non-fast-forward" in lowered or "fetch first" in lowered or "rejected" in lowered:
                pull = self.run(["pull", "--rebase", "origin", self.branch], check=False, timeout=180)
                if pull.returncode != 0:
                    self.run(["rebase", "--abort"], check=False)
                    raise GitError(f"git push rejected and rebase failed: {detail[-1500:]}")
                second = self.run(["push", "origin", f"HEAD:{self.branch}"], check=False, timeout=180)
                if second.returncode == 0:
                    return
                detail = self._scrub((second.stderr or second.stdout or "").strip())
            raise GitError(f"git push failed: {detail[-1500:]}")

        retry_call(
            attempt,
            attempts=5,
            base_delay=2.0,
            max_delay=60.0,
            retry_if=self._retryable_push_error,
            description="git push",
            logger=self.logger,
        )

    def log_commits(self, since: datetime) -> list[dict[str, Any]]:
        """Return commits on the current branch since *since* (author dates included)."""
        fmt = "%H%x1f%aI%x1f%s%x1e"
        proc = self.run(["log", f"--since={since.isoformat()}", f"--format={fmt}"], check=False)
        if proc.returncode != 0:
            return []
        commits: list[dict[str, Any]] = []
        for record in proc.stdout.split("\x1e"):
            record = record.strip("\n")
            if not record:
                continue
            parts = record.split("\x1f")
            if len(parts) < 3:
                continue
            commit_hash, author_iso, message = parts[0].strip(), parts[1].strip(), parts[2].strip()
            try:
                when = datetime.fromisoformat(author_iso)
            except ValueError:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=ZoneInfo("UTC"))
            commits.append({"hash": commit_hash, "when": when, "message": message})
        return commits


# ---------------------------------------------------------------------------
# Commit planner / executor
# ---------------------------------------------------------------------------

class AutoCommitter:
    def __init__(
        self,
        cfg: AppConfig,
        workspace: GitWorkspace,
        ai: AIGenerator,
        state: StateStore,
        *,
        dry_run: bool = False,
        now_fn: Optional[Any] = None,
        sleep_fn: Optional[Any] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.cfg = cfg
        self.ws = workspace
        self.ai = ai
        self.state = state
        self.dry_run = dry_run
        self.tz = ZoneInfo(cfg.schedule.timezone)
        self.now_fn = now_fn or (lambda: datetime.now(self.tz))
        self.sleep_fn = sleep_fn or time.sleep
        self.logger = logger or logging.getLogger(__name__)
        self.rng = random.Random()
        self.used_minutes: set[str] = set()
        self.recent_messages: list[str] = []
        self.recent_types: list[str] = []
        self.pending_push = False
        self.commits_made = 0
        self.preview: list[dict[str, Any]] = []
        self.committed: list[dict[str, Any]] = []
        self._git_commits: list[dict[str, Any]] = []
        self._weekend_set = {weekday_index(day) for day in cfg.schedule.weekend_days}
        self._sync_from_git()

    # ------------------------------------------------------------------
    # Time helpers
    # ------------------------------------------------------------------

    def _now(self) -> datetime:
        value = self.now_fn()
        if value.tzinfo is None:
            value = value.replace(tzinfo=self.tz)
        return value.astimezone(self.tz)

    def _window_bounds(self, day: date) -> tuple[datetime, datetime]:
        start = datetime.combine(day, parse_hhmm(self.cfg.schedule.window_start), tzinfo=self.tz)
        end = datetime.combine(day, parse_hhmm(self.cfg.schedule.window_end), tzinfo=self.tz)
        return start, end

    @staticmethod
    def _slot_datetime(day: date, hhmm: str, tz: ZoneInfo) -> datetime:
        hour, minute = hhmm.split(":")
        return datetime.combine(day, dt_time(int(hour), int(minute)), tzinfo=tz)

    # ------------------------------------------------------------------
    # State synchronisation
    # ------------------------------------------------------------------

    def _sync_from_git(self) -> None:
        now = self._now()
        since = datetime.combine(now.date() - timedelta(days=120), dt_time.min, tzinfo=self.tz)
        commits = self.ws.log_commits(since)
        self._git_commits = sorted(commits, key=lambda item: item["when"])
        for commit in self._git_commits:
            local = commit["when"].astimezone(self.tz)
            date_s = local.date().isoformat()
            key = minute_key(local)
            self.used_minutes.add(key)
            day = self.state.day(date_s)
            existing_by_key = {(entry.get("minute"), entry.get("message")): entry for entry in day.get("done", [])}
            existing_by_hash = {entry.get("hash"): entry for entry in day.get("done", []) if entry.get("hash")}
            entry = existing_by_key.get((key, commit["message"])) or existing_by_hash.get(commit["hash"])
            if entry:
                entry["hash"] = commit["hash"]
                entry["minute"] = key
                entry["message"] = commit["message"]
                entry.setdefault("type", "external")
            else:
                day["done"].append({
                    "minute": key,
                    "hash": commit["hash"],
                    "message": commit["message"],
                    "type": "external",
                })

        # Deduplicate and keep the recent history in chronological order.
        all_entries: list[dict[str, Any]] = []
        for date_s, day in self.state.data.get("days", {}).items():
            seen: set[tuple[Any, Any]] = set()
            cleaned: list[dict[str, Any]] = []
            for entry in sorted(day.get("done", []), key=lambda item: str(item.get("minute", ""))):
                identity = (entry.get("minute"), entry.get("message"))
                if identity in seen:
                    continue
                seen.add(identity)
                cleaned.append(entry)
            day["done"] = cleaned
            for entry in cleaned:
                all_entries.append(entry)
        all_entries.sort(key=lambda item: str(item.get("minute", "")))
        self.recent_types = [str(entry.get("type", "external")) for entry in all_entries[-10:]]

        messages = [str(item) for item in self.state.data.get("recent_messages", [])]
        for commit in self._git_commits:
            if commit["message"] not in messages:
                messages.append(commit["message"])
        self.recent_messages = messages[-100:]
        self.state.data["recent_messages"] = self.recent_messages

    # ------------------------------------------------------------------
    # Daily plan
    # ------------------------------------------------------------------

    def _plan_rng(self, day: date, purpose: str) -> random.Random:
        return random.Random(f"{self.cfg.schedule.seed}:{day.isoformat()}:{purpose}")

    def _sample_slots(
        self,
        day: date,
        count: int,
        used: set[str],
        rng: random.Random,
        start_dt: Optional[datetime] = None,
        end_dt: Optional[datetime] = None,
    ) -> list[str]:
        if count <= 0:
            return []
        start, end = self._window_bounds(day)
        start = start_dt or start
        end = end_dt or end
        total = int((end - start).total_seconds() // 60)
        if total <= 0:
            return []
        indices = list(range(total))
        rng.shuffle(indices)
        chosen: list[str] = []
        for index in indices:
            moment = start + timedelta(minutes=index)
            if minute_key(moment) in used:
                continue
            chosen.append(moment.strftime("%H:%M"))
            if len(chosen) >= count:
                break
        return chosen

    def _repair_slots(self, day: date, day_state: dict[str, Any]) -> None:
        date_s = day.isoformat()
        planned = day_state.get("planned")
        if planned is None:
            return
        planned = int(planned)
        done_minutes = {entry.get("minute") for entry in day_state.get("done", [])}
        clean: list[str] = []
        for slot in day_state.get("slots") or []:
            key = f"{date_s}T{slot}"
            if key in self.used_minutes and key not in done_minutes:
                continue  # a different commit already occupies this minute
            if slot not in clean:
                clean.append(slot)
        if len(clean) < planned:
            extra = self._sample_slots(
                day,
                planned - len(clean),
                self.used_minutes | {f"{date_s}T{slot}" for slot in clean},
                self._plan_rng(day, "repair"),
            )
            clean.extend(extra)
        if len(clean) > planned:
            clean = clean[:planned]
        day_state["slots"] = sorted(clean)
        day_state["planned"] = len(clean)

    def ensure_plan(self, day: date) -> dict[str, Any]:
        """Return the stable plan for *day*, creating it on first use."""
        date_s = day.isoformat()
        day_state = self.state.day(date_s)
        if day_state.get("planned") is not None:
            self._repair_slots(day, day_state)
            return day_state

        if self.cfg.schedule.skip_weekends and day.weekday() in self._weekend_set:
            day_state.update({"planned": 0, "slots": []})
            return day_state

        rng = self._plan_rng(day, "count")
        target = rng.randint(self.cfg.schedule.commits_per_day_min, self.cfg.schedule.commits_per_day_max)
        slots = self._sample_slots(day, target, self.used_minutes, self._plan_rng(day, "slots"))
        day_state["planned"] = len(slots)
        day_state["slots"] = sorted(slots)
        return day_state

    def due_slots(self, day: date, now: datetime) -> list[datetime]:
        day_state = self.ensure_plan(day)
        planned = int(day_state.get("planned") or 0)
        remaining = planned - len(day_state.get("done", []))
        if remaining <= 0:
            return []
        date_s = day.isoformat()
        done_minutes = {entry.get("minute") for entry in day_state.get("done", [])}
        due: list[datetime] = []
        for slot in sorted(day_state.get("slots") or []):
            key = f"{date_s}T{slot}"
            if key in done_minutes:
                continue
            moment = self._slot_datetime(day, slot, self.tz)
            if moment <= now:
                due.append(moment)
        return due[:remaining]

    def _choose_forced_slots(self, now: datetime, count: int) -> list[datetime]:
        day = now.date()
        start, end = self._window_bounds(day)
        used = set(self.used_minutes)
        chosen: list[str] = []
        if start <= now <= end:
            chosen = self._sample_slots(day, count, used, self.rng, start, now)
        elif now > end:
            chosen = self._sample_slots(day, count, used, self.rng, start, end)
        # Fill any shortfall from the minutes immediately before "now" (or the
        # end of the window).  These are still unique minutes.
        cursor = now if now < start else (end if now > end else now)
        step = 1
        while len(chosen) < count and step < 60 * 24:
            moment = cursor - timedelta(minutes=step)
            key = minute_key(moment)
            slot = moment.strftime("%H:%M")
            if key not in used and slot not in chosen:
                chosen.append(slot)
                used.add(key)
            step += 1
        chosen = sorted(set(chosen))[:count]
        for slot in chosen:
            self.used_minutes.add(f"{day.isoformat()}T{slot}")
        return [self._slot_datetime(day, slot, self.tz) for slot in chosen]

    # ------------------------------------------------------------------
    # Weekly / streak helpers
    # ------------------------------------------------------------------

    def _weekly_due(self, today: date) -> bool:
        if not self.cfg.weekly_summary.enabled:
            return False
        if today.weekday() != weekday_index(self.cfg.weekly_summary.weekday):
            return False
        day_state = self.ensure_plan(today)
        if not day_state.get("planned"):
            return False
        return not bool(day_state.get("weekly_summary"))

    def _weekly_stats(self, today: date) -> dict[str, Any]:
        start = today - timedelta(days=7)
        by_day: dict[str, int] = {}
        by_type: dict[str, int] = {}
        total = 0
        for offset in range(7):
            current = start + timedelta(days=offset)
            day_state = self.state.day(current.isoformat(), create=False) or {}
            done = day_state.get("done", [])
            by_day[current.isoformat()] = len(done)
            total += len(done)
            for entry in done:
                key = str(entry.get("type", "external"))
                by_type[key] = by_type.get(key, 0) + 1
        lines = [
            f"- Total commits: {total}",
            "- By day: " + ", ".join(f"{key} ({value})" for key, value in by_day.items()),
            "- By type: " + (", ".join(f"{key} ({value})" for key, value in sorted(by_type.items())) or "none"),
        ]
        return {
            "total": total,
            "by_day": by_day,
            "by_type": by_type,
            "start": start.isoformat(),
            "end": (today - timedelta(days=1)).isoformat(),
            "markdown": "\n".join(lines),
        }

    def _previous_scheduled_day(self, day: date) -> Optional[date]:
        cursor = day - timedelta(days=1)
        for _ in range(14):
            day_state = self.ensure_plan(cursor)
            if int(day_state.get("planned") or 0) > 0:
                return cursor
            cursor -= timedelta(days=1)
        return None

    def _streak_gap_dates(self, today: date) -> list[date]:
        """Return consecutive zero-commit scheduled days before today, if a streak existed."""
        if not self.cfg.streak_protection.enabled or self.cfg.streak_protection.lookback_days <= 0:
            return []
        gaps: list[date] = []
        cursor = today - timedelta(days=1)
        max_scan = self.cfg.streak_protection.lookback_days + 14
        for _ in range(max_scan):
            if len(gaps) >= self.cfg.streak_protection.lookback_days:
                break
            day_state = self.ensure_plan(cursor)
            if int(day_state.get("planned") or 0) > 0:
                if day_state.get("done"):
                    break
                gaps.append(cursor)
            cursor -= timedelta(days=1)
        if not gaps:
            return []
        before = self._previous_scheduled_day(min(gaps))
        if before is None:
            return []
        before_state = self.ensure_plan(before)
        if not before_state.get("done"):
            return []
        return list(reversed(gaps))

    # ------------------------------------------------------------------
    # Content rendering
    # ------------------------------------------------------------------

    def _unique_path(self, relative: str) -> str:
        target = self.ws.path / relative
        if not target.exists():
            return relative
        path = Path(relative)
        for number in range(2, 1000):
            candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
            if not (self.ws.path / candidate).exists():
                return candidate.as_posix()
        raise GitError(f"Could not find a free filename for {relative}")

    def _render_content(
        self,
        content: GeneratedContent,
        day: date,
        slot_dt: datetime,
        *,
        weather: Optional[dict[str, Any]] = None,
        weekly_stats: Optional[dict[str, Any]] = None,
    ) -> tuple[str, str, str]:
        date_s = day.isoformat()
        slug = safe_slug(content.title, 48)
        stamp = f"{date_s} · {slot_dt.strftime('%H:%M')} {self.cfg.schedule.timezone}"
        if content.content_type == "journal":
            text = f"\n## {date_s} — {content.title}\n\n_{stamp}_\n\n{content.body.strip()}\n"
            return "data/journal.md", text, "append"

        folders = {
            "learning": "content/learning",
            "snippet": "content/snippets",
            "fact": "content/facts",
            "book_excerpt": "content/book-notes",
            "weather": "content/weather",
            "weekly_summary": "content/weekly",
        }
        folder = folders.get(content.content_type, "content/notes")
        relative = f"{folder}/{date_s}-{slug}.md"
        relative = self._unique_path(relative)
        body = content.body.strip()
        if content.content_type == "snippet" and content.code:
            body += f"\n\n```{content.language or 'text'}\n{content.code.strip()}\n```"
        if content.content_type == "weather" and weather:
            body += (
                "\n\n## Data\n\n"
                "| Field | Value |\n| --- | --- |\n"
                f"| Location | {weather.get('location', 'n/a')} |\n"
                f"| Conditions | {weather.get('description', 'n/a')} |\n"
                f"| Temperature | {weather.get('temperature', 'n/a')} °C |\n"
                f"| Feels like | {weather.get('feels_like', 'n/a')} °C |\n"
                f"| Humidity | {weather.get('humidity', 'n/a')} % |\n"
                f"| Wind speed | {weather.get('wind_speed', 'n/a')} km/h |\n"
                f"| Observed at | {weather.get('observed_at', 'n/a')} |\n"
            )
        if content.content_type == "weekly_summary" and weekly_stats:
            body += "\n\n## Activity\n\n" + str(weekly_stats.get("markdown", ""))
        text = f"# {content.title}\n\n_{stamp}_\n\n{body.strip()}\n"
        return relative, text, "write"

    # ------------------------------------------------------------------
    # Commit creation
    # ------------------------------------------------------------------

    def _sleep_for(self, delay: Any) -> None:
        if self.dry_run or delay in (None, 0, "0"):
            return
        if delay == "normal":
            seconds = self.rng.uniform(self.cfg.schedule.min_delay_seconds, self.cfg.schedule.max_delay_seconds)
        elif delay == "backfill":
            seconds = float(self.cfg.backfill.delay_seconds)
        else:
            seconds = float(delay)
        if seconds > 0:
            self.sleep_fn(seconds)

    def _cap_reached(self) -> bool:
        if self.commits_made >= self.cfg.backfill.max_commits_per_run:
            self.logger.warning(
                "Reached backfill.max_commits_per_run=%d; stopping this run. Run again to continue.",
                self.cfg.backfill.max_commits_per_run,
            )
            return True
        return False

    def _choose_type(self, day: date, *, allow_weather: bool) -> str:
        index = len(self.state.day(day.isoformat()).get("done", []))
        rng = random.Random(f"{self.cfg.schedule.seed}:{day.isoformat()}:{index}:type")
        return self.ai.choose_type(
            list(self.cfg.content.types),
            rng,
            self.recent_types,
            weather_available=allow_weather,
        )

    def _make_commit(
        self,
        day: date,
        slot_dt: datetime,
        *,
        weekly: bool = False,
        delay: Any = "normal",
        weather: Optional[dict[str, Any]] = None,
    ) -> bool:
        if self._cap_reached():
            return False
        date_s = day.isoformat()
        slot_key = minute_key(slot_dt)
        self.used_minutes.add(slot_key)

        weekly_stats: Optional[dict[str, Any]] = None
        if weekly:
            content_type = "weekly_summary"
            weekly_stats = self._weekly_stats(day)
            context: dict[str, Any] = {"index": 0, "weekly_stats": weekly_stats}
            weather = None
        else:
            allow_weather = weather is not None
            content_type = self._choose_type(day, allow_weather=allow_weather)
            context = {"index": len(self.state.day(date_s).get("done", []))}
            if content_type != "weather":
                weather = None

        content = self.ai.generate(
            content_type,
            date_s,
            context=context,
            avoid_messages=self.recent_messages[-50:],
            weather=weather,
        )
        relative, file_text, mode = self._render_content(
            content,
            day,
            slot_dt,
            weather=weather,
            weekly_stats=weekly_stats,
        )

        if self.dry_run:
            self.preview.append({
                "date": date_s,
                "time": slot_dt.strftime("%H:%M"),
                "type": content.content_type,
                "message": content.commit_message,
                "path": relative,
                "title": content.title,
                "source": content.source,
                "weekly": weekly,
            })
            self.commits_made += 1
            self.recent_types.append(content.content_type)
            self.recent_messages.append(content.commit_message)
            self.logger.info(
                "DRY-RUN %s %s | %s | %s (%s)",
                date_s,
                slot_dt.strftime("%H:%M"),
                content.commit_message,
                relative,
                content.source,
            )
            return True

        content_path = self.ws.path / relative
        old_state_text = self.state.path.read_text(encoding="utf-8") if self.state.path.exists() else None
        old_state_data = copy.deepcopy(self.state.data)
        old_content_text = content_path.read_text(encoding="utf-8") if content_path.exists() else None
        new_recent = (self.recent_messages + [content.commit_message])[-100:]

        try:
            if mode == "append":
                if not content_path.exists():
                    atomic_write_text(content_path, "# Journal\n")
                append_text(content_path, file_text)
            else:
                atomic_write_text(content_path, file_text)

            day_state = self.state.day(date_s)
            entry: dict[str, Any] = {
                "minute": slot_key,
                "message": content.commit_message,
                "type": content.content_type,
                "path": relative,
                "source": content.source,
            }
            day_state["done"].append(entry)
            if weekly:
                day_state["weekly_summary"] = True
            self.state.data["recent_messages"] = new_recent
            self.state.save()

            state_relative = self.state.path.resolve().relative_to(self.ws.path).as_posix()
            commit_hash = self.ws.commit([relative, state_relative], content.commit_message, slot_dt)
            if not commit_hash:
                raise GitError("git commit produced no changes")
        except Exception:
            # Restore the working tree and in-memory state; no partial commit
            # is left behind for the next run to trip over.
            self.state.data = old_state_data
            if old_state_text is None:
                try:
                    self.state.path.unlink()
                except FileNotFoundError:
                    pass
            else:
                atomic_write_text(self.state.path, old_state_text)
            if old_content_text is None:
                try:
                    content_path.unlink()
                except FileNotFoundError:
                    pass
            else:
                atomic_write_text(content_path, old_content_text)
            raise

        # The state file is already committed without the hash (the hash does
        # not exist until after the commit).  Keep it in memory; the next state
        # save will include it, and _sync_from_git fills it on the next run.
        entry["hash"] = commit_hash
        self.recent_types.append(content.content_type)
        self.recent_messages = new_recent
        self.commits_made += 1
        self.committed.append({
            "date": date_s,
            "time": slot_dt.strftime("%H:%M"),
            "hash": commit_hash,
            "message": content.commit_message,
            "path": relative,
            "type": content.content_type,
            "source": content.source,
        })
        self.logger.info(
            "Committed %s | %s %s | %s | %s (%s)",
            commit_hash[:8],
            date_s,
            slot_dt.strftime("%H:%M"),
            content.commit_message,
            relative,
            content.source,
        )
        try:
            self.ws.push()
            self.pending_push = False
        except Exception as exc:  # noqa: BLE001 - final flush below will retry
            self.pending_push = True
            self.logger.warning("Push failed after %s; will retry at the end of this run: %s", commit_hash[:8], exc)
        self._sleep_for(delay)
        return True

    # ------------------------------------------------------------------
    # Date processing / public entry point
    # ------------------------------------------------------------------

    def _process_date(self, day: date, now: datetime, *, weekly: bool, delay: Any) -> None:
        due = self.due_slots(day, now)
        for index, slot_dt in enumerate(due):
            if self._cap_reached():
                return
            weather = None
            if day == now.date():
                weather = self.ai.get_weather()
            self._make_commit(
                day,
                slot_dt,
                weekly=weekly and index == 0,
                delay=delay,
                weather=weather,
            )

    def _process_forced(self, now: datetime, count: int) -> None:
        slots = self._choose_forced_slots(now, count)
        if not slots:
            self.logger.warning("No free minutes available for forced commits")
            return
        weekly = self._weekly_due(now.date())
        for index, slot_dt in enumerate(slots):
            if self._cap_reached():
                return
            weather = self.ai.get_weather()
            self._make_commit(
                now.date(),
                slot_dt,
                weekly=weekly and index == 0,
                delay="normal",
                weather=weather,
            )

    def run_cycle(self, *, backfill_days: int = 0, forced_commits: int = 0) -> dict[str, Any]:
        now = self._now()
        today = now.date()
        self.state.prune(today)
        dates: list[date] = []

        requested_backfill = max(0, int(backfill_days or 0))
        if requested_backfill:
            capped = min(requested_backfill, self.cfg.backfill.max_days)
            if capped != requested_backfill:
                self.logger.warning(
                    "Requested backfill of %d days; capped at backfill.max_days=%d",
                    requested_backfill,
                    self.cfg.backfill.max_days,
                )
            dates.extend(today - timedelta(days=offset) for offset in range(capped, 0, -1))

        dates.extend(self._streak_gap_dates(today))

        if self.cfg.schedule.grace_hours_after_midnight and now.hour < self.cfg.schedule.grace_hours_after_midnight:
            dates.append(today - timedelta(days=1))

        for day in sorted({item for item in dates if item < today}):
            self._process_date(day, now, weekly=False, delay="backfill")

        if forced_commits and forced_commits > 0:
            self._process_forced(now, int(forced_commits))
        else:
            self._process_date(today, now, weekly=self._weekly_due(today), delay="normal")

        if self.pending_push and not self.dry_run:
            self.ws.push()
            self.pending_push = False

        return {
            "date": today.isoformat(),
            "dry_run": self.dry_run,
            "commits": self.commits_made,
            "preview": self.preview,
            "committed": self.committed,
            "pending_push": self.pending_push,
        }
