from __future__ import annotations

import json
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from src.ai_generator import AIGenerator
from src.committer import AutoCommitter, GitWorkspace
from src.config import (
    AppConfig,
    BackfillConfig,
    ContentConfig,
    GitHubConfig,
    LLMConfig,
    LoggingConfig,
    NotificationsConfig,
    ScheduleConfig,
    StreakConfig,
    WeeklySummaryConfig,
    validate_config,
)
from src.utils import ConfigError, StateStore, find_secrets

TZ = ZoneInfo("Asia/Kolkata")


def make_cfg(tmp_path: Path, *, validate: bool = True, **overrides) -> AppConfig:
    schedule = ScheduleConfig(
        timezone="Asia/Kolkata",
        window_start="09:00",
        window_end="18:00",
        commits_per_day_min=1,
        commits_per_day_max=1,
        skip_weekends=False,
        min_delay_seconds=0,
        max_delay_seconds=0,
        seed="test-seed",
    )
    llm = LLMConfig(provider="none", model="", fallback_to_templates=True)
    content = ContentConfig(types=["journal"])
    streak = StreakConfig(enabled=False, lookback_days=1)
    weekly = WeeklySummaryConfig(enabled=False, weekday="sun")
    for key, value in overrides.items():
        if key == "schedule":
            schedule = value
        elif key == "llm":
            llm = value
        elif key == "content":
            content = value
        elif key == "streak":
            streak = value
        elif key == "weekly":
            weekly = value
        elif key == "backfill":
            pass
        else:
            raise AssertionError(f"unknown override {key}")
    cfg = AppConfig(
        project_root=tmp_path,
        github=GitHubConfig(repository="local/test"),
        schedule=schedule,
        backfill=BackfillConfig(max_days=30, max_commits_per_run=200, delay_seconds=0),
        streak_protection=streak,
        weekly_summary=weekly,
        llm=llm,
        content=content,
        logging=LoggingConfig(file=str(tmp_path / "commits.log")),
        notifications=NotificationsConfig(),
    )
    if validate:
        validate_config(cfg)
    return cfg


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), text=True, capture_output=True)
    if proc.returncode != 0:
        raise AssertionError(f"git {args} failed: {proc.stderr}")
    return proc.stdout.strip()


def make_remote(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(remote)], check=True, capture_output=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "--initial-branch=main")
    git(seed, "config", "user.name", "Seed User")
    git(seed, "config", "user.email", "seed@example.com")
    (seed / "README.md").write_text("# auto-commit-profile\n\nSeed file.\n", encoding="utf-8")
    git(seed, "add", "README.md")
    git(seed, "commit", "-m", "chore: initial commit")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-u", "origin", "main")
    return remote


class Runner:
    def __init__(self, tmp_path: Path, cfg: AppConfig, remote: Path):
        self.tmp_path = tmp_path
        self.cfg = cfg
        self.remote = remote
        self.cache = tmp_path / "cache"
        self.sleeps: list[float] = []

    def run(self, now: datetime, *, backfill: int = 0, forced: int = 0, dry_run: bool = False):
        ws = GitWorkspace(
            self.cache,
            str(self.remote),
            "main",
            "Test User",
            "test@example.com",
            fresh_cache=True,
        )
        ws.ensure()
        state = StateStore(ws.path / "data" / "state.json", self.cfg.schedule.timezone)
        state.load()
        ai = AIGenerator(self.cfg.llm, self.cfg.content)
        committer = AutoCommitter(
            self.cfg,
            ws,
            ai,
            state,
            dry_run=dry_run,
            now_fn=lambda: now,
            sleep_fn=self.sleeps.append,
        )
        return committer.run_cycle(backfill_days=backfill, forced_commits=forced)


def remote_commits(remote: Path) -> list[dict[str, str]]:
    work = remote.parent / "inspect"
    if not work.exists():
        subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True, capture_output=True)
    git(work, "fetch", "-q", "origin")
    out = git(work, "log", "origin/main", "--format=%H%x1f%aI%x1f%s")
    rows = []
    for line in out.splitlines():
        commit_hash, author_iso, message = line.split("\x1f")
        rows.append({"hash": commit_hash, "when": datetime.fromisoformat(author_iso), "message": message})
    return rows


