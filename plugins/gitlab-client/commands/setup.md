---
description: Configure gitlab-client — record the GitLab URL and the command that prints your access token in ~/.claude/gitlab-client.local.md, optionally pin a project path for this repo, and add the project file to .gitignore. Never runs your token command and never contacts GitLab.
allowed-tools: Bash(python3 --version), Bash(test -f *), Bash(grep *), Bash(git remote get-url *), Bash(git rev-parse --show-toplevel), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/gitlab-client/src/gitlab_client/find_settings.py" gitlab-client), Read, Glob, Write, Edit, AskUserQuestion
---

Read and follow `${CLAUDE_PLUGIN_ROOT}/skills/gitlab-client-setup/SKILL.md`. Resolve `<plugin-root>` there to `${CLAUDE_PLUGIN_ROOT}`.
