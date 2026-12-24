# Performance schema, processes, replication

Read-only inspection of what the server is doing right now and what it's been doing.

For wide rows run a snippet with `mysql … -E -e '…'` (one column per line). Not `\G`: [MySQL's client from 9.4 refuses it](output-formats.md#vertical-mode--e).

## Processlist

What's running this instant:

```sql
SHOW FULL PROCESSLIST;
```

Programmatic / filterable:

```sql
SELECT id, user, host, db, command, time, state, LEFT(info, 200) AS query
FROM information_schema.processlist
WHERE command <> 'Sleep'                     -- skip idle
  AND time > 1                               -- only stuff running > 1s
ORDER BY time DESC;
```

Key columns:

- `command` — `Query`, `Sleep`, `Connect`, `Binlog Dump`, `Killed`. `Sleep` rows are idle pooled connections, not work.
- `time` — seconds in current state. For `Sleep`, time since last query.
- `state` — fine-grained phase: `Sending data`, `Sorting result`, `Waiting for table metadata lock`, `Locked`, etc.
- `info` — the SQL being executed. Truncated by default in `SHOW`; not truncated in `information_schema.processlist`.

`KILL <id>` (or `KILL QUERY <id>`) terminates a connection or its current statement respectively. Both are **writes** under the skill's safety perimeter — require user confirmation per id.

## `performance_schema` — what's worth querying read-only

**First see whether it collects anything:** `SELECT @@performance_schema;`. MariaDB ships with it off, and on `0` every query below returns no rows and no error, which looks like "nothing is slow" or "nothing is locked". Don't report that. Say that the server doesn't collect it (only a restart with `performance_schema=ON` changes that), and use the [slow query log](#slow-query-log), the processlist and `INNODB_TRX` instead.

### Top digests by total time (the slow-query proxy)

```sql
SELECT schema_name,
       digest,
       LEFT(digest_text, 120)                            AS digest_text,
       count_star                                        AS exec_count,
       ROUND(sum_timer_wait / 1e9, 2)                    AS sum_ms,
       ROUND(avg_timer_wait / 1e9, 2)                    AS avg_ms,
       ROUND(max_timer_wait / 1e9, 2)                    AS max_ms,
       ROUND(sum_rows_examined / GREATEST(count_star,1)) AS avg_examined,
       ROUND(sum_rows_sent     / GREATEST(count_star,1)) AS avg_sent,
       FIRST_SEEN, LAST_SEEN
FROM performance_schema.events_statements_summary_by_digest
WHERE schema_name IS NOT NULL
ORDER BY sum_timer_wait DESC
LIMIT 20;
```

Reading: high `sum_ms` = biggest total time spent; `avg_ms` shows whether it's high-frequency cheap queries or rare expensive ones. `avg_examined` >> `avg_sent` suggests missing indexes.

`digest_text` is the parameterised SQL (literals replaced with `?`). Two queries with different literals collapse to the same digest — that's the point.

The summary is per server start; `TRUNCATE TABLE performance_schema.events_statements_summary_by_digest` resets it, but that's a write — don't run without confirmation.

### Index usage — which indexes are pulling weight, which aren't

```sql
SELECT object_schema, object_name, index_name,
       count_fetch, count_insert, count_update, count_delete
FROM performance_schema.table_io_waits_summary_by_index_usage
WHERE object_schema = '<db>'
  AND index_name IS NOT NULL
ORDER BY count_fetch DESC;
```

`index_name = PRIMARY` shows pk usage; rows with `index_name IS NOT NULL AND count_fetch = 0` are *candidates* for being unused indexes — but only over a representative sample window. Don't recommend a drop based on a fresh server start.

### Lock waits

Who is blocking whom, on MySQL 5.7+:

```sql
SELECT waiting_pid, LEFT(waiting_query, 120) AS waiting_query,
       blocking_pid, LEFT(blocking_query, 120) AS blocking_query,
       wait_age, locked_table
FROM sys.innodb_lock_waits;
```

On every MariaDB, whether `performance_schema` is on or not, and on MySQL 5.7 without access to `sys`:

```sql
SELECT r.trx_mysql_thread_id AS waiting_pid, LEFT(r.trx_query, 120) AS waiting_query,
       b.trx_mysql_thread_id AS blocking_pid, LEFT(b.trx_query, 120) AS blocking_query
FROM information_schema.INNODB_LOCK_WAITS w
JOIN information_schema.INNODB_TRX r ON r.trx_id = w.requesting_trx_id
JOIN information_schema.INNODB_TRX b ON b.trx_id = w.blocking_trx_id;
```

MariaDB 10.6+ has the `sys` view too, but from 11.4 `--safe-updates` refuses it, even with no lock on the server (`ERROR 1104`).

MySQL 8.0 removed `INNODB_LOCK_WAITS`. Without access to `sys`, read `performance_schema.data_lock_waits` and `performance_schema.data_locks` there (all locks, not only the waits). MariaDB and 5.7 don't have these two.

`blocking_query` is `NULL` when the blocker is idle inside an open transaction, the usual case.

Privileges: `PROCESS` for the `information_schema` tables, `SELECT` for the `performance_schema` ones. The `sys` view needs access to `sys` and to what it is built on: from MySQL 8.0 that is both.

### Metadata locks (the `ALTER TABLE` blocker case)

Who is waiting, on every server:

```sql
SELECT id, user, time, state, LEFT(info, 120) AS query
FROM information_schema.processlist
WHERE state LIKE '%metadata lock%';
```

The blocker is a transaction that is still open, often on a connection that sleeps. The oldest ones are the suspects, also on every server:

```sql
SELECT trx_mysql_thread_id AS pid, trx_started, trx_state, LEFT(trx_query, 120) AS query
FROM information_schema.INNODB_TRX
ORDER BY trx_started
LIMIT 10;
```

MySQL 8.0+ can name it. MySQL 5.7 and MariaDB have the table too, but don't fill it by default, so no rows there means nothing:

```sql
SELECT object_type, object_schema, object_name,
       lock_type, lock_status,
       owner_thread_id, owner_event_id
FROM performance_schema.metadata_locks
WHERE owner_thread_id <> sys.ps_thread_id(CONNECTION_ID());
```

To get the SQL behind a thread holding a blocking MDL, join to `performance_schema.threads` → `events_statements_current`:

```sql
SELECT t.processlist_id, t.processlist_user, t.processlist_host,
       LEFT(esc.sql_text, 200) AS sql_text
FROM performance_schema.threads t
LEFT JOIN performance_schema.events_statements_current esc
       ON esc.thread_id = t.thread_id
WHERE t.thread_id IN (<thread_id_from_metadata_locks>);
```

## The `sys` schema (MySQL 5.7+, MariaDB 10.6+)

Built on top of `performance_schema` with friendlier views. While `performance_schema` is off, as on a default MariaDB, the views that read it are empty too; `sys.innodb_buffer_stats_by_table` still works there. Worth knowing:

- `sys.statement_analysis` — same as the digest summary, pre-formatted for reading. Its latencies are text (`1.50 s`, `991.18 us`), so sorting on them gives the wrong order; sort on the raw twin, `sys.x$statement_analysis`. Every `sys` view with formatted times or sizes has an `x$` twin.
- `sys.schema_table_statistics` — per-table read/write/lock stats.
- `sys.schema_unused_indexes` — exactly what it sounds like (caveat: same sample-window warning).
- `sys.innodb_buffer_stats_by_table` — what's hot in the buffer pool.
- `sys.session` — the connections of `information_schema.processlist` with extra columns (latencies, current statement progress). `--safe-updates` refuses it (`ERROR 1104`) on MySQL 5.7, and on MySQL 8.0 and later once more than about 230 connections have been open at the same time since the server started. It refuses `sys.processlist`, the same with background threads, on every MySQL. Use `information_schema.processlist` then, as in the query at the top.

Example:

```sql
SELECT db, exec_count, rows_examined_avg,
       ROUND(total_latency / 1e9, 2) AS total_ms,
       ROUND(avg_latency   / 1e9, 2) AS avg_ms,
       query
FROM sys.x$statement_analysis
ORDER BY total_latency DESC
LIMIT 10;
```

From a shell, put it in single quotes or a `<<'SQL'` heredoc: inside double quotes the shell drops `$statement_analysis`.

MariaDB before 10.6 doesn't ship `sys`; the `performance_schema` queries above work there, if it is on.

## Slow query log

Find its location and threshold:

```sql
SHOW VARIABLES LIKE 'slow_query_log%';     -- on/off, file path
SHOW VARIABLES LIKE 'long_query_time';     -- seconds
SHOW VARIABLES LIKE 'log_output';          -- FILE / TABLE / FILE,TABLE
SHOW VARIABLES LIKE 'log_queries_not_using_indexes';
SHOW VARIABLES LIKE 'log_slow_query%';      -- MariaDB 10.11+: its newer names for the first two
```

- `log_output = 'TABLE'` → entries land in `mysql.slow_log` (queryable):
  ```sql
  SELECT start_time, query_time, lock_time, rows_examined, rows_sent,
         LEFT(sql_text, 200) AS sql_text
  FROM mysql.slow_log
  WHERE start_time > NOW() - INTERVAL 1 HOUR
  ORDER BY query_time DESC
  LIMIT 20;
  ```
- `log_output = 'FILE'` (the common case) → entries land on disk. The `mysql` client can't grep a file — exit to Bash with `Read` / `Grep`. Locations vary: `/var/log/mysql/slow.log`, `/var/lib/mysql/<host>-slow.log`, etc. The variable `slow_query_log_file` has the canonical path.

Cloud-managed MySQL exposes the slow log through provider APIs, not the local filesystem:

- **RDS / Aurora** — `mysql.slow_log` (TABLE output is the only option) plus CloudWatch / `aws rds download-db-log-file-portion`.
- **Cloud SQL** — Cloud Logging only; no `mysql.slow_log` table.
- **PlanetScale / serverless tiers** — usually only via the provider dashboard.

## Replication state (read-only)

### Replica status

| Server                          | Statement (add `-E`)    |
|---------------------------------|-------------------------|
| MySQL 8.0.22+, MariaDB 10.5+    | `SHOW REPLICA STATUS;`  |
| MySQL before 8.0.22, MariaDB before 10.5 | `SHOW SLAVE STATUS;` |

MySQL 8.4 removed the old statement (`ERROR 1064`); 8.0 and every MariaDB still take it. No rows means that this server isn't a replica.

Critical fields:

| MySQL, `SHOW REPLICA STATUS`  | `SHOW SLAVE STATUS`; MariaDB always | Meaning                                      |
|-------------------------------|-----------------------------|------------------------------------------------------|
| `Replica_IO_Running`          | `Slave_IO_Running`          | `Yes` / `No` / `Connecting`. `No` = stuck.            |
| `Replica_SQL_Running`         | `Slave_SQL_Running`         | `Yes` / `No`. `No` with `Last_SQL_Error` set → bad.   |
| `Seconds_Behind_Source`       | `Seconds_Behind_Master`     | Lag in seconds; `NULL` = SQL thread not running.      |
| `Last_IO_Error` / `Last_SQL_Error` | same                  | First port of call when either flag is `No`.          |
| `Retrieved_Gtid_Set` / `Executed_Gtid_Set` | same; MariaDB: `Using_Gtid`, `Gtid_IO_Pos` | GTID-based positions; gaps = unapplied transactions. |

`Seconds_Behind_Source` is a poor lag metric on busy replicas (it measures the SQL thread's clock skew vs the binlog timestamp). For monitoring, prefer GTID set diffs or a heartbeat table; for a one-off "is the replica caught up?", this is fine.

### Connected replicas (from the source)

```sql
SHOW REPLICAS;            -- MySQL 8.0.22+
SHOW REPLICA HOSTS;       -- MariaDB 10.5+
SHOW SLAVE HOSTS;         -- older; gone in MySQL 8.4
```

The source's own binlog position: `SHOW BINARY LOG STATUS;` on MySQL 8.4+, `SHOW MASTER STATUS;` before and on MariaDB. Both need `REPLICATION CLIENT` (MariaDB: `BINLOG MONITOR`).

### Group replication (MySQL only)

```sql
SELECT * FROM performance_schema.replication_group_members;
SELECT * FROM performance_schema.replication_applier_status;
SELECT * FROM performance_schema.replication_connection_status;
```

`MEMBER_STATE` should be `ONLINE` on every node. `RECOVERING` is normal during join; persisting `RECOVERING` is bad.

### GTID positions

MySQL:

```sql
SELECT @@global.gtid_executed AS executed,
       @@global.gtid_purged   AS purged;
```

Useful for "can replica X catch up from binlog?" — if `gtid_purged` on the source moved past where the replica is, the replica needs a fresh dump.

MariaDB's GTIDs are another format and have other variables (`gtid_executed` is an unknown variable there, `ERROR 1193`):

```sql
SELECT @@global.gtid_binlog_pos  AS written_here,
       @@global.gtid_slave_pos   AS replicated,
       @@global.gtid_current_pos AS current_pos;
```

## InnoDB engine status

```sql
SHOW ENGINE INNODB STATUS;
```

One big text blob with sections: `LATEST DETECTED DEADLOCK`, `TRANSACTIONS`, `FILE I/O`, `BUFFER POOL`, `ROW OPERATIONS`. Read selectively; the deadlock and transaction sections are the most actionable. Run it with `-E`, or with `-BNr` to pipe it: the output is one row.
