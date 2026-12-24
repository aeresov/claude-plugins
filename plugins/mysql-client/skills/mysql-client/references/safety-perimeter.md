# Safety perimeter

The five cardinal rules from `SKILL.md`, with detail. They hold even when the user pushes back.

## 1. Never put passwords on the command line

`-p<password>` (no space) and `--password=<password>` both leak via `ps`, get audit-logged, and end up in `~/.bash_history`. Use a login-path, `~/.my.cnf`, or `--defaults-file` (see [`connecting.md`](connecting.md)).

If the user shows you a snippet with `-p$PASSWORD`, **stop** and rewrite it before running.

## 2. Default to `--safe-updates`

Pass `--safe-updates` (alias `-U`, alias `--i-am-a-dummy`) on every interactive or `--execute` invocation. It enables these server-side guards for the session:

- `UPDATE`/`DELETE` is rejected unless the `WHERE` clause uses a key column *or* there's a `LIMIT`.
- A result with no `LIMIT` of its own is cut at `sql_select_limit` rows (default `1000`), **without a warning**: see below.
- A `SELECT` the server estimates must read more than `max_join_size` rows (default `1000000`) is refused before it runs, with `ERROR 1104`. Despite the name it needs no join: one large table is enough when the statement must read all of it before it can return anything, for example a `GROUP BY`, an `ORDER BY` no index serves, or a `COUNT(*)` whose `WHERE` no index serves. A `LIMIT` does not rescue those. A plain `SELECT *` joins them once the 1,000-row cap is lifted. MariaDB 11 and later (seen on 11.4 and 12) refuses every scan of such a table, `LIMIT 5` and a plain `COUNT(*)` included: for those, set `max_join_size` in that invocation to about twice the table's `table_rows` (`EXPLAIN` may show only the `LIMIT`).

`max_join_size` is not a number to bump on sight: see `ERROR 1104` below.

`--safe-updates` is per-session and does not survive reconnect. Connection-pooling proxies (ProxySQL, RDS Proxy) may drop session state — re-set it after every reconnect:

```sql
SET SESSION sql_safe_updates = 1;
```

### Exactly 1,000 rows: the result was cut off

The second guard ends a result at 1,000 rows and says nothing: exit 0, empty stderr, no `SHOW WARNINGS` entry. It applies to whatever is sent back without a `LIMIT` at the end of the statement: `SELECT`, a `UNION` as a whole, the groups of a `GROUP BY`, `information_schema` lists, and `SHOW` (a schema with 1,200 tables shows 1,000). Which rows are missing is arbitrary without an `ORDER BY`.

So a result of exactly `sql_select_limit` rows (1,000 by default; 1,001 lines with the header) is cut off until proven otherwise. Don't add its rows up, export it, or conclude that something isn't there. Instead:

- **Let SQL count.** `COUNT`, `SUM` and the like read every row, also over a subquery; the cap is on the rows sent back.
- **State your own `LIMIT`.** It replaces the cap, larger or smaller, and the reader can see it.
- **When you need every row,** lift the cap in that one invocation, and say why in chat:

  ```sql
  SET SESSION sql_select_limit = DEFAULT;   -- the server's own setting, normally no limit
  SELECT table_name FROM information_schema.tables WHERE table_schema = '<db>' ORDER BY table_name;
  ```

  Over a table estimated at more than about a million rows this brings `ERROR 1104`, because the cap was hiding the full read. Raise `max_join_size` in the same invocation then, as described below.

**The cap changes plans too.** The server optimizes the statement as if it said `LIMIT 1000`, so `EXPLAIN` can show an index the application never gets. Lift the cap before you explain: [`explain-reading.md`](explain-reading.md).

**One long value is cut by other limits, just as silently.** `GROUP_CONCAT` ends at `group_concat_max_len` (1,024 bytes by default on MySQL, 1 MB on MariaDB), and so does `JSON_ARRAYAGG` on MariaDB, in the middle of a value. MySQL returns `NULL` for a `JSON_ARRAYAGG` larger than `max_allowed_packet`. The exit code is 0; pass `--show-warnings` to see it. `SET SESSION group_concat_max_len = <bytes>;` in the same invocation raises the first limit.

### `ERROR 1104`: the SELECT would examine more than MAX_JOIN_SIZE rows

The third guard stopped a scan estimated at over a million rows; nothing ran. The message suggests `SET SQL_BIG_SELECTS=1` — don't use it: it switches the guard off for the rest of the connection (`max_join_size` is then ignored). Instead, in order:

