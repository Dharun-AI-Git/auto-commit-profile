# AI Auto-Committer

A small Python bot that makes **1-5 realistic commits a day** to a standalone GitHub repository, so your contribution graph stays active while your laptop is off. It runs on GitHub Actions, asks an LLM for a short note and a Conventional Commit message, writes the note to a file, commits it with a randomized timestamp inside your chosen window, and pushes.

> **Ethical disclaimer — read this first.** A contribution graph is a vanity metric, not a measure of skill, effort, or output. This project deliberately creates synthetic notes and commits. It is intended for personal experiments, habit tracking, and learning how Git/GitHub automation works. Do not use it to misrepresent work to employers, clients, or anyone else, and do not present the generated notes as your own original work. Some organisations have policies about contribution metrics and automated activity; follow yours. If you make the repository public, say plainly that it is automated. You are responsible for how you use it.

The bot is not affiliated with GitHub, OpenAI, Anthropic, or Google.

---

## What it does

- **Daily plan:** A private seed + the date chooses 1-5 commits per day and unique minute slots inside a same-day window (default 09:00-18:00, Asia/Kolkata).
- **GitHub Actions schedule:** A workflow runs every 3 hours, adds a small random jitter, and commits any slots that are due. The state is stored in `data/state.json` inside the repository, so every run agrees on the plan.
- **AI content:** OpenAI, Anthropic, or Gemini writes a short note and a commit message. Supported note types: daily journal, learning note, code snippet, short fact, paraphrased reading note, and optional weather snapshot. A local template fallback keeps the bot working if the LLM is unavailable.
- **Smart behaviour:** optional weekend skipping, small delays between commits, no minute reused, backfill for previous days, weekly summary, and a streak guard that backfills a gap in this repository's own history.
- **Safety:** secret scanning before every commit, validation of every LLM field, exponential backoff for GitHub/LLM/push failures, rotating log file, dry-run mode, and optional Slack/Discord/email notifications.
- **Local option:** run the same planner as a daemon with APScheduler if you want commits to be pushed at the actual slot time. GitHub Actions is the recommended mode because it runs without your laptop.

### How commit timing really works

GitHub's contribution graph uses the **author date** in the commit, not the time the push arrived. The bot sets both the author date and committer date to the planned slot, so the history and graph line up. GitHub Actions runs on a fixed cron with up to 2 minutes of jitter and may delay a job during busy periods; the push can therefore happen at the next workflow run, while the commit timestamp is the randomized slot. If you need the push itself to happen at the exact slot, use `python -m src.main --schedule` on a machine that stays on.

See GitHub's own rules for what counts: [Profile contributions reference](https://docs.github.com/en/account-and-profile/reference/profile-contributions-reference) and [Troubleshooting missing contributions](https://docs.github.com/en/account-and-profile/how-tos/contribution-settings/troubleshooting-missing-contributions). In short: the author email must be linked to your GitHub account, the commit must be on the repository's default branch (or `gh-pages`), and the repository must be standalone, not a fork. Private contributions only show if you enable that on your profile.

---

## 5-minute setup

You need a GitHub account and an LLM API key. The commands below assume the repository is called `auto-commit-profile`; use any name you like.

### 1. Create a standalone repository

Create a new repository on GitHub, for example `auto-commit-profile`. Initialise it with a README so it is not empty. **Do not fork another repository** — commits made in a fork do not count toward your contribution graph.

### 2. Put the project files in the repository

Unzip the project, then push its contents to your new repository. If you created the repository with a README, clone it first so you do not have to force-push:

```bash
git clone https://github.com/<your-username>/auto-commit-profile.git
cd auto-commit-profile

# Unzip the delivered archive somewhere, then copy the project contents here.
# The archive has a top-level auto-committer/ folder.
unzip /path/to/auto-committer.zip -d /tmp/auto-committer-unpack
cp -R /tmp/auto-committer-unpack/auto-committer/. .

git add .
git commit -m "chore: bootstrap auto-committer"
git push
```

If you prefer a fresh repository with no README, initialise it locally, add the files, and push with `git push -u origin main`.

### 3. Create the GitHub token

Use a **fine-grained personal access token** limited to this one repository:

