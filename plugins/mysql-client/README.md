# mysql-client

A Claude Code and Codex plugin that makes the assistant an effective, safe user of the Linux `mysql` (mysql-client) CLI against MySQL or MariaDB servers. Read-only-first by design — it teaches investigation, not modification.

## Quick start

```bash
/plugin marketplace add aeresov/claude-plugins
/plugin install mysql-client@aeresov-claude-plugins
/mysql-client:setup     # optional — configure connection discovery (see below)
```

Then ask the assistant to do something against a MySQL/MariaDB database. As long as the request fits "connect, look, summarise" (rather than "alter, migrate, drop"), the skill picks it up.

Run `/mysql-client:doctor` any time for a read-only health check of the setup.

## Codex

Register this repository and install `mysql-client`:

```bash
codex plugin marketplace add aeresov/claude-plugins
codex plugin add mysql-client@aeresov-codex-plugins
```

Use `$mysql-client:mysql-client-setup` and `$mysql-client:mysql-client-doctor` in a Codex prompt. The main skill is `$mysql-client:mysql-client`. Both clients use the same skills, implementation and (where applicable) gitignored `.claude/` project settings. These workflows need local execution with the prerequisites below. No global Codex configuration is changed by cloning this repository.

Claude registers the named subagent described below. Codex reads the same procedure, delegates through its available subagents when possible, and otherwise follows it inline. Claude-specific model/tool declarations do not carry over to Codex.

## Prerequisites

- The `mysql` CLI binary on `PATH`. Debian/Ubuntu: `apt install mysql-client` (or `default-mysql-client` / `mariadb-client`).
- For [connection discovery](#connection-discovery-optional): `python3` 3.9 or newer on `PATH` (Amazon Linux 2023's will do; no packages, no venv).
- A way to authenticate that doesn't put the password on the command line. Pick one:
  - **MySQL** — a login-path: `mysql_config_editor set --login-path=<name> --host=<h> --user=<u> --password` (prompts).
  - **MySQL or MariaDB** — a `~/.my.cnf` with a `[client]` section (chmod 600).
  - **Any** — a `--defaults-file=<path>` your script produces from a secret store.
- For RDS / Aurora / any TLS-required server, the appropriate CA bundle for `--ssl-mode=VERIFY_IDENTITY` (in a connection URL: `?sslmode=verify-full&ssl-ca=<file>`).

See [`skills/mysql-client/references/connecting.md`](skills/mysql-client/references/connecting.md) for the full credential-source guide.

## Connection discovery (optional)

`/mysql-client:setup` configures this interactively — it asks where the project's connection URL comes from, writes `.claude/mysql-client.local.md`, and updates `.gitignore`. Or drop the file in by hand: a `connection_cmd` frontmatter field whose stdout is a `mysql://` (or `mariadb://`) URL — a build target, a vault read, AWS Secrets Manager, SOPS, 1Password, or a private file that holds the URL. The plugin runs the command, converts the URL to an option file with its bundled converter, writes it to a mode-600 file at a unique temporary path in a private directory (`$XDG_RUNTIME_DIR/mysql-client/`, or `~/.cache/mysql-client/` where that isn't set), runs `mysql --defaults-file=<that file>`, and deletes it after the turn. The URL — password and all — never enters the conversation transcript, also when you wrote it into the settings file itself (from 0.8.0; before, the assistant read that line).

Minimum file:

~~~markdown
---
connection_cmd: make infra-mysql-url ENV=dev
---
~~~

