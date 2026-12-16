---
description: Commit all changes and push to origin
argument-hint: "[optional commit message]"
allowed-tools: Bash(git status:*), Bash(git diff:*), Bash(git log:*), Bash(git add:*), Bash(git commit:*), Bash(git push:*), Bash(git branch:*), Bash(git rev-parse:*), Bash(git remote:*)
---

Commit everything and push it. The user typing `/cp` is the approval to commit and push.

1. Run `git status --porcelain` and `git diff --stat HEAD` (just `git status` if there are no commits yet). If nothing has changed, say so and stop.
2. Check what would be committed. Do not commit secrets or generated output: `.env`, credentials, `.claude/settings.local.json`, `dist/`, `build/`, `.venv/`, `*.ser`, `captures/`. If any of those are not ignored, add them to `.gitignore` instead of committing them, and mention it.
3. Stage with `git add -A`, then `git add --chmod=+x scripts/*.sh` so the scripts stay executable on Linux.
4. Commit message: if the user gave one, use it: `$ARGUMENTS`. Otherwise write one from the diff: a short summary line (imperative mood, at most 72 characters), a blank line, then a few bullet points if the change is large. Add the attribution trailer from the current instructions.
5. Push the current branch to `origin`, using `git push -u origin <branch>` if the branch has no upstream yet. Never force-push. If the push is rejected (the remote has new commits), stop and report it. Do not rebase or merge on your own.
6. Report back in one or two lines: the commit hash, its summary line and where it was pushed.