1. GitHub → **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. **Resource owner:** your account. **Repository access:** **Only select repositories** → `auto-commit-profile`.
3. **Repository permissions:** **Contents: Read and write**. **Metadata: Read-only** is added automatically and is required.
4. Set a sensible expiration (for example 90 days) and generate the token. Copy it once; GitHub will not show it again.

The bot needs Contents read/write to clone and push, and Metadata read to read repository information. It does not need Issues, Pull requests, Actions, or account-level permissions. GitHub's token documentation: [Managing your personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens).

> Use a personal token, not the built-in `GITHUB_TOKEN`. Commits made with the built-in token are attributed to the GitHub Actions bot and do not count as your contributions. The workflow is wired to `secrets.GH_TOKEN`.

### 4. Get an LLM API key and choose a model

Create a key with one of these providers:

- **OpenAI:** <https://platform.openai.com/api-keys>
- **Anthropic:** <https://console.anthropic.com/settings/keys>
- **Google Gemini:** <https://aistudio.google.com/app/apikey>

Copy a **current model ID** from that provider's documentation. Model names change and older names are retired, so this project deliberately does not hard-code a default. Put the provider and model in repository **Variables** (or in `config.yaml`):

| Provider | `LLM_PROVIDER` | `LLM_MODEL` |
| --- | --- | --- |
| OpenAI | `openai` | a current model ID from OpenAI's docs |
| Anthropic | `anthropic` | a current model ID from Anthropic's docs |
| Gemini | `gemini` | a current model ID from Google's docs |

For Gemini the bot uses Google's OpenAI-compatible endpoint, so no extra SDK is needed. If you use an OpenAI-compatible proxy or gateway, set `LLM_BASE_URL` as a repository variable or in `.env`.

### 5. Add repository secrets and variables

In the repository: **Settings → Secrets and variables → Actions**.

**Secrets** (encrypted):

