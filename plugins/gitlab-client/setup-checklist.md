# Setup checklist (shared reference)

Read by `gitlab-client-setup` and `gitlab-client-doctor`. Single source of truth for the 8 checks and their remediation text — `doctor` reports all of them, `setup` runs the static ones it owns (1, 2, 3, 8) and writes the settings files. Lives at the plugin root (not under `commands/`) so it isn't itself a slash command.

Checks 1–3 and 8 are static and read-only. Checks 4–7 are **live**: they run the user's `token_cmd` (inside `gl`) and call the GitLab API. `gl` is `<plugin-root>/scripts/gl`; run every check from the project (a subfolder or a git worktree will do; without git, only its top folder). None needs `sudo`. Statuses: `PASS`, `WARN` (works, but say why), `FAIL`, `SKIP` (a prerequisite failed), `n/a` (doesn't apply).

## Checks

### 1. `python3` ≥ 3.9 on PATH

- Run: `python3 --version`
- PASS if it prints 3.9 or newer.
- FAIL → "gitlab-client needs `python3` 3.9 or newer on PATH (it runs the bundled client with the system interpreter — no venv). Amazon Linux 2023 / Fedora / RHEL: `sudo dnf install python3`; Debian/Ubuntu: `sudo apt install python3`; macOS: `brew install python`."

### 2. User settings file present

- Run: `test -f ~/.claude/gitlab-client.local.md`
- PASS if it exists.
- **Env-only configuration:** if both `GITLAB_CLIENT_URL` and `GITLAB_CLIENT_TOKEN` are exported (`test -n "$GITLAB_CLIENT_URL" && test -n "$GITLAB_CLIENT_TOKEN"`), report checks 2 **and 3** as `n/a — configured via environment` and still run checks 4–7 (they only need `gl`, which reads the env).
- FAIL → "No `~/.claude/gitlab-client.local.md`. Run `gitlab-client-setup` — it records the GitLab URL and the command that prints your access token. (Or export `GITLAB_CLIENT_URL` and `GITLAB_CLIENT_TOKEN`.)"

### 3. Settings valid (only if 2 passed; `n/a` when env-only)

- Find the project file: `python3 "<plugin-root>/scripts/gitlab-client/src/gitlab_client/find_settings.py" gitlab-client`. It looks where `gl` does: in the current folder and its parents up to the repository's top, then in the repository's main checkout if this is a git worktree. `settings=` names the file, and check 8 is about the same one; `<project>` is the folder it prints as `project=`. On `none:` there is no project file, which is fine: it is optional. The same goes when it names `~/.claude/gitlab-client.local.md`, perhaps by its real path (the home folder or its `.claude` can be a symbolic link): that is the user file, in a home folder that is a repository itself.
- **Never read or `cat` the settings files** — a hand-written `token_cmd` may contain the token itself, and whatever you read lands in the transcript. For each file that exists (`~/.claude/gitlab-client.local.md`, then the project file), run this one line, which prints key names and never a value:
  - `grep -noE '^(---[[:space:]]*$|url: *["'"'"']?https?://|[A-Za-z_]+:)' FILE; grep -nE '^token_cmd:[[:space:]]*$' FILE`
  - Only the keys between the `---` on line 1 and the next `---` count: `gl` ignores the Markdown body, so free-form notes there must not fail the check. Without `---` on line 1, `gl` reads nothing from the file: every key is missing.
  - `url:` followed by `http://` or `https://` → url present. `token_cmd:` listed once → token_cmd present; listed a second time, as the last line, → it is empty. (`gl` reads the values itself, with its own parser.)
- PASS if `url` and `token_cmd` are each present in the **user** file (a project file's copies don't count — `gl` ignores them) and every key name is one of `url:`, `token_cmd:`, `project:`.
- WARN if the project file sets `url:` or `token_cmd:` → "`<project>/.claude/gitlab-client.local.md` sets `<key>`, which `gl` ignores in a project file: only `project:` is read there, so a checkout can't redirect your token or run its own command. Remove it. For a repo on a second instance, export `GITLAB_CLIENT_URL` and `GITLAB_CLIENT_TOKEN` instead."
- FAIL → "`~/.claude/gitlab-client.local.md` needs `url: https://…` and `token_cmd: <command printing the token>` in its frontmatter. Re-run `gitlab-client-setup`, or see `skills/gitlab-client/references/local-settings.md`." (For an unknown key: "unknown key `<k>` in a gitlab-client settings file — only `url`, `token_cmd`, `project` are read.")

### 4. `token_cmd` resolves (live; only if 3 passed or is `n/a`)

- Run: `"<plugin-root>/scripts/gl" version; echo "exit=$?"`
- PASS if the exit code is **not 2** (an exit of 0 or 1 means the token was obtained — 1 is a network/HTTP problem for check 5). Keep the stdout/stderr for check 5.
- **Never print the token.** `gl` never prints it either; its error text shows only `token_cmd`'s stderr and exit code.
- FAIL (exit 2) and the line says a token `is for <url>, not <other url>` → show it, then: "`GITLAB_CLIENT_URL` names another instance than the one the token is for, and `gl` doesn't send a token elsewhere. Unset it, or export `GITLAB_CLIENT_TOKEN` for that instance as well."
- FAIL (exit 2) otherwise → show `gl`'s stderr line, then: "`token_cmd` did not produce a token. Common causes: the secret-store CLI isn't logged in, the secret path is wrong, the command prints more than one line, or (in a sandboxed client) the sandbox blocks the keychain or home directory it needs — rerun the check with that access allowed. Fix `token_cmd` in `~/.claude/gitlab-client.local.md` or re-run `gitlab-client-setup`."