1. **Does the question need the scan?** For a table's size, `table_rows` in `information_schema.tables` is a free estimate ([`schema-introspection.md`](schema-introspection.md)). For a slice, filter on an indexed column or a primary-key range so the estimate falls under the limit.
2. **`EXPLAIN FORMAT=TRADITIONAL` the statement.** Without `ANALYZE` it does not run the statement (it may evaluate a subquery or stored function in it while planning), and on MySQL it is exempt from the guard. MariaDB refuses it too when a grouped subquery, CTE or view in it reads that much: for the `EXPLAIN`, and only for that, put `SET SESSION max_join_size = 1000000000000;` in front in the same invocation. Its `rows` column is the estimate the guard works from (for a join there is no single figure: hash joins in MySQL 8 count roughly the sum of the `rows` values, other joins up to their product); `type: ALL` or `index` means the whole table or index is read ([`explain-reading.md`](explain-reading.md)). If the statement has no `LIMIT` of its own, put `SET SESSION sql_select_limit = DEFAULT;` in front, or `rows` may just say 1000. Not `EXPLAIN ANALYZE`: it runs the query, and on MySQL the guard does not apply to it.
3. **If the full scan is what was asked for,** say so in chat with the estimate, then raise the limit in that one invocation, to about twice the estimate rather than a blanket number (for a join, twice the sum of the `rows` values, and only if that is refused twice their product), with the statement timeout still set:

   ```sql
   SET SESSION max_execution_time = 30000;   -- MySQL: milliseconds
   -- On MariaDB, use this instead:
   -- SET SESSION max_statement_time = 30;   -- seconds
   SET SESSION max_join_size = 10000000;     -- EXPLAIN estimated 4.3M rows; the question needs them all
   SELECT <col>, COUNT(*) FROM <db>.<t> GROUP BY <col>;
   ```

   The setting ends with the invocation. Don't carry it into later queries or a wrapper script.

The row counting above is MySQL 8.0.31 and later. MariaDB and older MySQL compare a different optimizer figure (plan cost or row combinations) that `EXPLAIN`'s `rows` only approximates. If the raised limit is still refused there, double it once more; still no `SQL_BIG_SELECTS`.

## 3. Probe before you query

Before any other SQL, run:

```sql
SELECT @@hostname, @@version, @@version_comment, @@read_only, USER(), CURRENT_USER(), DATABASE();
SHOW VARIABLES WHERE Variable_name IN ('super_read_only', 'transaction_read_only', 'tx_read_only');
```

Surface the answer verbatim in chat. Both work on MySQL and MariaDB. `SHOW` lists only the variables this server has. `super_read_only` is MySQL's: when its row is missing, report it as unavailable, not disabled. Use the version/comment to identify the server flavor. The checks that matter:

- **`@@hostname`** — confirms you hit the host you meant to. Critical when the user provides a DSN you can't visually verify; critical when reader/writer endpoints look similar (`my-cluster-ro.<id>.<region>.rds.amazonaws.com` vs `my-cluster.<id>.<region>.rds.amazonaws.com`).
- **`@@read_only` and the optional `super_read_only` value** — report the server's write restrictions, but keep the investigation rules and `--safe-updates` in place. MySQL's `read_only` can be bypassed by `SUPER`/`CONNECTION_ADMIN`; MariaDB allows `SUPER`/`READ ONLY ADMIN`. MySQL's `super_read_only` also restricts privileged clients, with documented exceptions. A read-only flag does not establish that the connected account has read-only grants.
- **`transaction_read_only`, or `tx_read_only` on MySQL up to 5.7 and MariaDB up to 11.0** — this session, not the server. One of them must be `ON`: rule 4 explains how it gets there and what to do when it isn't.

Then set the statement timeout appropriate to that server — **always**, writable server or replica, since a runaway `SELECT` is just as likely on a reader. Execute only the matching statement:

```sql
SET SESSION max_execution_time = 30000;   -- MySQL: milliseconds, SELECT-only
-- On MariaDB, use this instead:
-- SET SESSION max_statement_time = 30;   -- seconds (DECIMAL), broader scope
```

Use `--safe-updates` on every invocation; if reconnecting inside a persistent client, reapply its write guard regardless of the read-only flags:

```sql
SET SESSION sql_safe_updates = 1;
```