| Name | Value |
| --- | --- |
| `GH_TOKEN` | the fine-grained token from step 3 |
| `LLM_API_KEY` | the API key from step 4 |
| `NOTIFY_WEBHOOK` | optional Slack or Discord webhook URL |
| `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, `NOTIFY_EMAIL_FROM`, `NOTIFY_EMAIL_TO` | optional email notifications |

**Variables** (not secret):

| Name | Value |
| --- | --- |
| `LLM_PROVIDER` | `openai`, `anthropic`, or `gemini` |
| `LLM_MODEL` | the current model ID |
| `LLM_BASE_URL` | optional OpenAI-compatible base URL |
| `AUTOCOMMIT_SEED` | any private random string; makes the daily plan unpredictable |
| `MAX_JITTER_SECONDS` | optional, default `120` |
| `SMTP_PORT` | optional, default `587` |

`GH_TOKEN` and `LLM_API_KEY` are the only required secrets.

### 6. Adjust `config.yaml`

At minimum, set your timezone and window. The default is `Asia/Kolkata`, 09:00-18:00, Monday-Friday, 1-5 commits per day. Change `seed` to something private and stable. Commit and push the change.

### 7. Enable and test the workflow

1. Open the repository's **Actions** tab. If GitHub asks, enable workflows.
2. Select **AI Auto-Committer** → **Run workflow**.
3. Leave `commits` at `0`, `backfill_days` at `0`, and tick `dry_run`. Run it. The log should show a `DRY RUN` summary with commit messages and file paths, and no new commits.
4. Run it again with `dry_run` unticked and `commits` set to `1` (or `0` to use today's plan). Check the repository's commit history and `data/state.json`.
5. Let the schedule take over. The workflow runs every 3 hours at minute 17, with a random 0-120 second sleep first.

The workflow file is [`.github/workflows/auto-commit.yml`](.github/workflows/auto-commit.yml). Its manual inputs are:

| Input | Meaning |
| --- | --- |
| `commits` | `0` = use today's randomized plan; `1-5` = force that many commits now (in addition to any requested backfill) |
| `backfill_days` | fill gaps in the previous N complete days (`0-30`) |
| `dry_run` | generate and print content, but do not write files, commit, or push |

---

## How to get your own copy (do not fork)

A GitHub **fork** is a separate repository whose commits do not count toward your contribution graph. To deploy this for yourself:

- Download the archive and push its contents to a **new standalone repository** (the steps above), or
- Use GitHub's **Use this template** if you have made a template repository from this project, which also creates a standalone repository.

If the bot detects that its target is a fork, it logs a warning. Move the files to a non-fork repository instead of trying to make the fork count.

---

## Configuration reference

All settings live in `config.yaml`. Environment variables override the matching values, which is how GitHub Actions supplies secrets and deployment-specific settings. Empty environment variables are ignored, so an unset Actions variable does not erase a value in the file.

### `github`

| Key | Default | Notes |
| --- | --- | --- |
| `repository` | empty | `owner/repo`. In Actions, empty falls back to `GITHUB_REPOSITORY`. |
| `token_env` | `GH_TOKEN` | Name of the environment variable holding the PAT. |
| `base_branch` | empty | Empty uses the repository's default branch. |
| `local_path` | `.auto-committer-repo` | Local-only working clone. The bot owns and resets this folder. |
| `author_name` | empty | Empty uses your GitHub name. |
| `author_email` | empty | Empty uses `ID+login@users.noreply.github.com`. To count, the email must be linked to your GitHub account. |
| `remote_url` | empty | Optional override, useful for a local bare repository in tests. |
| `api_url` | empty | Optional GitHub Enterprise API URL. |

### `schedule`

| Key | Default | Notes |
| --- | --- | --- |
| `timezone` | `Asia/Kolkata` | IANA timezone. Keep the workflow cron `timezone` in sync. |
| `window_start`, `window_end` | `09:00`, `18:00` | Same-day window. Slots are unique minutes inside it. |
| `commits_per_day_min`, `commits_per_day_max` | `1`, `5` | The daily target is chosen from this range. `0` is allowed for a pause. |
| `skip_weekends` | `true` | Weekend days get zero planned commits. |
| `weekend_days` | `["sat", "sun"]` | Short weekday names. |
| `min_delay_seconds`, `max_delay_seconds` | `2`, `12` | Pause between commits in one run. |
| `seed` | `change-this-seed` | Change it. It makes the daily plan stable across runs but unpredictable to others. |
| `grace_hours_after_midnight` | `6` | If a run lands after midnight, finish yesterday's pending slots. |

### `backfill`

| Key | Default | Notes |
| --- | --- | --- |
| `max_days` | `30` | Hard cap for `--backfill` / the workflow input. |
| `max_commits_per_run` | `200` | Safety cap for one run. Run again to continue. |
| `delay_seconds` | `0.5` | Pause between backfilled commits. |

### `streak_protection`

| Key | Default | Notes |
| --- | --- | --- |
| `enabled` | `true` | If the previous scheduled day has zero commits but the day before had commits, backfill the gap up to its planned target. |
| `lookback_days` | `3` | Maximum number of consecutive scheduled gap days to repair. |

This only sees commits in **this repository**. It does not query your whole contribution graph or other repositories.

### `weekly_summary`

| Key | Default | Notes |
| --- | --- | --- |
| `enabled` | `true` | The first commit on the chosen weekday becomes a weekly review. |
| `weekday` | `fri` | Must not be a skipped weekend day. If `skip_weekends` is true, use `mon`-`fri`; otherwise set `skip_weekends: false` and use `sun` if you prefer. |

### `llm`

| Key | Default | Notes |
| --- | --- | --- |
| `provider` | `openai` | `openai`, `anthropic`, `gemini`, or `none`. `none` uses only the built-in templates. |
| `model` | empty | **Required** unless `provider` is `none`. Copy a current model ID. |
| `api_key_env` | `LLM_API_KEY` | Environment variable holding the key. |
| `base_url` | empty | Optional OpenAI-compatible endpoint or Anthropic proxy. |
| `temperature` | `0.9` | Anthropic values are clamped to 1.0. |
| `max_output_tokens` | `1200` | Keep this modest to control cost. |
| `timeout_seconds` | `60` | Per-request timeout. |
| `max_retries` | `4` | Retries for rate limits, timeouts, and 5xx responses. |
| `fallback_to_templates` | `true` | Use a local template when the LLM fails or returns invalid output. Errors are still logged and notified. |

### `content`

| Key | Default | Notes |
| --- | --- | --- |
| `types` | `["journal", "learning", "snippet", "fact"]` | Add `book_excerpt` and/or `weather`. The bot avoids repeating the last two types when it can. |
| `weather.enabled` | `false` | Fetches current conditions from Open-Meteo (no key). |
| `weather.latitude`, `weather.longitude` | empty | Required when weather is enabled. |
| `weather.location_name` | empty | Display name. |
| `weather.timeout_seconds` | `10` | Request timeout. |

Weather is a **current** snapshot. It is never used for backfilled historical dates; those fall back to another content type.

### `logging` and `notifications`

| Key | Default | Notes |
| --- | --- | --- |
| `logging.level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`. |
| `logging.file` | `logs/commits.log` | Rotating log file. `logs/` is gitignored. |
| `logging.max_bytes`, `backup_count` | `1048576`, `3` | Rotation policy. |
| `notifications.webhook_url_env` | `NOTIFY_WEBHOOK` | Slack/Discord/generic webhook environment variable. |
| `notifications.notify_on_success`, `notify_on_error` | `false`, `true` | Choose when to notify. |
| `notifications.email_enabled` | `false` | Enables SMTP email. |
| `notifications.smtp_*` | see `config.yaml` | Names of the SMTP environment variables. |

---

## Content types and where files go

| Type | What it writes | Location |
| --- | --- | --- |
| `journal` | Appends a dated section; never overwrites earlier entries | `data/journal.md` |
| `learning` | A short note with practical takeaways | `content/learning/YYYY-MM-DD-<slug>.md` |
| `snippet` | Explanation plus a fenced code block | `content/snippets/YYYY-MM-DD-<slug>.md` |
| `fact` | A short, modest, widely documented fact | `content/facts/YYYY-MM-DD-<slug>.md` |
| `book_excerpt` | A clearly labelled paraphrase/reading note, not a fabricated quotation | `content/book-notes/YYYY-MM-DD-<slug>.md` |
| `weather` | Current conditions and a data table from Open-Meteo | `content/weather/YYYY-MM-DD-<slug>.md` |
| `weekly_summary` | Review plus factual activity counts for the previous 7 days | `content/weekly/YYYY-MM-DD-<slug>.md` |

If a generated filename already exists, the bot adds `-2`, `-3`, and so on. The only files it overwrites are its own state file and the rotating log. Existing repository files are never truncated.

---

## Local usage

Requires Python 3.11 or newer (3.12 is used in Actions).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env: GH_TOKEN, LLM_API_KEY, LLM_PROVIDER, LLM_MODEL, GITHUB_REPOSITORY
```

