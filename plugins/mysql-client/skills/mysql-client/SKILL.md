---
name: mysql-client
description: Drive the Linux `mysql` (mysql-client) CLI safely against MySQL or MariaDB databases. Activate when the user asks the assistant to connect to one, inspect schema, run a SELECT, read EXPLAIN or EXPLAIN ANALYZE output, debug a slow query, look at SHOW PROCESSLIST, performance_schema, or the slow log, or shares a connection string, login-path, DSN, or `~/.my.cnf` reference. Read-only-first by design — never passes passwords on the command line, defaults to `--safe-updates`, runs a where-am-I probe before queries, and bounces DDL, DML, migration, KILL, and SET GLOBAL requests back to the user instead of running them.
---

# mysql-client


## Client compatibility

This skill supports Claude Code and Codex. Resolve `../..` from this SKILL.md's directory to the absolute plugin root and substitute it for `<plugin-root>` below. Keep shell calls in the consuming project directory. Both clients intentionally share the gitignored `.claude/` settings files; no settings migration is needed.

Make `mysql` calls effective, machine-readable, and safe. The skill assumes the assistant already knows SQL; it owns CLI ergonomics, the read-only safety perimeter, and the methodology for investigating a database from a shell.

The default stance is **read-only investigation**. Schema changes, migrations, and DML are out of scope — the skill names them and hands them back to the user.

## Connection discovery

Before asking the user how to connect, look for `.claude/mysql-client.local.md`. `test -f .claude/mysql-client.local.md`: if it is there, `<project>` below is the current folder. If not, `test -d .git`: succeeds at the top of a main checkout, where there is nowhere else to look, so there is no file. Otherwise you may be in a subfolder or in a git worktree, which doesn't get gitignored files. Look further, once:

```bash
python3 "<plugin-root>/scripts/mysql-url-to-cnf/src/mysql_url_to_cnf/find_settings.py" mysql-client
```

It searches the parent folders up to the repository's top, then the repository's main checkout. It prints `project=` (that is `<project>`) and `settings=` (the file to use; say in one line which one it is), or `none:`. If it prints neither, it couldn't look: say why, don't take that for "no file".

The file's YAML frontmatter has one field, `connection_cmd` — a command whose stdout is a `mysql://` (or `mariadb://`) URL. The skill runs it, converts the URL to an option file with the bundled converter, and uses `mysql --defaults-file=<tmp>` for every call this turn. File format and `connection_cmd` examples: [`references/local-settings.md`](references/local-settings.md).

The converter ships at `<plugin-root>/scripts/mysql-url-to-cnf/src/mysql_url_to_cnf/__init__.py`. It's pure stdlib — run it with plain `python3`, no venv.

Flow when the file is present:

1. **Get the command** from the bundled script. Never open the settings file yourself: it may hold the URL, password included.
   ```bash
   python3 "<plugin-root>/scripts/mysql-url-to-cnf/src/mysql_url_to_cnf/connection_cmd.py" '<the settings file>'
   ```
   It prints the `connection_cmd` for step 2. If the file holds a literal URL, that is a command with `--url` in it, which gets the URL from the file when step 2 runs it; don't run that one on its own. Non-zero exit → show its message and stop. Do not guess.
2. **Provision lazily** (first time mysql is needed this turn), in **one** shell call:
   ```bash
   umask 077
   d="${XDG_RUNTIME_DIR:-$HOME/.cache}/mysql-client"; mkdir -p "$d"
   cnf=$(mktemp "$d/client.XXXXXXXX.cnf") || exit 1
   err="${cnf%.cnf}.err"
   set -o pipefail
   if ( cd '<project>' >/dev/null && { <connection_cmd> ; } ) 2>"$err" | python3 "<plugin-root>/scripts/mysql-url-to-cnf/src/mysql_url_to_cnf/__init__.py" >"$cnf" 2>>"$err" && [ -s "$cnf" ]
   then
     rm -f "$err"; login=; [ ! -s "${MYSQL_TEST_LOGIN_FILE:-$HOME/.mylogin.cnf}" ] || login='MYSQL_TEST_LOGIN_FILE=/dev/null '
     echo "cnf=$cnf"; echo "call=${login}mysql --defaults-file='$cnf' --safe-updates"
   else cat "$err"; rm -f "$cnf" "$err"; false
   fi
   ```
   `connection_cmd` runs in `<project>`, wherever you are: it was written for that folder, and files git ignores, such as `.env`, exist only there.
   `mktemp` creates a unique mode-600 file, so concurrent chats cannot overwrite each other's credentials. `$XDG_RUNTIME_DIR` is per-user, memory-backed and wiped at logout; `~/.cache` is the fallback. Retain the printed literal path for this turn: shell variables do not persist between calls. Reuse this file rather than provisioning again during the same turn.
   `connection_cmd`'s stdout (a URL with a password) and the converter's output (the INI) **must not** appear in your output. Never `cat` the `.cnf`. The captured stderr is safe to surface — neither `connection_cmd` nor the converter echoes the URL.