`max_execution_time` (MySQL 5.7.4+) cancels `SELECT` statements past the limit. It **does not** cancel `UPDATE`, `DELETE`, or DDL — those run to completion. MariaDB's `max_statement_time` does cover more statement kinds.

Session variables last only for the current connection. Every fresh `mysql` invocation must apply its timeout **in the same invocation as the workload queries**; setting it in a separate probe connection does not protect later queries. Re-run the probe and reapply the guards after reconnecting.

## 4. No DDL, DML, `CALL`, `KILL`, `SET GLOBAL`, `FLUSH`, `RESET` without explicit confirmation

Out of scope for the skill. If the user asks for one of these, *restate* the proposed statement (with the schema/table named) and ask for confirmation. "Just this once" still requires the confirmation.

Specifically refuse to run, without per-statement confirmation:

- `CREATE` / `ALTER` / `DROP` / `RENAME` / `TRUNCATE` / `REPAIR` / `OPTIMIZE` / `ANALYZE TABLE`
- `INSERT` / `UPDATE` / `DELETE` / `REPLACE`
- `CALL <procedure>`, and a `SELECT` of a stored function you don't know: either can write. Read the body first (`SHOW CREATE PROCEDURE` / `SHOW CREATE FUNCTION`)
- `GRANT` / `REVOKE` / `CREATE USER` / `SET DEFAULT ROLE` and other account changes
- `LOCK TABLES`, `SELECT ... FOR UPDATE` — block other clients
- `KILL [QUERY|CONNECTION] <id>` — terminates either the current statement or the whole session
- `SET GLOBAL <var> = ...` — affects every other client; `SET PERSIST` also survives a restart
- `FLUSH` (any variant — privileges, hosts, tables, logs)
- `RESET MASTER`, `RESET SLAVE`, `RESET REPLICA`, `RESET QUERY CACHE`
- `LOAD DATA INFILE`, `SELECT ... INTO OUTFILE` — writes to the server's filesystem
- `CHANGE MASTER TO`, `CHANGE REPLICATION SOURCE TO`, `STOP` / `START REPLICA` (or `SLAVE`), `PURGE BINARY LOGS`
- `INSTALL PLUGIN`, `UNINSTALL PLUGIN`, `SHUTDOWN`, `RESTART`

`SET SESSION` is fine — it only affects the current connection. The one exception is switching the read-only session off.

### The read-only session: the server enforces it

A rule in a document doesn't stop a statement. Opening every connection with `SET SESSION TRANSACTION READ ONLY` does: the server then refuses data and schema changes itself, for any account, with `ERROR 1792 (25006): Cannot execute statement in a READ ONLY transaction`. That covers `INSERT` / `UPDATE` / `DELETE`, all DDL, account changes, `CREATE TEMPORARY TABLE`, `FOR UPDATE`, and a write hidden in a procedure or in a function that a `SELECT` or an `EXPLAIN` evaluates. Reads, `SHOW`, `EXPLAIN` and `EXPLAIN ANALYZE` of a `SELECT`, `performance_schema` and `sys` work as before. `EXPLAIN` of an `UPDATE`, `DELETE`, `INSERT` or `REPLACE` is refused with the same error, although it would change nothing: explain `SELECT *` with the same tables and `WHERE` instead ([`explain-reading.md`](explain-reading.md)).

- **With the file from `connection_cmd`** there is nothing to do: the converter writes it as an `init-command`.
- **With a login-path, another option file or a command prefix,** pass it on **every** invocation. It replaces an `init-command` from the user's own option file; if that one matters (a `SET ROLE`, say, without which queries fail with `ERROR 1142`), leave `--init-command` out and put `SET SESSION TRANSACTION READ ONLY;` first in every `-e` or heredoc.
  ```bash
  mysql --login-path=prod-reader --init-command='SET SESSION TRANSACTION READ ONLY' --safe-updates -e '...'
  ```

**`ERROR 1792` is the guard working.** Name the statement and hand it back to the user. Only for a write they have confirmed, put `SET SESSION TRANSACTION READ WRITE;` before it in that one invocation; no other error or convenience justifies that line, or `START TRANSACTION READ WRITE`.

**Never send a write just to see it refused.** On MySQL 8.0 and later, `SET DEFAULT ROLE` and `ALTER USER ... DEFAULT ROLE` are not refused in a read-only session: they **crash the server**, even when sent by an account with only `SELECT` (a MySQL bug, seen on 8.0.46, 8.4.4 and 9.7.4; not in a normal session, and not on MariaDB). For one the user has confirmed, the `READ WRITE` line above is what prevents the crash.