def read_remote_file(remote: Path, relative: str) -> str:
    work = remote.parent / "inspect"
    if not work.exists():
        subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True, capture_output=True)
    git(work, "fetch", "-q", "origin")
    git(work, "checkout", "-q", "origin/main", "--", relative)
    return (work / relative).read_text(encoding="utf-8")


def test_secret_scanner_finds_common_tokens_but_not_placeholders():
    assert "github_token" in find_secrets("ghp_" + "a" * 36)
    assert "openai_key" in find_secrets("sk-" + "a" * 30)
    assert "private_key" in find_secrets("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert "discord_webhook" in find_secrets("https://discord.com/api/webhooks/123456789/" + "a" * 30)
    assert find_secrets("LLM_API_KEY=<your key>") == []
    assert find_secrets("model: gpt-4o-mini") == []


def test_config_rejects_blank_model_when_provider_is_not_none(tmp_path):
    cfg = make_cfg(tmp_path, validate=False, llm=LLMConfig(provider="openai", model=""))
    with pytest.raises(ConfigError, match="llm.model"):
        validate_config(cfg)


def test_config_accepts_offline_provider(tmp_path):
    cfg = make_cfg(tmp_path, llm=LLMConfig(provider="none", model=""))
    validate_config(cfg)


def test_offline_templates_cover_every_content_type(tmp_path):
    cfg = make_cfg(tmp_path, content=ContentConfig(types=["journal", "learning", "snippet", "fact", "book_excerpt", "weather"]))
    ai = AIGenerator(cfg.llm, cfg.content)
    stats = {"total": 3, "by_day": {}, "by_type": {}, "markdown": "- Total commits: 3"}
    weather = {"location": "Mumbai", "description": "clear sky", "temperature": 27, "feels_like": 29, "humidity": 55, "wind_speed": 8, "observed_at": "2026-12-24T10:00"}
    for content_type in ("journal", "learning", "snippet", "fact", "book_excerpt", "weather", "weekly_summary"):
        content = ai.generate(
            content_type,
            "2026-12-24",
            context={"index": 1, "weekly_stats": stats},
            weather=weather if content_type == "weather" else None,
        )
        assert content.content_type == content_type
        assert content.title and content.body
        assert content.source == "template"
        assert content.commit_message


def test_llm_invalid_output_falls_back_to_template(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    cfg = make_cfg(tmp_path, llm=LLMConfig(provider="openai", model="test-model", fallback_to_templates=True))
    ai = AIGenerator(cfg.llm, cfg.content)
    monkeypatch.setattr(ai, "_call_llm", lambda prompt: "not json at all")
    content = ai.generate("journal", "2026-12-24")
    assert content.source == "template"


def test_llm_invalid_output_raises_when_fallback_disabled(tmp_path, monkeypatch):
    from src.utils import LLMError

    monkeypatch.setenv("LLM_API_KEY", "test-key")
    cfg = make_cfg(tmp_path, llm=LLMConfig(provider="openai", model="test-model", fallback_to_templates=False))
    ai = AIGenerator(cfg.llm, cfg.content)
    monkeypatch.setattr(ai, "_call_llm", lambda prompt: "not json at all")
    with pytest.raises(LLMError):
        ai.generate("journal", "2026-12-24")


def test_llm_validation_rejects_bad_commit_message(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    cfg = make_cfg(tmp_path, llm=LLMConfig(provider="openai", model="test-model", fallback_to_templates=False))
    ai = AIGenerator(cfg.llm, cfg.content)
    bad = json.dumps({
        "content_type": "journal",
        "title": "A valid title",
        "commit_message": "update stuff",
        "body": "x" * 100,
        "code": "",
        "language": "",
    })
    with pytest.raises(Exception):
        ai._parse_and_validate(bad, "journal", "2026-12-24")


def test_first_run_makes_planned_commits_and_second_run_is_idempotent(tmp_path):
    cfg = make_cfg(tmp_path, schedule=ScheduleConfig(
        timezone="Asia/Kolkata", window_start="09:00", window_end="18:00",
        commits_per_day_min=2, commits_per_day_max=2, skip_weekends=False,
        min_delay_seconds=0, max_delay_seconds=0, seed="test-seed",
    ))
    remote = make_remote(tmp_path)
    runner = Runner(tmp_path, cfg, remote)
    now = datetime(2027, 2, 10, 19, 0, tzinfo=TZ)
    summary = runner.run(now)
    assert summary["commits"] == 2
    commits = [row for row in remote_commits(remote) if row["when"].date() == date(2027, 2, 10)]
    assert len(commits) == 2
    assert len({row["when"].strftime("%Y-%m-%dT%H:%M") for row in commits}) == 2
    state = json.loads(read_remote_file(remote, "data/state.json"))
    assert state["days"]["2027-02-10"]["planned"] == 2
    assert len(state["days"]["2027-02-10"]["done"]) == 2

    second = runner.run(now)
    assert second["commits"] == 0
    assert len([row for row in remote_commits(remote) if row["when"].date() == date(2027, 2, 10)]) == 2


def test_backfill_fills_previous_days(tmp_path):
    cfg = make_cfg(tmp_path)
    remote = make_remote(tmp_path)
    runner = Runner(tmp_path, cfg, remote)
    now = datetime(2027, 2, 10, 19, 0, tzinfo=TZ)
    summary = runner.run(now, backfill=3)
    assert summary["commits"] == 4  # three complete days plus today's normal plan
    dates = sorted({row["when"].date() for row in remote_commits(remote) if row["when"].date() >= date(2027, 2, 7)})
    assert dates == [date(2027, 2, 7), date(2027, 2, 8), date(2027, 2, 9), date(2027, 2, 10)]


def test_dry_run_changes_nothing(tmp_path):
    cfg = make_cfg(tmp_path)
    remote = make_remote(tmp_path)
    runner = Runner(tmp_path, cfg, remote)
    before = len(remote_commits(remote))
    summary = runner.run(datetime(2027, 2, 10, 19, 0, tzinfo=TZ), dry_run=True)
    assert summary["commits"] == 1
    assert summary["preview"][0]["message"]
    assert len(remote_commits(remote)) == before


def test_journal_is_appended_not_overwritten(tmp_path):
    cfg = make_cfg(tmp_path)
    remote = make_remote(tmp_path)
    runner = Runner(tmp_path, cfg, remote)
    runner.run(datetime(2027, 2, 10, 19, 0, tzinfo=TZ))
    first = read_remote_file(remote, "data/journal.md")
    runner.run(datetime(2027, 2, 11, 19, 0, tzinfo=TZ))
    second = read_remote_file(remote, "data/journal.md")
    assert first.strip() in second
    assert "2027-02-10" in second and "2027-02-11" in second


def test_forced_commits_are_unique_and_do_not_exceed_requested_count(tmp_path):
    cfg = make_cfg(tmp_path)
    remote = make_remote(tmp_path)
    runner = Runner(tmp_path, cfg, remote)
    now = datetime(2027, 2, 10, 19, 0, tzinfo=TZ)
    summary = runner.run(now, forced=3)
    assert summary["commits"] == 3
    commits = [row for row in remote_commits(remote) if row["when"].date() == date(2027, 2, 10)]
    assert len(commits) == 3
    assert len({row["when"].strftime("%Y-%m-%dT%H:%M") for row in commits}) == 3


def test_weekly_summary_is_used_for_the_first_commit_of_the_day(tmp_path):
    cfg = make_cfg(
        tmp_path,
        weekly=WeeklySummaryConfig(enabled=True, weekday="sun"),
        schedule=ScheduleConfig(
            timezone="Asia/Kolkata", window_start="09:00", window_end="18:00",
            commits_per_day_min=1, commits_per_day_max=1, skip_weekends=False,
            min_delay_seconds=0, max_delay_seconds=0, seed="test-seed",
        ),
    )
    remote = make_remote(tmp_path)
    runner = Runner(tmp_path, cfg, remote)
    now = datetime(2027, 2, 14, 19, 0, tzinfo=TZ)  # Sunday
    assert now.weekday() == 6
    summary = runner.run(now)
    assert summary["commits"] == 1
    assert summary["committed"][0]["type"] == "weekly_summary"
    state = json.loads(read_remote_file(remote, "data/state.json"))
    assert state["days"]["2027-02-14"]["weekly_summary"] is True
    weekly_files = [row for row in remote_commits(remote) if row["message"].startswith("docs: add weekly review")]
    assert weekly_files


def test_streak_protection_backfills_a_gap_when_a_streak_existed(tmp_path):
    cfg = make_cfg(tmp_path, streak=StreakConfig(enabled=True, lookback_days=1))
    remote = make_remote(tmp_path)
    runner = Runner(tmp_path, cfg, remote)
    day1 = datetime(2027, 2, 8, 19, 0, tzinfo=TZ)   # Monday
    day3 = datetime(2027, 2, 10, 19, 0, tzinfo=TZ)  # Wednesday
    runner.run(day1)
    summary = runner.run(day3)
    # Tuesday is backfilled and Wednesday's own plan is also filled.
    assert summary["commits"] == 2
    dates = sorted({row["when"].date() for row in remote_commits(remote)})
    assert date(2027, 2, 9) in dates
    assert date(2027, 2, 10) in dates


def test_skip_weekends_produces_no_weekend_commits(tmp_path):
    cfg = make_cfg(tmp_path, schedule=ScheduleConfig(
        timezone="Asia/Kolkata", window_start="09:00", window_end="18:00",
        commits_per_day_min=1, commits_per_day_max=1, skip_weekends=True,
        min_delay_seconds=0, max_delay_seconds=0, seed="test-seed",
    ))
    remote = make_remote(tmp_path)
    runner = Runner(tmp_path, cfg, remote)
    now = datetime(2027, 2, 14, 19, 0, tzinfo=TZ)  # Sunday
    summary = runner.run(now)
    assert summary["commits"] == 0
    assert not [row for row in remote_commits(remote) if row["when"].date() == date(2027, 2, 14)]


def test_load_config_from_yaml(tmp_path):
    from src.config import load_config

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
github:
  repository: owner/auto-commit-profile
schedule:
  timezone: Asia/Kolkata
  window_start: "09:00"
  window_end: "18:00"
  commits_per_day_min: 1
  commits_per_day_max: 5
llm:
  provider: none
  model: ""
content:
  types: ["journal", "fact"]
logging:
  file: logs/commits.log
""",
        encoding="utf-8",
    )
    cfg = load_config(config_path)
    assert cfg.github.repository == "owner/auto-commit-profile"
    assert cfg.llm.provider == "none"
    assert cfg.schedule.commits_per_day_max == 5


def test_retry_call_retries_then_succeeds(monkeypatch):
    from src.utils import retry_call

    monkeypatch.setattr("src.utils.time.sleep", lambda seconds: None)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("temporary")
        return "ok"

    assert retry_call(flaky, attempts=4, base_delay=0.01, max_delay=0.02) == "ok"
    assert calls["n"] == 3


def test_ensure_unique_appends_a_counter(tmp_path):
    cfg = make_cfg(tmp_path)
    ai = AIGenerator(cfg.llm, cfg.content)
    content = ai.generate("journal", "2026-12-24")
    original = content.commit_message
    unique = ai._ensure_unique(content, [original])
    assert unique.commit_message != original
    assert unique.commit_message.endswith("(2)")


def test_workflow_declares_schedule_and_manual_inputs():
    from pathlib import Path

    import yaml

    workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "auto-commit.yml"
    data = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    triggers = data.get("on", data.get(True))
    assert "schedule" in triggers
    assert "workflow_dispatch" in triggers
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert {"commits", "backfill_days", "dry_run"} <= set(inputs)


def test_main_execute_wires_remote_config_and_committer(tmp_path, monkeypatch):
    from src.main import build_parser, execute
    from src.committer import RemoteInfo
    import logging

    remote = make_remote(tmp_path)
    cache = tmp_path / "cache"
    # Prepare the local cache so execute() can reset it to the remote.
    subprocess.run(["git", "clone", "-q", str(remote), str(cache)], check=True, capture_output=True)

    cfg = make_cfg(tmp_path)
    cfg.github.repository = "owner/auto-commit-profile"
    cfg.github.local_path = str(cache)

    class FakeRemote:
        def __init__(self, *args, **kwargs):
            pass

        def info(self):
            return RemoteInfo(
                repository="owner/auto-commit-profile",
                default_branch="main",
                clone_url=str(remote),
                author_name="Test User",
                author_email="test@example.com",
            )

    monkeypatch.setattr("src.main.GitHubRemote", FakeRemote)
    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.delenv("REPO_DIR", raising=False)

    args = build_parser().parse_args(["--commits", "1"])
    summary = execute(args, cfg, logging.getLogger("test"))
    assert summary["commits"] == 1
    assert summary["repository"] == "owner/auto-commit-profile"
    assert [row for row in remote_commits(remote) if row["when"].date() == date(2027, 2, 10)] == []


def test_github_remote_builds_identity_and_clone_url(tmp_path, monkeypatch):
    from src.committer import GitHubRemote
    import github

    class FakeUser:
        login = "octocat"
        name = "The Octocat"
        email = None
        id = 583231

    class FakeOwner:
        login = "octocat"
        name = "The Octocat"
        id = 583231

    class FakeRepo:
        default_branch = "main"
        clone_url = "https://github.com/octocat/auto-commit-profile.git"
        fork = False
        private = False
        owner = FakeOwner()

    class FakeGithub:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def get_repo(self, name):
            assert name == "octocat/auto-commit-profile"
            return FakeRepo()

        def get_user(self):
            return FakeUser()

    class FakeAuth:
        @staticmethod
        def Token(value):
            return value

    monkeypatch.setattr(github, "Github", FakeGithub)
    monkeypatch.setattr(github, "Auth", FakeAuth)
    cfg = make_cfg(tmp_path)
    cfg.github.repository = "octocat/auto-commit-profile"
    info = GitHubRemote(cfg, "test-token").info()
    assert info.default_branch == "main"
    assert info.author_name == "The Octocat"
    assert info.author_email == "583231+octocat@users.noreply.github.com"
    assert info.clone_url.endswith("auto-commit-profile.git")


def test_openai_path_accepts_valid_json_and_uses_modern_token_limit(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("LLM_API_KEY", "test-key")
    cfg = make_cfg(tmp_path, llm=LLMConfig(provider="openai", model="test-model", fallback_to_templates=False))
    ai = AIGenerator(cfg.llm, cfg.content)
    payload = json.dumps({
        "content_type": "journal",
        "title": "A small note on naming",
        "commit_message": "docs: add note on naming",
        "body": "A clear name tells the next reader what a value means. This note is intentionally short and specific so it is easy to scan later.",
        "code": "",
        "language": "",
    })

    class FakeCompletions:
        def create(self, **kwargs):
            assert kwargs["model"] == "test-model"
            assert "max_completion_tokens" in kwargs
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=payload))])

    class FakeClient:
        chat = SimpleNamespace(completions=FakeCompletions())

    ai._client = FakeClient()
    content = ai.generate("journal", "2026-12-24")
    assert content.source == "llm"
    assert content.commit_message == "docs: add note on naming"


def test_git_commit_refuses_a_secret_in_the_staged_diff(tmp_path):
    from src.utils import SecretDetectedError

    remote = make_remote(tmp_path)
    cache = tmp_path / "cache"
    ws = GitWorkspace(cache, str(remote), "main", "Test User", "test@example.com", fresh_cache=True)
    ws.ensure()
    (ws.path / "leak.txt").write_text("token = ghp_" + "a" * 36 + "\n", encoding="utf-8")
    with pytest.raises(SecretDetectedError):
        ws.commit(["leak.txt"], "chore: add a test file", datetime(2027, 2, 10, 10, 0, tzinfo=TZ))
