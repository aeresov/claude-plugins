# Reading `EXPLAIN`

Three forms exist; pick deliberately.

| Form                          | Runs the query? | Output         | Use for                                              |
|-------------------------------|-----------------|----------------|------------------------------------------------------|
| `EXPLAIN FORMAT=TRADITIONAL <stmt>` | No        | Tabular plan   | First-look. Cheap. Shows the *intended* plan.        |
| `EXPLAIN FORMAT=JSON <stmt>`  | No              | Structured JSON, includes cost estimate | Comparing two plan options; reading nested operations |
| `EXPLAIN ANALYZE <stmt>`      | **Yes**         | Iterator tree with actual rows and time | When estimates and reality might differ; MySQL 8.0.18+ |

**Name the format.** A plain `EXPLAIN` prints this table on MariaDB and up to MySQL 8.4, but an iterator tree on MySQL 9.7: one column, with other names than below. `FORMAT=TRADITIONAL` gives the table on all of them.

**Lift the 1,000-row cap before you explain.** With `--safe-updates` the server plans a `SELECT` without its own `LIMIT` as if it said `LIMIT 1000`. It may then show `rows: 1000`, or a range scan where the application gets a full table scan. Unless the real query has a `LIMIT`, reset the cap first in the same invocation:

```sql
SET SESSION sql_select_limit = DEFAULT;
EXPLAIN FORMAT=TRADITIONAL SELECT * FROM orders WHERE created_at > NOW() - INTERVAL 7 DAY;
```

`EXPLAIN ANALYZE`, and `ANALYZE` on MariaDB, need the same line. They then run the whole query, so set the statement timeout too; on MariaDB `ERROR 1104` can stop them.

**On MariaDB `ERROR 1104` also stops an `EXPLAIN` without `ANALYZE`** when a part that has to be worked out first reads more than about a million rows: a subquery with `GROUP BY` in the `FROM` or in an `IN (…)`, such a CTE or view, and from 11.4 also a `= (SELECT MAX(…) …)`. `EXPLAIN` doesn't run the query, so lift that limit for it, in the same invocation and only there:

```sql
SET SESSION sql_select_limit = DEFAULT;
SET SESSION max_join_size = 1000000000000;
EXPLAIN FORMAT=TRADITIONAL SELECT * FROM (SELECT customer_id, COUNT(*) AS n FROM orders GROUP BY customer_id) x WHERE n > 5;
```

**`EXPLAIN` of an `UPDATE`, `DELETE`, `INSERT` or `REPLACE`** fails with `ERROR 1792` in the read-only session the skill opens, although it would change nothing. Explain `SELECT *` with the same tables, `WHERE`, `ORDER BY` and `LIMIT` instead (for `INSERT ... SELECT`, its `SELECT`):