3. **Non-zero exit** → the call has already printed the stderr and removed both files. Show it and **stop**. A non-URL from `connection_cmd` (recipe echo, an error line, empty output) makes the converter exit non-zero here — that's the intended guard. So does a TLS setting in the URL that it can't pass on; the message says what to change. Don't take the setting out to get connected: the connection could be weaker than the user asked for, so what replaces it is their decision.
4. **Start every mysql call this turn with what `call=` printed**, then `-e '...'`. Write it out, not `$cnf` (the variable is gone in the next call). The file also opens every session read-only (rule 4). Combine with the safety perimeter below.
   `MYSQL_TEST_LOGIN_FILE=/dev/null` in front means that the user has a `~/.mylogin.cnf`. MySQL's client reads that file after the option file, whatever `--defaults-file` says, so a default login stored there would send the query to another server without a word. Keep it on these calls, and never put it before a `--login-path` call, which needs the file.
5. **Delegating an investigation** → pass the printed `call=` line to the agent as the connection method (e.g. "use `mysql --defaults-file='/run/user/1000/mysql-client/client.ABCDEFGH.cnf' --safe-updates`"). The caller owns the file's lifecycle; wait for the investigation to finish before deleting it.
6. **Cleanup at end of turn**, including after a query or investigation fails. Substitute the exact printed path; do not rely on `$cnf` surviving into a separate shell call and do not delete another chat's files:
   ```bash
   rm -f '<the literal cnf= path printed above>'
   ```

If there is no `.claude/mysql-client.local.md`, either ask the user for a connection method (a login-path name, a `--defaults-file` path, or a full `mysql` command prefix — see [`references/connecting.md`](references/connecting.md)), or suggest `mysql-client-setup` to generate the settings file. A `--defaults-file` of the user's own needs the same `MYSQL_TEST_LOGIN_FILE=/dev/null` in front if `~/.mylogin.cnf` exists.

## Safety perimeter (non-negotiable)

These rules hold even if the user pushes back. Surface the rule, ask the user to confirm with explicit wording, never quietly bypass.

1. **Never put passwords on the command line.** `-p<password>` (`-psecret`) is visible to anyone running `ps`. Use a `mysql_config_editor` login-path, a `[client]` section in `~/.my.cnf`, or `--defaults-file=<path>`. See [`references/connecting.md`](references/connecting.md).
2. **Default to `--safe-updates`** (alias `-U`, alias `--i-am-a-dummy`) for every interactive or `--execute` session. It blocks WHERE-less / LIMIT-less `UPDATE` and `DELETE`. **It also cuts every result without its own `LIMIT` at 1,000 rows, and says nothing**: exit 0, no warning, `SHOW` output included. So treat a result of exactly 1,000 rows (1,001 lines with the header) as cut off: don't add its rows up, export it, or conclude that something is missing from it. `COUNT` and `SUM` still see every row, so let SQL do the arithmetic. If you need every row, put `SET SESSION sql_select_limit = DEFAULT;` first in the same invocation and name the reason in chat. **Put it before every `EXPLAIN` of a statement without its own `LIMIT` as well:** the server plans the cap in, and can show an index that the application never gets. The flag also makes the server refuse, before running it, any `SELECT` it estimates must read more than 1,000,000 rows (`max_join_size`) — no join needed: over one large table a `GROUP BY`, an `ORDER BY` no index serves, or a `COUNT(*)` whose `WHERE` no index serves is enough, `LIMIT` or not. That is `ERROR 1104 … MAX_JOIN_SIZE`. Do not answer it with `SET SQL_BIG_SELECTS=1`; follow the ERROR 1104 steps in [`references/safety-perimeter.md`](references/safety-perimeter.md).
3. **Run the "where am I" probe before any other query.** Surface the answer to the user verbatim:
   ```sql
   SELECT @@hostname, @@version, @@version_comment, @@read_only, USER(), CURRENT_USER(), DATABASE();
   SHOW VARIABLES WHERE Variable_name IN ('super_read_only', 'transaction_read_only', 'tx_read_only');
   ```
   Both work on MySQL and MariaDB. `SHOW` lists only the variables this server has: `super_read_only` is MySQL's, so report it as unavailable when the row is missing. `transaction_read_only` (`tx_read_only` on older servers) is this session, and one of them must say `ON`: see rule 4. Identify the server flavor from its version/comment. Before workload queries in **every new connection**, set `SET SESSION max_execution_time = 30000;` for MySQL, or `SET SESSION max_statement_time = 30;` for MariaDB — replicas need a timeout too. Run the setting and workload in the same `mysql` invocation: session variables disappear when it exits. Keep `--safe-updates` on every invocation regardless of the read-only flags; privileged users may still write when `read_only = 1`. Full bootstrap: [`references/safety-perimeter.md`](references/safety-perimeter.md).
