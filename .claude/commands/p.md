---
description: Push committed work to origin (no commit)
allowed-tools: Bash(git status:*), Bash(git log:*), Bash(git push:*), Bash(git branch:*), Bash(git rev-parse:*), Bash(git remote:*)
---

Push the current branch to `origin`. Do not commit anything. The user typing `/p` is the approval to push.

1. Run `git status -sb`. If the branch is not ahead of `origin`, say there is nothing to push and stop. If there are uncommitted changes, mention them briefly (they will not be pushed; `/c` commits them).
2. Push with `git push origin <branch>`, or `git push -u origin <branch>` if the branch has no upstream yet. Never force-push. If the push is rejected (the remote has new commits), stop and report it. Do not rebase or merge on your own.
3. Report back in one line: the pushed range (from the push output) and the commits pushed (`git log --oneline` of that range).
