---
description: Commit all changes (no push)
argument-hint: "[optional commit message]"
allowed-tools: Bash(git status:*), Bash(git diff:*), Bash(git log:*), Bash(git add:*), Bash(git commit:*), Bash(git branch:*), Bash(git rev-parse:*)
---

Commit everything locally. Do not push. The user typing `/c` is the approval to commit.

1. Run `git status --porcelain` and `git diff --stat HEAD` (just `git status` if there are no commits yet). If nothing has changed, say so and stop.
2. Check what would be committed. Do not commit secrets or generated output: `.env`, credentials, `.claude/settings.local.json`, `dist/`, `build/`, `.venv/`, `*.ser`, `captures/`. If any of those are not ignored, add them to `.gitignore` instead of committing them, and mention it.
3. Stage with `git add -A`, then `git add --chmod=+x scripts/*.sh` so the scripts stay executable on Linux.
4. Commit message: if the user gave one, use it: `$ARGUMENTS`. Otherwise write one from the diff: a short summary line (imperative mood, at most 72 characters), a blank line, then a few bullet points if the change is large. Add the attribution trailer from the current instructions.
5. Report back in one line: the commit hash and its summary line, and how many commits the branch is now ahead of `origin` (from `git status -sb`).