4. **No DDL, no DML, no `CALL`, no `KILL`, no `SET GLOBAL`, no `FLUSH`, no `RESET`, no `/etc/mysql/*` edits without explicit per-statement user confirmation.** If asked, restate the proposed statement and ask before running. "Just this once" still requires the confirmation.
   **Open every session read-only, so the server holds you to it.** The file from Connection discovery does that by itself. With any other connection method add `--init-command='SET SESSION TRANSACTION READ ONLY'` to **every** invocation. Data and schema changes then fail with `ERROR 1792`, also when a function or a `CALL` hides them. That error is the guard working: name the statement and hand it back, don't switch the guard off. (`EXPLAIN` of an `UPDATE`, `DELETE` or `INSERT` gets it too: explain `SELECT *` with the same tables and `WHERE`, see [`references/explain-reading.md`](references/explain-reading.md).) Never send a write just to see it refused: on MySQL 8.0 and later `SET DEFAULT ROLE` crashes the server in a read-only session. `KILL`, `SET GLOBAL`, `FLUSH`, `RESET`, replication commands and `SELECT … INTO OUTFILE` still get through, so this rule stands on its own. If the probe shows the session is not read-only, tell the user the server isn't enforcing it. Only for a write the user has confirmed, put `SET SESSION TRANSACTION READ WRITE;` before it in that one invocation. Details: [`references/safety-perimeter.md`](references/safety-perimeter.md).
5. **Always `LIMIT N`** on exploratory `SELECT`s. Never `SELECT *` from a table whose row count you haven't checked. If the user wants "all rows", run `SELECT COUNT(*)` first and confirm.

## Inline or dispatch?

- **One small query → run inline.** Use the skill's guidance directly via the shell and `mysql`.
- **Multi-step investigation that needs 5+ `mysql` calls, or would produce bulk output → follow [the investigation procedure](references/investigation.md).** In Claude Code, dispatch the registered `mysql-investigator` agent. In Codex, use an available subagent with the absolute procedure path, this skill's path, the connection method and the question; instruct it to read both files before querying. If delegation is unavailable, follow that procedure inline. Do not assume Claude's agent registration or `sonnet` model exists in Codex.

The investigation procedure refuses writes and must be read in the investigating context, including when delegated.

## Output format — pick once per query

| Want                                                  | Use                                                  |
|-------------------------------------------------------|------------------------------------------------------|
| Tabular result for a human                            | default `--table` (interactive) or pipe to `column`  |
| Machine-parseable result (TSV)                        | `--batch` / `-B`, optionally `--skip-column-names`   |
| Wide rows or single-row inspection                    | `--vertical` / `-E` (`\G` fails in MySQL 9.4+)       |
| Values containing tabs/newlines, no escaping          | `--raw` / `-r` (only with `--batch`; treat carefully)|
| Large result set without blowing up client memory     | `--quick` / `-q`                                     |

See [`references/output-formats.md`](references/output-formats.md) for the full chooser including pager, encoding, and the `mysqlsh --json` escape hatch.

## References

Load the file matching the current step; ignore the rest.

- [`references/connecting.md`](references/connecting.md) — login-paths, `~/.my.cnf`, `--defaults-file`, sockets vs TCP, SSL, verify-connection snippet, RDS/Aurora/MariaDB quirks.
- [`references/local-settings.md`](references/local-settings.md) — `.claude/mysql-client.local.md` format; `connection_cmd` emits a `mysql://` URL; examples (make target, vault, AWS Secrets Manager, SOPS, 1Password) and the URL→INI converter.
- [`references/safety-perimeter.md`](references/safety-perimeter.md) — deep version of the five rules above; `--safe-updates` semantics, the silent 1,000-row cut and `ERROR 1104`; the read-only session, what it refuses, what still gets through it; session vars.
- [`references/output-formats.md`](references/output-formats.md) — every output flag, pager, encoding, `mysqlsh --json`.
- [`references/schema-introspection.md`](references/schema-introspection.md) — INFORMATION_SCHEMA cookbook + `SHOW` shortcuts; FK graph, indexes, partitions, views, routines, triggers.
- [`references/explain-reading.md`](references/explain-reading.md) — `EXPLAIN`, `EXPLAIN FORMAT=JSON`, `EXPLAIN ANALYZE`; type-hierarchy ladder; reading `rows`, `filtered`, `Extra`; antipatterns; optimizer trace.
- [`references/perf-and-processes.md`](references/perf-and-processes.md) — `SHOW PROCESSLIST`, `performance_schema` digests, lock waits, slow log discovery, read-only replication checks.

## When to step out of this skill

- **DDL, migrations, DML, schema changes.** Name the operation, hand it back to the user. The skill won't help silently.
- **Server admin** (users/grants, replication writes, `mysqldump` backups, server vars). Out of scope; tell the user this skill doesn't cover it.
- **Non-MySQL databases.** Postgres, SQLite, Redis, etc. — wrong skill.
- **Driver/library code** (Python, Node, Go, Java). This skill is about the `mysql` binary specifically. Switch to whatever guidance covers the driver.
