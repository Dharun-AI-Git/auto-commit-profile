# Journal

This file is append-only. The auto-committer adds a short dated section for
each journal entry and never rewrites earlier entries.

<!-- entries are appended below this line -->

## 2026-12-25 — Daily note for Fri 25 Dec 2026

_2026-12-25 · 12:05 Asia/Kolkata_

## Fri 25 Dec 2026

**Today's focus:** keep the change small enough to review in one sitting.

A short note is enough. I wrote down what I touched, what surprised me, and what I want to try next. The aim is not a polished essay; it is a breadcrumb for future me.

- What changed: a small, reversible step.
- What I noticed: the details are easier to recall when the note is specific.
- Next: turn the open question into a tiny experiment.

## 2026-12-26 — Cleaning up stale local branches and git housekeeping

_2026-12-26 · 17:08 Asia/Kolkata_

Taking advantage of a quiet day after the holidays to do some end-of-year digital housekeeping. My local workspace had accumulated dozens of old Git branches across several personal projects, making `git branch` output noisy and confusing.

I reviewed my usual workflow and realized I was still manually running `git branch -d` on every feature branch after PR merges. To streamline this, I set up a small shell alias to prune local branches whose upstream remotes have already been deleted post-merge. Running a fetch with prune (`git fetch -p`) first ensures the status tracking stays accurate.

It felt good to reclaim a clean terminal state. Combined with a quick audit of my shell configuration to remove abandoned aliases, today was a helpful reminder that small maintenance routines pay off by reducing cognitive friction when jumping back into deep work.

## 2026-12-29 — Daily note for Tue 29 Dec 2026

_2026-12-29 · 09:30 Asia/Kolkata_

## Tue 29 Dec 2026

**Today's focus:** read the error message twice before editing code.

A short note is enough. I wrote down what I touched, what surprised me, and what I want to try next. The aim is not a polished essay; it is a breadcrumb for future me.

- What changed: a small, reversible step.
- What I noticed: the details are easier to recall when the note is specific.
- Next: turn the open question into a tiny experiment.

## 2026-12-31 — Daily note for Thu 31 Dec 2026

_2026-12-31 · 10:31 Asia/Kolkata_

## Thu 31 Dec 2026

**Today's focus:** leave the next step clearer than I found it.

A short note is enough. I wrote down what I touched, what surprised me, and what I want to try next. The aim is not a polished essay; it is a breadcrumb for future me.

- What changed: a small, reversible step.
- What I noticed: the details are easier to recall when the note is specific.
- Next: turn the open question into a tiny experiment.

## 2026-12-31 — Daily note for Thu 31 Dec 2026

_2026-12-31 · 16:48 Asia/Kolkata_

## Thu 31 Dec 2026

**Today's focus:** keep the change small enough to review in one sitting.

A short note is enough. I wrote down what I touched, what surprised me, and what I want to try next. The aim is not a polished essay; it is a breadcrumb for future me.

- What changed: a small, reversible step.
- What I noticed: the details are easier to recall when the note is specific.
- Next: turn the open question into a tiny experiment.

## 2027-01-01 — Starting the year with a dotfiles and workspace audit

_2027-01-01 · 16:41 Asia/Kolkata_

Starting the first day of the year by auditing my local development setup and cleaning out built-up configuration drift. Over the last twelve months, my shell aliases and environment variables accumulated several single-use hacks that I never went back to clear out.

I spent an hour streamlining my shell configuration, removing deprecated tooling paths, and updating local environment templates. I also pruned local Git branches across my active projects, deleting dozens of merged feature branches that were still lingering locally.

Moving forward, I want to keep my project directory flatter and ensure every new side project uses a minimal devcontainer config from day one. Keeping dependencies isolated inside containers prevents cluttering the host OS with mismatched runtime versions. Tomorrow, I will review my automated backup scripts for these markdown notes to verify off-site synchronization is running smoothly.