- Keep the `*`. `COUNT(*)` or a single indexed column can be answered from an index alone, which a write can't.
- **If the `WHERE` holds a subquery, explain it a second time** after `SET SESSION optimizer_switch = 'semijoin=off,materialization=off';`, and report both plans. A write may run the subquery once per row (`DEPENDENT SUBQUERY`) where the `SELECT` runs it once: MySQL before 8.0.21 and MariaDB before 11.1 do, and newer servers still can when the write has a `LIMIT` or `ORDER BY`.
- The write's own plan needs the user's confirmation, like a write: with it, `SET SESSION TRANSACTION READ WRITE;` goes in front of the `EXPLAIN` in that one invocation. For a statement that is running right now, see [`EXPLAIN FOR CONNECTION`](#prepared-statement-plans-explain-for-connection).

Plain `EXPLAIN` doesn't run the statement, but the server may evaluate a derived table or a stored function in it while planning, and a function can write. In the read-only session the skill opens, such a write is refused (`ERROR 1792`).

`EXPLAIN ANALYZE` is **not** safe on `UPDATE`/`DELETE`/`INSERT` — it executes them. Only run it on `SELECT` (or a `WITH ... SELECT`). The skill's safety perimeter forbids running it on writes regardless.

MariaDB equivalents: `ANALYZE SELECT <stmt>` (since 10.1) and `ANALYZE FORMAT=JSON SELECT <stmt>`. The output is similar but not identical.

Format: `EXPLAIN` output is wide, so run it with `-E` (one column per line), as every example here. Not `\G`: [MySQL's client from 9.4 refuses it](output-formats.md#vertical-mode--e).

```bash
mysql … -E -e "EXPLAIN FORMAT=TRADITIONAL SELECT u.email, COUNT(*) FROM users u JOIN orders o ON o.user_id = u.id
WHERE u.created_at > '2026-01-01' GROUP BY u.email"
```

## Column-by-column (tabular form)

| Column          | Meaning                                                                                          |
|-----------------|---------------------------------------------------------------------------------------------------|
| `id`            | Step number. Higher `id` = inner; same `id` = same join nest.                                    |
| `select_type`   | `SIMPLE`, `PRIMARY`, `SUBQUERY`, `DEPENDENT SUBQUERY`, `DERIVED`, `UNION`, `MATERIALIZED`        |
| `table`         | Table or alias (or `<subquery2>` / `<derived3>`).                                                |
| `partitions`    | Which partitions are accessed; `NULL` for non-partitioned. Partition pruning success indicator.  |
| `type`          | Access method. See ladder below — the most informative column.                                   |
| `possible_keys` | Indexes the optimizer considered.                                                                |
| `key`           | The index actually chosen. `NULL` = full scan (`type=ALL`) or no index could help.               |
| `key_len`       | Bytes of the index used. Lower than the index's full width = composite-index suffix unused.      |
| `ref`           | What's compared with the chosen index: constants, columns from prior joined tables, `func`.      |
| `rows`          | Estimated rows examined at this step. Cumulative cost = product across rows of the plan.         |
| `filtered`      | `%` of `rows` estimated to survive the `WHERE`. Low filtered + high rows = wasted I/O.           |
| `Extra`         | Extra hints. See below — the second-most-informative column.                                     |

### Type ladder (worst → best)

`ALL` → `index` → `range` → `index_subquery` → `unique_subquery` → `index_merge` → `ref_or_null` → `ref` → `fulltext` → `eq_ref` → `const` → `system`

In practice, target `ref`, `eq_ref`, `range`, or `const`. `ALL` on anything but the smallest table is a full scan. `index` (covering scan of the index, not the table) is sometimes acceptable for very small or covering cases — verify `Extra` says `Using index`.

### `Extra` cheat sheet

| Token                    | Meaning                                                                      |
|--------------------------|------------------------------------------------------------------------------|
| `Using index`            | Covering — index alone satisfies the query. Good.                            |
| `Using index condition`  | Index Condition Pushdown — extra WHERE predicates evaluated at the index level. Good. |
| `Using where`            | Server-side filter after the storage engine returned rows. Often unavoidable. |
| `Using filesort`         | Result was sorted in memory or on disk. ORDER BY isn't covered by the index. |
| `Using temporary`        | Intermediate result spooled to a tmp table (often for GROUP BY/UNION).        |
| `Using join buffer (...)` | Join without index on the inner side; Block Nested Loop or Hash Join.        |
| `Range checked for each record` | Bad sign; per-row planning, very expensive.                              |
| `Impossible WHERE`       | Constant-folded to no rows. The query won't return anything.                 |
| `Select tables optimized away` | Aggregated to a constant without touching tables (e.g. `MIN(indexed_col)`). |

## Antipatterns checklist

When reading a plan, scan for these:

1. **`type=ALL` on a non-tiny table** → no usable index. Either the WHERE doesn't match a leftmost index prefix, or there's no index at all.
2. **`rows` much larger than `rows × filtered`** → low selectivity. The optimizer expects to discard most of what it reads. Often fixable with a better composite index.
3. **`Using filesort` + `Using temporary`** → GROUP BY or ORDER BY without an index-aligned plan. The classic "make this an indexed sort" target.
4. **`Using join buffer (Block Nested Loop)`** → join condition not indexed on the inner side. Add the index.
5. **`DEPENDENT SUBQUERY`** → correlated subquery executed per outer row. Often rewritable as a JOIN.
6. **`key_len` smaller than the chosen index width** → composite index suffix unused. The WHERE doesn't drive the rest of the index columns.
7. **`possible_keys` non-empty but `key=NULL`** → the optimizer rejected every candidate (usually because the predicate isn't selective enough; sometimes because stats are stale — `ANALYZE TABLE` would refresh).
8. **`Extra: Range checked for each record`** → catastrophic; deserves immediate attention.

## `EXPLAIN FORMAT=JSON`

Use when:

- You want the optimizer's cost estimate (`query_cost`) to compare two query rewrites.
- The plan is deeply nested (subqueries / derived tables) and the flat table form is hard to read.
- You want to see things flat-EXPLAIN doesn't show: `used_columns`, `attached_condition`, `index_condition`, `using_join_buffer` details.

```sql
EXPLAIN FORMAT=JSON SELECT ...;
```

Read it top-down; `query_block` → `nested_loop` → per-table sections.

MySQL 9.7 prints another JSON by default, a tree of `inputs` with `operation` and `estimated_total_cost`. `SET SESSION explain_json_format_version = 1;` in the same invocation brings back the one described here (8.4 has the setting too, and starts with 1).

## `EXPLAIN ANALYZE`

```sql
EXPLAIN ANALYZE SELECT ...;
```

Output is an iterator tree (rooted at the top). Each node shows:

- `actual time=<first_row>..<last_row>` — when the first row was produced and when the last one was.
- `rows=<actual>` — actual rows produced.
- `loops=<n>` — how many times this node ran (for inner sides of joins).

Compare against the planner's `rows` estimate; large discrepancies are stale stats or misestimated selectivity.

**`EXPLAIN ANALYZE` runs the query.** It can be slow. It acquires the same locks the query would. Do not run on a write statement; bound a long-running SELECT on a busy table with the server-appropriate session timeout (`max_execution_time` on MySQL, `max_statement_time` on MariaDB), set in the same connection. An added `LIMIT` bounds it too, but can change the plan you came to see. **On MySQL a timeout doesn't make it fail:** it prints the plan with the rows counted so far, exit 0. Pass `--show-warnings`; `Query execution was interrupted` (1317) means the numbers are partial, so raise the timeout or don't use them.

## Cardinality and statistics

```sql
SHOW INDEX FROM <db>.<t>;
```

The `Cardinality` column is the optimizer's estimate of distinct values for each index. Stale stats can make the optimizer pick a worse plan; if `EXPLAIN` looks wrong and stats might be stale, `ANALYZE TABLE <db>.<t>` refreshes them — but that's a write, so it requires user confirmation per the safety perimeter.

## Optimizer trace (debugging "why this plan?")

```sql
SET SESSION sql_select_limit = DEFAULT;   -- unless the real query has a LIMIT
SET SESSION optimizer_trace = 'enabled=on';
EXPLAIN SELECT ...;                       -- fills the trace too, without running the query
SELECT trace FROM information_schema.optimizer_trace;
SET SESSION optimizer_trace = 'enabled=off';
```

Output is a multi-KB JSON tree explaining every consideration: which indexes were rejected and why, the cost model's numbers, range-scan considerations. Heavy reading. Useful when you can't otherwise explain a counterintuitive plan choice.

## Prepared statement plans (`EXPLAIN FOR CONNECTION`)

Sometimes the user's app is running a query with `?` parameters and you can't reproduce its plan because literal values are different.

```sql
-- in the user's session, get connection id:
SELECT CONNECTION_ID();
-- in your session, while their query is running:
EXPLAIN FOR CONNECTION <id>;     -- MySQL 9.7: EXPLAIN FORMAT=TRADITIONAL FOR CONNECTION <id>
```

Read-only — `FOR CONNECTION` doesn't run anything; it inspects the plan currently in use by another session. Requires `PROCESS` privilege. MariaDB has it from 10.9; before that, `SHOW EXPLAIN FOR <id>`.
