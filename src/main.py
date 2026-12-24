"""Command-line entry point for the AI auto-committer."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

from . import __version__
from .ai_generator import AIGenerator
from .committer import AutoCommitter, GitHubRemote, GitWorkspace, RemoteInfo
from .config import AppConfig, load_config, public_config
from .utils import (
    ConfigError,
    StateStore,
    local_now,
    send_email,
    send_webhook,
    setup_logging,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="auto-committer",
        description="AI-assisted daily commits for a personal GitHub repository.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", default=None, help="Path to config.yaml (default: ./config.yaml)")
    parser.add_argument("--dry-run", action="store_true", help="Generate and print a preview without committing or pushing")
    parser.add_argument("--backfill", type=int, default=0, metavar="DAYS", help="Fill gaps in the previous N complete days")
    parser.add_argument(
        "--commits",
        type=int,
        default=0,
        metavar="N",
        help="Force N commits now (1-5 typically); 0 uses today's randomized plan",
    )
    parser.add_argument("--schedule", action="store_true", help="Run as a local daemon, checking every 5 minutes")
    parser.add_argument("--verbose", action="store_true", help="Enable DEBUG logging")
    return parser


def _notify(cfg: AppConfig, title: str, text: str, *, success: bool, logger: logging.Logger) -> None:
    """Send optional webhook/email notifications.  Never raises."""
    n = cfg.notifications
    should_send = (success and n.notify_on_success) or ((not success) and n.notify_on_error)
    if not should_send:
        return

    webhook = (os.getenv(n.webhook_url_env) or "").strip()
    if webhook:
        send_webhook(webhook, title, text)

    if n.email_enabled:
        host = (os.getenv(n.smtp_host_env) or "").strip()
        sender = (os.getenv(n.email_from_env) or "").strip()
        recipient = (os.getenv(n.email_to_env) or "").strip()
        if host and sender and recipient:
            try:
                port = int(os.getenv("SMTP_PORT") or n.smtp_port)
            except ValueError:
                port = n.smtp_port
            send_email(
                host=host,
                port=port,
                username=(os.getenv(n.smtp_user_env) or "").strip(),
                password=os.getenv(n.smtp_password_env) or "",
                sender=sender,
                recipient=recipient,
                subject=title,
                body=text,
            )
        else:
            logger.warning("Email notifications are enabled but SMTP host/from/to are not all set")


def _resolve_remote(cfg: AppConfig, args: argparse.Namespace, logger: logging.Logger) -> RemoteInfo:
    token = (os.getenv(cfg.github.token_env) or "").strip()
    repo = cfg.github.repository.strip()
    if token and repo:
        return GitHubRemote(cfg, token, logger).info()

    if not args.dry_run:
        if not repo:
            raise ConfigError("Set github.repository (owner/repo) in config.yaml or GITHUB_REPOSITORY in the environment.")
        raise ConfigError(
            f"Environment variable {cfg.github.token_env} is not set. "
            "Add the GH_TOKEN secret in GitHub Actions or export it locally."
        )

    # Dry-run without a token is allowed when a local checkout is supplied.
    branch = cfg.github.base_branch or "main"
    name = cfg.github.author_name or "Auto Committer"
    email = cfg.github.author_email or "auto-committer@users.noreply.github.com"
    clone_url = cfg.github.remote_url or (f"https://github.com/{repo}.git" if repo else "")
    return RemoteInfo(
        repository=repo or "(local dry-run)",
        default_branch=branch,
        clone_url=clone_url,
        author_name=name,
        author_email=email,
    )


def execute(args: argparse.Namespace, cfg: AppConfig, logger: logging.Logger) -> dict[str, Any]:
    """Perform one planning/commit cycle and return a summary."""
    info = _resolve_remote(cfg, args, logger)
    logger.info("Target repository: %s (branch %s)", info.repository, info.default_branch)
    logger.info("Effective config: %s", json.dumps(public_config(cfg), ensure_ascii=False, default=str))

    repo_dir = Path(os.getenv("REPO_DIR") or cfg.github.local_path)
    if not repo_dir.is_absolute():
        repo_dir = cfg.project_root / repo_dir
    # A path supplied through REPO_DIR is an existing checkout owned by the
    # caller (actions/checkout).  The default local path is the bot's cache.
    fresh_cache = not bool(os.getenv("REPO_DIR"))

    workspace = GitWorkspace(
        repo_dir,
        info.clone_url,
        info.default_branch,
        info.author_name,
        info.author_email,
        token=(os.getenv(cfg.github.token_env) or "").strip(),
        fresh_cache=fresh_cache,
        logger=logger,
    )
    workspace.ensure()

    state = StateStore(workspace.path / "data" / "state.json", cfg.schedule.timezone)
    state.load()
    ai = AIGenerator(cfg.llm, cfg.content, logger)
    committer = AutoCommitter(
        cfg,
        workspace,
        ai,
        state,
        dry_run=bool(args.dry_run),
        logger=logger,
    )
    summary = committer.run_cycle(backfill_days=int(args.backfill or 0), forced_commits=int(args.commits or 0))
    summary["repository"] = info.repository
    return summary


def _print_summary(summary: dict[str, Any]) -> None:
    if summary.get("dry_run"):
        preview = summary.get("preview", [])
        print(f"DRY RUN: {len(preview)} commit(s) would be created for {summary.get('repository')}.")
        for item in preview:
            print(f"  {item['date']} {item['time']}  {item['message']}  -> {item['path']} [{item['source']}]")
        return
    committed = summary.get("committed", [])
    print(f"Created {len(committed)} commit(s) in {summary.get('repository')}.")
    for item in committed:
        print(f"  {item['date']} {item['time']}  {item['hash'][:8]}  {item['message']}  -> {item['path']}")


def _one_run(args: argparse.Namespace, cfg: AppConfig, logger: logging.Logger) -> int:
    try:
        summary = execute(args, cfg, logger)
        _print_summary(summary)
        text = (
            f"Repository: {summary.get('repository')}\n"
            f"Date: {summary.get('date')}\n"
            f"Commits: {summary.get('commits', 0)}\n"
            f"Mode: {'dry-run' if summary.get('dry_run') else 'live'}"
        )
        _notify(cfg, "Auto-committer: run complete", text, success=True, logger=logger)
        return 0
    except Exception as exc:  # noqa: BLE001 - top-level boundary: log, notify, exit non-zero
        logger.exception("Run failed: %s", exc)
        _notify(cfg, "Auto-committer: run failed", f"{type(exc).__name__}: {exc}", success=False, logger=logger)
        return 1


def _schedule(args: argparse.Namespace, cfg: AppConfig, logger: logging.Logger) -> int:
    try:
        from apscheduler.schedulers.blocking import BlockingScheduler
    except ImportError as exc:  # pragma: no cover
        logger.error("APScheduler is not installed; run pip install -r requirements.txt")
        return 2

    scheduler = BlockingScheduler(timezone=cfg.schedule.timezone)

    def tick() -> None:
        _one_run(args, cfg, logger)

    scheduler.add_job(
        tick,
        "interval",
        minutes=5,
        max_instances=1,
        coalesce=True,
        next_run_time=local_now(cfg.schedule.timezone),
    )
    logger.info("Local scheduler started (checking every 5 minutes); press Ctrl+C to stop")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Local scheduler stopped")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # Local runs can keep secrets in .env; GitHub Actions supplies real env vars.
    load_dotenv(override=False)

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    log_file = Path(cfg.logging.file)
    if not log_file.is_absolute():
        log_file = cfg.project_root / log_file
    logger = setup_logging(
        log_file,
        level="DEBUG" if args.verbose else cfg.logging.level,
        max_bytes=cfg.logging.max_bytes,
        backup_count=cfg.logging.backup_count,
    )
    logger.info("auto-committer %s starting", __version__)

    if args.schedule:
        return _schedule(args, cfg, logger)
    return _one_run(args, cfg, logger)


if __name__ == "__main__":
    raise SystemExit(main())