### Preview

```bash
python -m src.main --dry-run
```

Dry-run generates content and prints the planned commit messages and paths. It does not write files, commit, push, or update state. If no token is available, a dry-run can use an existing local clone supplied through `REPO_DIR` or `github.local_path`.

### Make commits now

```bash
python -m src.main --commits 3          # force 3 commits now
python -m src.main --backfill 7         # previous 7 complete days, then today's plan
python -m src.main --commits 1 --backfill 7
```

`--backfill N` covers the previous N complete days (yesterday backwards). Today is handled by the normal plan unless `--commits N` is given. `--commits N` uses free minutes in or near the configured window and never reuses a minute.

### Run as a local scheduler

```bash
python -m src.main --schedule
```

APScheduler checks every 5 minutes and commits any slot that is due. This pushes at the actual slot time, but only while the machine is on. Stop it with Ctrl+C. For an always-on setup without a laptop, use GitHub Actions.

### Other flags

```bash
python -m src.main --help
python -m src.main --version
python -m src.main --config /path/to/config.yaml --verbose
```

---

## GitHub Actions details

The workflow is deliberately simple:

- Cron: `17 */3 * * *` in the `Asia/Kolkata` timezone. Change the cron and the `timezone` line together if you change `schedule.timezone`.
- Jitter: scheduled runs sleep a random 0-120 seconds before doing anything, which spreads runs out. Set the `MAX_JITTER_SECONDS` variable to change the cap.
- Manual trigger: `workflow_dispatch` with `commits`, `backfill_days`, and `dry_run`.
- Concurrency: one run at a time per ref, so two jobs cannot race to update the state.
- Checkout: full history (`fetch-depth: 0`) is fetched so the planner can see previous commit minutes, and credentials are not persisted by the checkout action; the bot supplies the PAT through an askpass helper at push time.
- Secrets: `GH_TOKEN` and `LLM_API_KEY` come from repository secrets. They are never written to `config.yaml`, logs, or commit content.