**What it does not stop:** `KILL`, `SET GLOBAL`, `SET PERSIST`, `FLUSH`, `RESET`, `PURGE BINARY LOGS`, `STOP REPLICA`, `CHANGE REPLICATION SOURCE TO`, `SHUTDOWN`, `SELECT ... INTO OUTFILE`, `LOCK TABLES ... READ` and `ANALYZE TABLE` (MySQL 8.0 and later print an error row for it, but refresh InnoDB's statistics anyway). For those the account's grants are the only server-side limit. And any client can switch the session back, so a read-only database user stays the real protection.

**When the probe shows `OFF`** although the command was sent, something in between ignores it (Vitess does, and PlanetScale runs on Vitess). Say so to the user and go on only with reads. **When the connection itself fails on it** (TiDB: `ERROR 1235 … READ ONLY has only noop implementation`), the server doesn't support it: tell the user, and if they agree to go on without it, pass `--init-command='SELECT 1'`, which replaces the one in the file.

## 5. Always `LIMIT N` on exploratory selects

Never `SELECT * FROM unknown_table`. The cost of getting it wrong is paid in three places: client memory (especially without `--quick`), the network, and the server's buffer pool churn.

```sql
-- Bad
SELECT * FROM orders WHERE created_at > NOW() - INTERVAL 7 DAY;

-- Good
SELECT COUNT(*) FROM orders WHERE created_at > NOW() - INTERVAL 7 DAY;  -- gauge size first
SELECT * FROM orders WHERE created_at > NOW() - INTERVAL 7 DAY LIMIT 50;
```

If the user explicitly wants every row of a large table, use `--quick` to avoid buffering the result set client-side, lift the 1,000-row cut for this one invocation, *and* write to a file:

```bash
mysql --login-path=prod-reader --init-command='SET SESSION TRANSACTION READ ONLY' --safe-updates --batch --quick -e "
  SET SESSION sql_select_limit = DEFAULT;
  SELECT * FROM orders WHERE created_at > NOW() - INTERVAL 7 DAY" \
  > orders_recent.tsv
```

Set the statement timeout as well, long enough for the export. Over more than about a million rows also add `SET SESSION max_join_size = <about twice EXPLAIN's rows>;`, or the export stops with `ERROR 1104`. Then compare `wc -l` (one line per row, plus the header) with the `COUNT(*)` from before handing the file over.

## What "read-only" still affects

Even on a `@@read_only = 1` server, with `--safe-updates` on, your session can still:

- Acquire **shared metadata locks** (e.g. `EXPLAIN ANALYZE`, `SHOW CREATE TABLE` on a busy table). Long-held shared MDLs block writers from acquiring exclusive MDLs for things like `ALTER TABLE`. Don't run multi-second introspection on a table that's currently being altered.
- Mutate `performance_schema` counters. Harmless except that it means `events_statements_summary_by_digest` includes your queries — exclude them by digest when summarising.
- Generate large query-cache eviction (on servers that still have query cache; MySQL 8.0 removed it).
- Pin a row image in the binary log on the connection's read-view snapshot (with `REPEATABLE READ`). Long-lived sessions hold history; close idle sessions promptly.

## Long-lived investigation sessions

`wait_timeout` defaults to 28800s (8h). To keep an interactive session open across a long investigation:

```sql
SET SESSION wait_timeout = 7200;   -- 2 hours
```

Don't set the *global* `wait_timeout` — that's a `SET GLOBAL` write.

## `--one-database` (use sparingly)

`mysql ... --one-database <db>` filters incoming statements (typically from a `source`-loaded dump or a binlog stream) so only statements affecting `<db>` are executed. It's a *parsing* filter, not a connection scope — `USE other_db; UPDATE other_db.t ...` still gets filtered correctly, but `UPDATE other_db.t` issued bare can slip through in odd edge cases. Useful for replaying a single-DB slice of a multi-DB dump, but **don't rely on it as a safety boundary** in interactive sessions.

## Behind a connection pooler

ProxySQL / RDS Proxy can recycle the underlying connection and drop session-scoped state — your `SET SESSION sql_safe_updates = 1` or the read-only session silently evaporates after an idle gap. If results look off after a quiet interval, re-run the bootstrap probe and re-apply the session vars.