### 5. Instance reachable, version (live; only if 4 passed)

- Uses the same `gl version` run. PASS if exit 0; note `version` and edition for the summary (`enterprise: true` → EE; `false`/`null` → CE — the field only exists from 15.6, and a version string without `-ee` is CE).
- WARN (still PASS for the summary count) if `gl` printed `references are written for GitLab 15.x; this instance is …` → repeat that line. A `gl: note: … predates some 15.x endpoints` line is informational — repeat it, no WARN.
- FAIL (exit 1) → show `gl`'s stderr, then: "Could not reach `<url>` as an authenticated user. 401 means the token was rejected (expired, revoked, or the wrong secret); a connection error means the host isn't reachable from here (VPN? DNS? proxy? — in a sandboxed client, also the sandbox blocking network access: rerun the check with network access allowed before concluding); 404 on `/api/v4/metadata` usually means `url` points at the wrong place (relative-URL installs need the `/gitlab` prefix)."

### 6. Token scopes and expiry (live; only if 5 passed)

- Run: `"<plugin-root>/scripts/gl" api GET /personal_access_tokens/self --fields name,scopes,expires_at,active,revoked`
- PASS if `active` is true, `revoked` is false, and `scopes` contains `api` or `read_api`.
- FAIL if `scopes` has neither `api` nor `read_api` → "The token can't use the REST API (scopes: `<list>`). Create a token with `read_api` (reads) or `api` (reads + writes) and update the secret behind `token_cmd`." (`read_repository` alone only unlocks the files endpoints.)
- WARN if `scopes` has `read_api` but not `api` → "Token is read-only (`read_api`): browsing, logs, and diffs work; creating MRs, commenting, retrying jobs and triggering pipelines will fail with 403. Create a token with the `api` scope if you want writes."
- WARN if `expires_at` is within 14 days → "Token expires on `<date>` — rotate it soon and update `token_cmd`'s secret."
- WARN if the call itself 401s/403s/404s (check 5 already proved the token works) → "Could not introspect the token (`/personal_access_tokens/self` exists from GitLab 15.5 — it returns **401** on 15.2 — and may need `read_api`). Check the token's scopes in GitLab → User settings → Access tokens: `read_api` for reads, `api` for writes."
- FAIL if `active` is false or `revoked` is true → "The token is revoked or inactive. Create a new one and update the secret behind `token_cmd`."

### 7. Project resolves (live; only if 5 passed)

- Run: `"<plugin-root>/scripts/gl" project; echo "exit=$?"`
- PASS if exit 0; note `path_with_namespace` and `resolved_from`.
- Exit 2 — map `gl`'s message:
  - "…git isn't installed…" → **WARN** → "git isn't installed, so `gl` can't derive the project from the `origin` remote, and it reads `.claude/gitlab-client.local.md` from the current directory only. Install git (Amazon Linux 2023 / Fedora / RHEL: `sudo dnf install git`; Debian/Ubuntu: `sudo apt install git`), or pin `project: group/name` in `.claude/gitlab-client.local.md` (`gitlab-client-setup` can write it) and run `gl` from the project root."
  - "…`git remote get-url origin` gave nothing" → `n/a` — "not in a GitLab clone; pass `--project group/name` when calling `gl`, or set `project:` in `.claude/gitlab-client.local.md`".
  - "…doesn't look like a GitLab project path" → `n/a` — "the `origin` remote isn't a GitLab project URL (not a GitLab clone); pass `--project group/name` when calling `gl`, or set `project:` in `.claude/gitlab-client.local.md`" — a non-GitLab checkout is not a setup problem.
  - "…not found or not visible" → FAIL → "The remote's path doesn't match a project this token can see. Either the project path differs from the git remote (set `project: group/name` in `.claude/gitlab-client.local.md` — `gitlab-client-setup` can write it) or the token's user isn't a member."
- Exit 1 → FAIL with `gl`'s stderr (an API error other than 404; see check 5's causes).

### 8. `.gitignore` covers the project settings file

- Use the `ignored=` line of check 3's first command, `python3 "<plugin-root>/scripts/gitlab-client/src/gitlab_client/find_settings.py" gitlab-client` (run it here if check 3 was `n/a` or skipped): git's own answer for the file it found. `n/a` if there is no project file.
- PASS on `yes`: any pattern that reaches the file counts. On `unknown` (no git repository, or git didn't run), PASS if `<project>/.gitignore` has `.claude/*.local.md` or `.claude/gitlab-client.local.md`.
- FAIL on `no`, or on `unknown` without either line → "Add `.claude/*.local.md` to `<project>/.gitignore` — the settings file is yours alone and shouldn't be committed. The same line in a `.gitignore` further up doesn't cover it: git applies it only to the folder that `.gitignore` is in." If the line is already there, a later `!` line re-includes the file; say so instead.
- FAIL on `tracked` → "git tracks the settings file, so it gets committed, whatever `.gitignore` says. Stop tracking it: in `<project>`, `git rm --cached .claude/gitlab-client.local.md` (the file stays on disk), then commit. And add `.claude/*.local.md` to `<project>/.gitignore` if it isn't there."
