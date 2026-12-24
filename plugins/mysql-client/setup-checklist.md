# Setup checklist (shared reference)

Read by `mysql-client-setup` and `mysql-client-doctor`. Single source of truth for the 6 checks and their remediation text — `doctor` reports all of them, `setup` runs the static ones it owns (1, 2, 6) and writes the settings file. Lives at the plugin root (not under `commands/`) so it isn't itself a slash command.

Checks 1–3 and 6 are static and read-only. Checks 4–5 are **live**: they run the project's `connection_cmd` and open one short-lived `mysql` connection. Every check runs in the current folder, without changing to the project root first (check 2 looks further up itself); none needs `sudo`.

## Checks

### 1. `mysql` client installed

- Run: `mysql --version`
- PASS if it exits 0.
- FAIL → "Install the MySQL/MariaDB command-line client. Debian/Ubuntu: `sudo apt install mysql-client` (or `mariadb-client`, or `default-mysql-client`). RHEL/Fedora: `sudo dnf install mysql` (or `mariadb`). It provides the `mysql` binary this plugin drives."

### 2. Settings file present

- Run: `python3 "<plugin-root>/scripts/mysql-url-to-cnf/src/mysql_url_to_cnf/find_settings.py" mysql-client`
- PASS if it prints `settings=`. It looks in the current folder and its parents up to the repository's top, then in the repository's main checkout if this is a git worktree. Checks 3–6 are about the file it names; `<project>` is the folder it prints as `project=`.
- **Absent is not a failure.** Connection discovery via a settings file is optional — the plugin also works with a connection method passed inline each turn (a login-path name, a `--defaults-file` path, a full `mysql` command prefix). When it prints `none:`, report the check as `n/a` and SKIP checks 3, 4, 5, and 6. Mention `mysql-client-setup` for users who want auto-discovery.
- FAIL (it prints neither) → it couldn't look. Show what it printed, and SKIP checks 3–6. If that is `python3: command not found` → "Install `python3`, 3.9 or newer: the plugin reads the settings file and converts the URL with it. Amazon Linux 2023 / Fedora / RHEL: `sudo dnf install python3`; Debian/Ubuntu: `sudo apt install python3`."

### 3. Settings file valid (only if 2 passed)

- Run: `python3 "<plugin-root>/scripts/mysql-url-to-cnf/src/mysql_url_to_cnf/connection_cmd.py" '<the settings= path>'`. **Never open the file yourself**: it may hold a password.
- PASS if it prints a command. That is the `<connection_cmd>` of check 4. With `--url` in it, the file holds a literal URL; don't run that command on its own, it prints the password.
- FAIL (exit 2) → it can't hand out the command. Show its message, which says what to change.
- FAIL (exit 1) → "`.claude/mysql-client.local.md` has no usable `connection_cmd`. The frontmatter needs exactly that one field — a shell command whose stdout is a `mysql://` (or `mariadb://`) URL. Re-run `mysql-client-setup`, or see `skills/mysql-client/references/local-settings.md`."

### 4. `connection_cmd` resolves to a usable URL (live; only if 3 passed)

- Run `connection_cmd` and pipe its output through the bundled converter, in one shell call. Create a unique private file and retain its printed literal path for check 5 and cleanup; shell variables don't survive into the next call:
  ```bash
  umask 077
  d="${XDG_RUNTIME_DIR:-$HOME/.cache}/mysql-client"; mkdir -p "$d"
  cnf=$(mktemp "$d/doctor.XXXXXXXX.cnf") || exit 1
  err="${cnf%.cnf}.err"
  set -o pipefail
  if ( cd '<project>' >/dev/null && { <connection_cmd> ; } ) 2>"$err" | python3 "<plugin-root>/scripts/mysql-url-to-cnf/src/mysql_url_to_cnf/__init__.py" >"$cnf" 2>>"$err" && [ -s "$cnf" ]
  then
    rm -f "$err"; login=; [ ! -s "${MYSQL_TEST_LOGIN_FILE:-$HOME/.mylogin.cnf}" ] || login='MYSQL_TEST_LOGIN_FILE=/dev/null '
    echo "cnf=$cnf"; echo "call=${login}mysql --defaults-file='$cnf' --safe-updates"
  else cat "$err"; rm -f "$cnf" "$err"; false
  fi
  ```