Add `.claude/*.local.md` to `.gitignore`. The file is also found from a subfolder of the repository and from its git worktrees, and `connection_cmd` always runs in the folder the file belongs to: [where the file is looked for](skills/mysql-client/references/local-settings.md#where-the-file-is-looked-for).

TLS settings travel in the URL (`sslmode`, `ssl-ca`, `ssl-cert`, `ssl-key`, and the switches common database libraries use). One the converter can't pass on stops the connection instead of being dropped.

URL format, `connection_cmd` examples, and how the converter works: [`skills/mysql-client/references/local-settings.md`](skills/mysql-client/references/local-settings.md).

## What triggers the skill

The skill loads when you ask the assistant to:

- Connect to a MySQL/MariaDB database (e.g. "use the `prod-reader` login-path and …").
- Inspect schema (`SHOW`, `INFORMATION_SCHEMA`, "what tables …", "how do X and Y relate").
- Run a `SELECT` or read its output.
- Read `EXPLAIN` / `EXPLAIN ANALYZE` output, or diagnose a slow query.
- Look at `SHOW PROCESSLIST`, the slow log, `performance_schema`, replication state.

It does **not** fire on requests for migrations, schema changes, DML, server admin, or non-MySQL databases.

## What's in scope vs out

| Scope                                                | In / Out         |
|------------------------------------------------------|------------------|
| Read-only schema inspection                          | **In**           |
| Safe `SELECT`s, `EXPLAIN`, slow-query diagnosis      | **In**           |
| `--safe-updates`, login-paths, output formats        | **In**           |
| Replication / performance_schema / processlist reads | **In**           |
| `CREATE` / `ALTER` / `DROP` / `TRUNCATE`             | **Out**          |
| `INSERT` / `UPDATE` / `DELETE` / `REPLACE`           | **Out**          |
| `mysqldump`, `mysqladmin`, users/grants, backups     | **Out**          |
| Driver/library code (Python, Node, Go, …)            | **Out**          |
| Postgres, SQLite, Redis, anything-not-MySQL          | **Out**          |

If the request crosses an "out" line, the skill names what it can't do and hands it back to you with the proposed statement spelled out — never quietly runs it.

## The `mysql-investigator` subagent

For investigations that need many `mysql` calls — schema mapping across tables, slow-query root-causing, replication-lag triage, performance_schema digest analysis — the skill dispatches a read-only subagent that does the work in an isolated context and returns a focused writeup.

The subagent has no file-editing tools (only `Bash`, `Read`, `Grep`, `Glob`), and its instructions refuse writes. That refusal is instruction-level, not enforced by Claude Code: with `Bash` it *could* run a write statement or touch files. From 0.6.0 every session is also opened read-only, so the server rejects data and schema changes, but a client can switch that off again. Real protection comes from the account — **connect with a read-only database user** (a `SELECT`-only grant, plus `PROCESS` / `performance_schema` reads if you want perf triage), which the server enforces whatever the client sends. Don't pre-approve `Bash(mysql *)` on the assumption that the subagent can't write.

See the shared [investigation procedure](skills/mysql-client/references/investigation.md) and the [Claude agent wrapper](agents/mysql-investigator.md).

## Reference index

Loaded on demand by the assistant as each step requires:

- [`connecting.md`](skills/mysql-client/references/connecting.md)
- [`local-settings.md`](skills/mysql-client/references/local-settings.md)
- [`safety-perimeter.md`](skills/mysql-client/references/safety-perimeter.md)
- [`output-formats.md`](skills/mysql-client/references/output-formats.md)
- [`schema-introspection.md`](skills/mysql-client/references/schema-introspection.md)
- [`explain-reading.md`](skills/mysql-client/references/explain-reading.md)
- [`perf-and-processes.md`](skills/mysql-client/references/perf-and-processes.md)

## Security

- The skill **refuses to put passwords on the command line.** `-p<password>` leaks via `ps`; the plugin uses login-paths, `~/.my.cnf`, or `--defaults-file` exclusively.
- The skill **runs a "where am I" probe before any query** and surfaces the answer (`@@hostname`, `@@read_only`, `USER()`, …) so you can spot a misrouted connection before it does damage.
- The skill **opens every session read-only** (`SET SESSION TRANSACTION READ ONLY`, from 0.6.0), so the server itself rejects data and schema changes, including ones hidden in a function or procedure. It does not cover `KILL`, `SET GLOBAL`, `FLUSH`, `RESET`, replication commands or `SELECT … INTO OUTFILE`, and a few MySQL-compatible services ignore it (Vitess, PlanetScale); the probe reports that. One warning: MySQL 8.0 and later have a bug that crashes the server when `SET DEFAULT ROLE` or `ALTER USER … DEFAULT ROLE` runs in a read-only session. The skill never sends these unless you confirm them, and then it switches the session back first; don't paste them into a session it opened.
- The skill **sets `--safe-updates` / `sql_safe_updates` on every session.** Even if you somehow bypassed the read-only stance, accidental WHERE-less `UPDATE`/`DELETE` is server-rejected.
- The subagent has no `Edit`, `Write` or `Agent` tools, but it does have `Bash`, so its refusal to write is instruction-level, and so is leaving the read-only session on. Use a read-only database user for real enforcement.
- When `.claude/mysql-client.local.md` is in play, `connection_cmd`'s output (a URL) is piped through the bundled converter into a mode-600 file at a unique temporary path in a private per-user directory, and **never enters the conversation transcript**. A URL written into the settings file stays out of it as well: a bundled script hands the assistant the command without the password. The file is deleted at the end of every turn; an interrupted turn can leave its file behind; remove only that retained path, taking care not to delete credentials used by another chat.

## Troubleshooting

- **Connection trouble, or first-time setup.** Run `/mysql-client:doctor` — it checks the client install, the settings file, that `connection_cmd` resolves, and that a probe actually connects, printing a fix for each failure.
- **The skill didn't fire when I expected.** Re-phrase the request to include a concrete MySQL trigger phrase (`mysql`, `EXPLAIN`, `SELECT`, schema name). The skill's description prioritises specificity over breadth.
- **The skill fired on something I wanted handled in plain Bash.** Tell Claude to skip the skill for this turn ("just run the literal command I wrote, don't engage the mysql-client skill").
- **`mysql_config_editor: command not found`.** You're on a MariaDB-only system (MariaDB ships no equivalent). Use `~/.my.cnf` with `chmod 600` instead.
- **Queries reach another server or user than the URL says.** MySQL's client reads `~/.mylogin.cnf` last, even with `--defaults-file`, and a login stored without `--login-path` applies to every call. From 0.8.0 the calls that use the settings file start with `MYSQL_TEST_LOGIN_FILE=/dev/null` when you have such a file. A permission rule like `Bash(mysql *)` doesn't match those, so you may be asked again.
- **`ERROR … Unknown command '\G'`.** MySQL's client from 9.4 on. Use `-E` (`--vertical`), which every client knows.
- **`localhost:<port>` reaches the wrong server, or `Can't connect … through socket`.** `mysql` takes `localhost` to mean the local Unix socket and ignores the port. From 0.5.4 a `connection_cmd` URL with `localhost` and a port connects over TCP; on a command line of your own use `127.0.0.1` or `--protocol=TCP`.
- **`mysql: unknown variable 'ssl-mode=…'`.** The `mysql` client is MariaDB's, which has no `--ssl-mode` (Amazon Linux 2023 packages only that client). From 0.5.2 the URL converter writes MariaDB's own options; in an option file of your own use `ssl` / `ssl-verify-server-cert`.
- **`ERROR 1792 … Cannot execute statement in a READ ONLY transaction`.** From 0.6.0 every session is read-only, and the statement writes, or is an `EXPLAIN` of one that does. That is intended. If you want the assistant to run it anyway, confirm that one statement and it lifts the restriction for that call only.
- **The connection fails with `ERROR 1235 … READ ONLY`, or with an SQL error before any query ran.** The server or a proxy doesn't accept the read-only session (TiDB doesn't). Tell the assistant to go on without it; from then on only its instructions and your account's grants prevent writes.
- **`mysql-url-to-cnf: the URL's '…' is a TLS setting this converter cannot pass on`, or `… without a CA file`.** From 0.6.0 TLS settings in the URL are no longer dropped silently. The accepted ones are in [`local-settings.md`](skills/mysql-client/references/local-settings.md#tls-in-the-url).
- **A `connection_cmd` URL that used to work fails with `ERROR 2026`.** The same change: its `ssl=true` or `ssl-ca=…` now counts. The CA file must exist on this machine, the server must offer TLS, and MariaDB's client also verifies the certificate, so a private CA needs `ssl-ca=<file>`. For a server without TLS write `sslmode=disable`.
- **A list stops at exactly 1,000 rows.** `--safe-updates` cuts results there without a warning. The assistant should say so; ask it for the count, or for the complete list.
- **`ERROR 1104 … more than MAX_JOIN_SIZE rows`.** `--safe-updates` refused a `SELECT` the server estimates must read over a million rows; one large table is enough, no join needed. Nothing ran. Don't switch the guard off with `SET SQL_BIG_SELECTS=1`: narrow the query or raise `max_join_size` for that one call, as the ERROR 1104 steps in [`skills/mysql-client/references/safety-perimeter.md`](skills/mysql-client/references/safety-perimeter.md) describe.
- **`Access denied for user '...'@'<host>'`.** Wrong host part of the grant. Have someone who can run it execute `SHOW GRANTS FOR '<user>'@'%'` (or whichever pattern was set up).

## License

AGPL-3.0-only. The whole `claude-plugins` repo is AGPL for consistency. See [LICENSE](../../LICENSE).
