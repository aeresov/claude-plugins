---
description: Diagnose the gitlab-client setup — python3, settings files, token_cmd resolves, instance reachable and its version, token scopes and expiry, project resolves from the git remote, .gitignore — and report what is missing. Runs your token_cmd (inside gl) and makes three read-only API calls.
allowed-tools: Bash(python3 --version), Bash(test -f *), Bash(test -n *), Bash(grep *), Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/gitlab-client/src/gitlab_client/find_settings.py" gitlab-client), Read, Glob
---

Read and follow `${CLAUDE_PLUGIN_ROOT}/skills/gitlab-client-doctor/SKILL.md`. Resolve `<plugin-root>` there to `${CLAUDE_PLUGIN_ROOT}`.