- PASS if it exits 0 and prints `cnf=<path>` and `call=…`. (The converter writes the option file on success. It exits non-zero on anything that isn't a `mysql://` URL, and on a TLS setting in the URL that it can't pass on.)
- **Never print the `.cnf`'s content** — it holds a password. The stderr it prints on failure is safe to surface.
- FAIL → show that stderr, then: "`connection_cmd` did not produce a usable `mysql://` URL. Common causes: an expired auth token, a wrong secret path, the secret-store CLI not being logged in, or the command printing something other than a bare URL (a make recipe echo, a status line). If the message is about TLS, change the URL's TLS parameters the way it says; which way is your decision, since it sets how well the connection is protected. `skills/mysql-client/references/local-settings.md` lists what the URL can carry. Otherwise fix the command in `.claude/mysql-client.local.md` (or re-run `mysql-client-setup`)."
- Keep the `.cnf` for check 5, and delete it once check 5 is done — or immediately if check 5 is skipped (the command is at the end of check 5).

### 5. Connection probe (live; only if 4 passed)

- Run:
  ```bash
  <what call= printed in check 4> -e \
    "SELECT @@hostname, @@version, @@version_comment, @@read_only, USER(), CURRENT_USER(), DATABASE(); SHOW VARIABLES WHERE Variable_name IN ('super_read_only', 'transaction_read_only', 'tx_read_only');"
  ```
- PASS if the first query connects and returns a row. Note `@@hostname`, `@@version`, the server flavor from the version/comment, and for the summary line whether the **server** is read-only: that is `@@read_only` or `super_read_only`, not `transaction_read_only` / `tx_read_only`, which describe only this session. `SHOW` lists only the variables the server has; without a `super_read_only` row (MariaDB) report that flag as unavailable, not a failed connection. If neither `transaction_read_only` nor `tx_read_only` is `ON`, the check still passes; add the line "note: this server ignores the read-only session, so only the skill's rules and the account's grants prevent writes". The probe only reads system variables; subsequent investigation must apply the flavor-specific session timeout described in `skills/mysql-client/references/safety-perimeter.md`.
- FAIL → show the `mysql` error, then: "Credentials resolved but the connection failed. Common causes: wrong host/port (`… through socket …` in the error means the URL says `localhost` without a port: add the port to reach a server over TCP), `Access denied` (the grant doesn't cover this client host), an SSL mode/CA mismatch, an auth-plugin mismatch (`caching_sha2_password` against an old client), or a server that rejects the read-only session (`ERROR 1235`, or a syntax error although no query ran). See `skills/mysql-client/references/connecting.md`."
- Afterwards, even if the probe fails or is skipped: `rm -f '<the literal cnf= path from check 4>'`. Do not use `$cnf` in a separate call or remove other chats' files.

### 6. `.gitignore` covers the settings file (only if 2 passed)

- Use the `ignored=` line that check 2 printed: git's own answer for the file it found. SKIP if it found none.
- PASS on `yes`: any pattern that reaches the file counts (a project that ignores all of `.claude/` passes too). On `unknown` (no git repository, or git didn't run), PASS if `<project>/.gitignore` has `.claude/*.local.md` or `.claude/mysql-client.local.md`.
- FAIL on `no`, or on `unknown` without either line → "Add `.claude/*.local.md` to `<project>/.gitignore` — the settings file names secret-store paths, or holds the URL itself, and shouldn't be committed. The same line in a `.gitignore` further up doesn't cover it: git applies it only to the folder that `.gitignore` is in." If the line is already there, a later `!` line re-includes the file; say so instead.
- FAIL on `tracked` → "git tracks the settings file, so it gets committed, whatever `.gitignore` says. Stop tracking it: in `<project>`, `git rm --cached .claude/mysql-client.local.md` (the file stays on disk), then commit. If the file held a password, change that password: it stays in the history. And add `.claude/*.local.md` to `<project>/.gitignore` if it isn't there."
