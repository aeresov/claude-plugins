# Maintainer guide

Shared repository guidance for Claude Code and Codex. Read a plugin's `CLAUDE.md` before changing files inside it.

## What this repo is

A personal repository with Claude Code and Codex plugin **marketplaces**. The repo root holds `.claude-plugin/marketplace.json` for Claude and `.agents/plugins/marketplace.json` for Codex. Every plugin is self-contained under `plugins/<name>/`. Every plugin has a Claude `.claude-plugin/plugin.json` and a portable root `plugin.json` for Codex, sharing `skills/`, references, helpers and servers. **Read `plugins/<name>/CLAUDE.md` before working inside that plugin.**

Plugins:
- [`openvpn-on-demand`](plugins/openvpn-on-demand/CLAUDE.md) — Provides MCP tools to bring an OpenVPN tunnel up/down on demand (openvpn3-linux, or OpenVPN 2 on hosts without it).
- [`mysql-client`](plugins/mysql-client/CLAUDE.md) — Read-only-first use of the `mysql` CLI for MySQL/MariaDB investigation, plus a `mysql-investigator` subagent.
- [`pytest-httpchain`](plugins/pytest-httpchain/CLAUDE.md) — Author and validate pytest-httpchain JSON HTTP-API test scenarios; ships the authoring skill, an `httpchain-author` subagent, and `/setup` + `/doctor`.
- [`gitlab-client`](plugins/gitlab-client/CLAUDE.md) — Drive a self-managed GitLab 15.x (repos, merge requests, CI/CD) through a bundled REST client; allow-listed writes, a `pipeline-debugger` subagent, `/setup` + `/doctor`.

## Adding / changing a plugin

For every plugin, update both manifests and both catalogs together. `name`, `description` and `version` must agree; the portable manifest also carries the license. Python project versions track their plugin, with lockfiles refreshed after a bump. `scripts/check-version-sync.sh` enforces those identities, onboarding/reference paths and the parity of MCP launch files.

**A change that reaches users needs a new version**, or installed copies never get it. `scripts/check-version-bump.py` compares with `main` and names what changed; tests, `CLAUDE.md` files and the development setup of the script projects don't count.

Shared setup/doctor instructions live in `skills/<plugin-name>-setup/SKILL.md` and `skills/<plugin-name>-doctor/SKILL.md`. Claude's `commands/*.md` are thin wrappers retaining Claude-specific permissions. Their `allowed-tools` skip the permission prompt, so grant exact commands. `scripts/check-marketplaces.py` refuses every wildcard except after `test -f`/`-d`/`-n`/`-x`, `grep`, `git remote get-url` and the plugin's own scripts: `python3 -c *`, `sed -n *` and `sort *` each run or overwrite anything. An exact command must not load code from the project either (`python3 -I -c …`, not `python3 -c 'import …'`). Shared multi-step procedures live beside the main skill in `references/`; Claude's `agents/*.md` wrap them, and Codex delegates them when available or runs them inline. Keep host-specific model/tool names out of shared procedures.

Both clients deliberately reuse gitignored `.claude/*.local.md` settings. `mysql-client`, `openvpn-on-demand` and `gitlab-client` find theirs from subfolders and git worktrees with identical copies of `find_settings.py` (`scripts/tests/test_find_settings.py` compares them). The first two run the commands in it from the folder it belongs to; `gitlab-client` takes only a project from it. Resolve helper paths from the installed skill's location, never the current project's plugin clone or an assumed shell variable. Retain unique temporary-file paths explicitly across shell calls and clean up only the workflow's own files.

## Commands

No build step. The repo-wide gates (mirrored by `.github/workflows/validate.yml`, which runs on every branch and on PRs):

```bash
claude plugin validate .                  # validate marketplace.json
claude plugin validate plugins/<name>     # validate a plugin's plugin.json
scripts/check-version-sync.sh             # both catalogs/manifests + pyproject versions + package paths
scripts/check-version-bump.py             # every plugin changed since origin/main has a higher version
python3 -m unittest discover -s scripts/tests  # checker regressions
```

Every in-tree Python project (`pyproject.toml` with a sibling `tests/`) carries the **same `Makefile`**, so the per-project workflow is uniform:

```bash
make sync     # install the dev group
make test     # pytest -q
make tidyup   # ruff autofix + format
make check    # ruff + ruff format --check + ty + pytest — exactly what CI runs
make update   # uv lock --upgrade && uv sync
```

CI discovers those projects automatically, runs `uv sync --locked --group dev` and then **`make check` itself** in each — so the local gate and CI are the same command and cannot drift. A project with `tests/` but no `Makefile` fails the build. Two kinds of test skip on a developer's machine and must run in CI, where they fail if what they need is missing (`CI` is set): the ones that need a real Python 3.9, and those against the `pytest-httpchain` package (`HTTPCHAIN_TEST_PYTHON`, an interpreter that has it). A second job, `live-tunnel`, opens real VPN tunnels with both OpenVPN backends (`plugins/openvpn-on-demand/servers/openvpn/tests/test_live.py`). Plugin-specific commands (running a server, a live smoke test) live in that plugin's `CLAUDE.md`.

## Repo-wide conventions

**License: AGPL-3.0-only** for the whole repo — forced by `openvpn-on-demand` linking the AGPL `openvpn3` Python module (see its `CLAUDE.md` for the details). New Python/shell source files start with `# SPDX-License-Identifier: AGPL-3.0-only` after any shebang; `LICENSE` (repo root) must travel with redistributions.