GitHub's schedule event can be delayed during busy periods and may drop a queued job under heavy load. The planner is idempotent: a missed run is caught by a later run, by the post-midnight grace period, or by streak protection. Scheduled workflows in public repositories are disabled after 60 days without repository activity; the bot's own commits normally keep the repository active. See [Events that trigger workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows) and [Disabling and enabling a workflow](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows).

---

## Cost estimate

### LLM API

The bot makes one LLM request per commit (plus a small weekly review request). A typical request is roughly 1,000-1,500 input tokens (system prompt + context) and 300-600 output tokens.

Using an **illustrative** small-model price of $0.15 per million input tokens and $0.60 per million output tokens:

| Scenario | Calls/month | Input tokens | Output tokens | Approx. cost |
| --- | ---: | ---: | ---: | ---: |
| 1 commit/day | 30 | 45,000 | 15,000 | **$0.02** |
| 3 commits/day | 90 | 135,000 | 45,000 | **$0.05** |
| 5 commits/day | 150 | 225,000 | 75,000 | **$0.08** |

That is well under $1/month at those prices. Larger or reasoning models can cost several times more per token; check your provider's current price page and set `max_output_tokens` modestly. A backfill of 30 days x 5 commits is 150 requests in one run; at the same assumptions that is still under $0.10, but provider rate limits may slow it down. The template fallback costs nothing.

Prices and model availability change; the figures above are an estimate, not a quote. See the provider's pricing page before choosing a model.

### GitHub Actions

Standard GitHub-hosted runners are free for public repositories. For private repositories, GitHub's billing docs currently include a monthly compute allowance (for example, $12 on GitHub Free) and bill Linux 2-core runners at about $0.006/minute. Eight runs a day, each roughly 1 minute of work plus up to 2 minutes of jitter, is roughly 480 minutes/month, or about $2.88 at that rate — inside the included allowance. Backfills and retries add time. Check [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions) for your plan.

If you want to reduce usage, lower the cron frequency or set `MAX_JITTER_SECONDS` to `0`.

### Rate limits

- **GitHub REST API:** a fine-grained PAT gets 5,000 requests/hour. A normal run makes a handful of requests (repository metadata, user identity, a few pushes). The wrapper retries rate limits, 429/5xx responses, and timeouts with exponential backoff and jitter, honouring `Retry-After` or a rate-limit reset when the error exposes one.
- **LLM provider:** retries follow the same backoff policy, up to `llm.max_retries`. After that, the run falls back to a local template when `fallback_to_templates` is true; otherwise it fails and notifies you.
- **Git push:** retries with backoff. A rejected non-fast-forward push triggers `git pull --rebase` and one more push attempt. Authentication and permission failures are not retried.
- **Secrets:** the scanner checks generated content, the commit message, and the staged diff for GitHub tokens, OpenAI/Anthropic/Google keys, AWS keys, private keys, Slack/Discord webhooks, and generic long secret assignments. A match aborts the commit.

---

## Safety and quality notes

- **LLM output is untrusted.** The bot requires exact JSON, a Conventional Commit message, length limits, the requested content type, and no secret-like strings. Invalid output triggers the template fallback or an error, depending on `fallback_to_templates`.
- **No secrets in git.** `.env` is gitignored. `config.yaml` contains environment-variable names, not values. Logs redact the token, and the token is passed to git through a temporary `GIT_ASKPASS` helper rather than embedded in a remote URL.
- **State is inside the repository.** Every commit includes `data/state.json`, so the plan survives ephemeral Actions runners. On a new run the bot also reads the last 120 days of commit author dates from `git log`; that is how it avoids reusing a minute even if the state file is stale or missing.
- **No overwrite.** Journal entries append. Other content files get a numeric suffix if the name is taken. The state file and log are the only intentional rewrites.
- **Backfilled commits are backdated.** That is the point of backfill, but it means the commit date is not the push time. GitHub's graph uses the author date, so the squares land on the intended days. Do not use backfill to claim work you did not do.
- **AI can be wrong.** Facts, snippets, and paraphrases are generated text. Review them before relying on them or sharing them. Weather data comes from Open-Meteo and is only fetched for the current day.
- **Generated content is synthetic.** The repository is a personal sandbox. If you publish it, label it as automated.

---

## Project structure

```text
auto-committer/
├── .github/workflows/auto-commit.yml   # cron + workflow_dispatch
├── src/
│   ├── __init__.py
│   ├── main.py                         # CLI, logging, notifications, local scheduler
│   ├── committer.py                    # git workspace, GitHub API, planner, commit rendering
│   ├── ai_generator.py                 # LLM providers, validation, templates, weather
│   ├── config.py                       # dataclasses, YAML loading, validation
│   └── utils.py                        # state store, retries, secret scanner, notifications
├── tests/
│   └── test_auto_committer.py          # offline tests with a local bare git remote
├── data/
│   ├── journal.md                      # append-only journal
│   └── state.json                      # daily plans, done entries, recent messages
├── .env.example
├── .gitignore
├── requirements.txt
├── config.yaml
└── README.md
```

The bot creates `content/` folders as needed. `logs/` is created at runtime and ignored by git.

---

## Testing

The test suite uses a local bare git repository and the template generator, so it needs no GitHub token, no LLM key, and no network:

```bash
pip install -r requirements.txt
pytest -q
```

The tests cover plan idempotence, unique minutes, backfill, dry-run, append-only journal, forced commits, weekly summary, streak protection, weekend skipping, config validation, secret scanning, retry backoff, LLM fallback, and the workflow inputs.

---

## Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| `llm.model is required` | Set `LLM_MODEL` as a repository variable or in `config.yaml`. Copy a current model ID from your provider. |
| `GH_TOKEN is not set` | Add the `GH_TOKEN` secret. Locally, export it or put it in `.env`. |
| `Could not open GitHub repository` | Check `github.repository`, the token's repository access, and Contents read/write permission. |
| Commits appear but the graph is not green | The author email is not linked to your GitHub account, the commit is on a non-default branch, the repository is a fork, or private contributions are hidden. Check the commit's `.patch` view and GitHub's troubleshooting page. |
| Workflow ran but made no commits | It may be outside the window, the day may be skipped, the daily target may already be met, or the run may be a dry-run. Check `logs/commits.log` and the run summary. |
| `Working tree is dirty` | You pointed `local_path` at a checkout with uncommitted work. Use the dedicated cache, or commit/stash your changes. In Actions this normally means a previous step modified tracked files. |
| Weekly summary never appears | The chosen weekday is skipped by `skip_weekends`, or that day's plan was already filled before the weekly check. Use a weekday (default Friday) or disable weekend skipping. |
| Push rejected (non-fast-forward) | Another process pushed to the same branch. The bot tries a rebase and one more push. Keep the workflow concurrency setting and avoid pushing manually at the same moment. |
| Actions scheduled workflow stopped | In a public repository GitHub disables schedules after 60 days without repository activity. Re-enable it from the Actions tab. |
| LLM errors but commits still happen | `fallback_to_templates` is on. Check the log for the provider error, then fix the key, model, quota, or provider status. |

---

## Design choices and limits

- The daily target and slots are **deterministic per date and seed**, not re-rolled on every run. That is what makes multiple Actions runs agree without a central server. Changing `seed` changes future plans but not already-created days in `data/state.json`.
- A day with `commits_per_day_min: 0` can legitimately have no commits. Streak protection treats a scheduled day with a zero target as skipped.
- The streak guard only repairs a gap immediately before today when the scheduled day before the gap had commits. It is not a full contribution-graph audit.
- The planner reads at most 120 days of `git log` history. Backfill is capped at `backfill.max_days` (30 by default) and `max_commits_per_run` (200 by default).
- Weather is current-only and optional. Book excerpts are deliberately paraphrases/reading notes unless the model can cite a public-domain source; review anything that names a real work.
- The project does not create repositories, manage branch protection, sign commits, or query your global contribution graph. It only commits and pushes to one configured repository.

If you want to stop the bot, disable the workflow in the Actions tab (or delete the cron trigger) and remove the secrets. Existing commits and state remain in the repository.
