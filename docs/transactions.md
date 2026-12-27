# Analyze and test transactions

The **Transactions** tab separates parsing, estimated plans, candidate generation
and measured trials. A faster individual query can make a transaction slower if
its new index adds enough work to writes. Use the full comparison for a decision.

| Question | Where to start |
| --- | --- |
| What will PostgreSQL plan without running the statements? | [Parsing and plans](#parsing-plans-and-parameters) |
| Could the same index help several reads? | [Read trials](#test-reads-on-a-separate-copy) |
| Do writes, results and final data still agree? | [Replay](#replay-a-transaction-with-writes) · [Supported SQL](#supported-execution-contract) |
| Which session blocks another? | [Concurrent sessions](#two-concurrent-sessions) · [Load testing](#load-testing) |
| Where does the work go? | [Transaction resources](#transaction-resources) |
| Should I use an index, a rewrite or both? | [Overall comparison](#compare-indexes-and-rewrites-together) |

## Parsing, plans and parameters

1. Open a SQL file or paste one `BEGIN … COMMIT` or `BEGIN … ROLLBACK` block.
2. Click **Parse transaction**. This runs locally without connecting to a database or executing statements.
3. For `$1`, `$2` and other placeholders, enter values under **SQL parameters** and apply them locally.
4. Click **Get estimated plans**, then **Find shared indexes without creating them**.

### Transaction modes and savepoints

Both `BEGIN` and `START TRANSACTION` support `READ UNCOMMITTED`, `READ COMMITTED`,
`REPEATABLE READ` and `SERIALIZABLE`, as well as `READ ONLY`, `READ WRITE` and
`[NOT] DEFERRABLE`. Initial `SET TRANSACTION` statements must precede all other
statements. Binding parameters and replacing a query preserve these modes. Each
copy verifies the effective values with `SHOW` and includes them in the report.
Unspecified settings come from the reference database and are transferred to each copy.
PostgreSQL gives `READ UNCOMMITTED` the same visibility as `READ COMMITTED`.
`DEFERRABLE` affects `SERIALIZABLE READ ONLY`. See
[PostgreSQL transaction modes](https://www.postgresql.org/docs/17/sql-set-transaction.html).

`SAVEPOINT`, `ROLLBACK TO [SAVEPOINT]` and `RELEASE [SAVEPOINT]` keep their positions.
Nested and repeated names are allowed. Rollback and release target the latest active
savepoint with that name. Names allow up to 63 ASCII characters. Quoting preserves
case. The parser rejects missing or released references before connecting. These
control statements receive no `EXPLAIN` and do not count as DML.

### What the plan sees

`EXPLAIN` without `ANALYZE` uses the initial database state. A later `SELECT` cannot
see an earlier `UPDATE` in the text at this stage. Costs use PostgreSQL planner units,
not milliseconds. Planning uses its own `READ ONLY REPEATABLE READ` snapshot.
It does not execute the block's transaction modes or savepoints on the source.

### Bind parameters

Number parameters per statement starting at `$1` without gaps, through `$64`.
The transaction can contain up to 128 parameter rows. Supported types are `integer`,
`bigint`, `numeric`, `double precision`, `boolean`, `text`, `date`, `timestamp`,
`timestamptz` and `uuid`. Select `NULL` explicitly. An empty text value stays empty.
Object names cannot be parameters. PQO renders typed literals locally. It neither
issues a server-side `PREPARE` nor tests another session's generic plan.

Editing SQL, parameters or the connection clears stale results. PQO does not
automatically save transaction text or parameter values for training.

## Test reads on a separate copy

Choose a previously prepared test database on the same server. This trial executes
only eligible standalone reads, skipping DML and data-modifying CTEs. It compares
baseline A1, indexed phase B and baseline A2. The index is built before B and rolled
back before the final baseline. An independent connection checks that it is gone.

Check one index or mark up to three candidates to compare singles and pairs.
Both indexes in a pair must be used. A pair must offer an additional benefit to
displace a single index.

Read repetition counts are user-defined weights from 1 to 10,000. The score is a
weighted sum of read medians. To test generalization, use a fresh set of reads.
That test keeps the chosen variant fixed. A good manual result cannot rescue an
unstable initial selection.

The write impact view checks overlap between keys or `INCLUDE` columns and writes.
It reports `repetitions × estimated rows × new indexes` in row-index units.
This is neither latency nor WAL volume. An empty row estimate means unknown.
Triggers and cascades cannot be assumed free. Standalone reads use their own
`READ ONLY REPEATABLE READ` protocol without the original transaction's isolation
and rollback context.

## Replay a transaction with writes

Use a separate laboratory reference database. Explicitly authorize SQL execution
and creation and removal of disposable databases. The role needs `CREATEDB` and the
right to clone the reference. User DML never runs against the source or reference.

First, PQO seals a copy of the reference. Each series starts three new databases
from that snapshot.

| Phase | Execution |
| --- | --- |
| A1 | Original transaction |
| B | Same transaction with one or two selected indexes |
| A2 | Original transaction again to check timing drift |

Each statement runs once in its original position. Reads see earlier writes and
the effects of `ROLLBACK TO`. The final `COMMIT` or `ROLLBACK` comes from the SQL.
`END` and `ABORT` normalize to those commands. After a full rollback, table data
must match the initial state. Two series need the sealed snapshot and six working copies.

The comparison checks identical starting states, every `SELECT` and `RETURNING`
result, affected row counts and final data in every allowed table. Outputs with
`ORDER BY` are compared as sequences. Other outputs are multisets retaining nulls,
types and duplicates. Equivalence is specific to the tested data.

Client elapsed time from `BEGIN` through `COMMIT` or `ROLLBACK` includes execution,
fetching results and control operations. Cloning, full table snapshots and index
builds are measured separately. Identical data does not ensure identical caches
or concurrent activity.

The report includes transaction and per-statement times, build time and disk usage
of trial indexes. For buffer counts, temporary I/O, WAL, operator memory, local
process metrics and calls and timings of supported audit triggers, open
**Transaction resources**. The comparison preserves the specified isolation level.

## Two concurrent sessions

In **Concurrent sessions**, supply independent transaction blocks for A and B
and a schedule. Each session keeps its SQL isolation level. Choose a
[university example](../examples/transactions/university-concurrency.json) for a
write wait, deadlock, repeated read or `SERIALIZABLE` conflict. These use
`pqo_university_unseen`, the `university` schema and a separate laboratory reference.
You can also load SQL files into A and B or send the current transaction to A.

The schedule uses its own syntax. Numbers count statements between the opening
and closing commands, including initial `SET TRANSACTION`, savepoints, rollback
to a savepoint and release.

| Schedule step | Action |
| --- | --- |
| `A 1` | Run statement 1 of A and wait for its result. |
| `B 2 &` | Start statement 2 of B in the background so A can proceed. |
| `WAIT B LOCK` | Wait until PostgreSQL shows that A is blocking B. |
| `WAIT B` | Wait for B's background step to finish. |
| `A END` | Issue the final `COMMIT` or `ROLLBACK` from A's SQL. |

Keep each session's statements in order, without skipping or repeating them. After a
background step, use `WAIT` before the next statement in that session. Include `END`
for both sessions. Limits are 100 schedule steps and 20 statements per session.
The same AST and catalog checks apply as in sequential replay. After validating
the reference catalogs, PQO creates a sealed snapshot and one shared working copy.
Only that copy receives user statements.

A third connection samples `pg_stat_activity` and `pg_blocking_pids` for just the
two managed sessions. The view shows the blocking session, step, wait type and
observation points. The sampled interval may miss brief waits. `WAIT … LOCK`
requires an observed block. If the background statement has already finished,
the scenario stops and explains why.

SQLSTATE `40P01`, `40001`, `55P03` and `57014` indicate a conflict or statement
cancellation. PQO rolls back the failed transaction and skips its remaining steps.
The other session can finish. Failed commits stay failed and there are no automatic
retries. Other errors fail the scenario. See
[PostgreSQL serialization failures](https://www.postgresql.org/docs/17/mvcc-serialization-failure-handling.html).

The report tracks `SELECT` and `RETURNING`, actual modes, each session's outcome,
final table snapshots and sequence states. It stores hashes in place of SQL or raw
rows. Use the export button to save JSON. Compare A/1 and A/2 hashes for repeated
reads. The isolation level determines whether another session's committed changes
are visible.

Set the per-statement timeout between 500 and 10,000 ms. The total budget is
120 seconds. Cancellation interrupts only managed connections. PQO closes them
before verifying name, OID and owner and dropping the copy. It never uses `FORCE`
or terminates unrelated backends.

Session times include scheduled pauses. Use this mode to diagnose a specific
interaction. It cannot establish that isolation levels are equivalent or recommend
lowering isolation. Measure index and rewrite effects separately in sequential replay.

## Load testing

Run the current transaction with bound parameters. Between 2 and 12 clients start
together on one disposable copy. Each executes the requested number of transactions
in sequence, up to 120 total attempts per variant. Compare the original isolation
level with another level. Each variant starts on a fresh copy of the same initial state.

Review `COMMIT` and `ROLLBACK` counts, PostgreSQL errors, completed transactions
per second and p50/p95 client latency from `BEGIN` to completion. Conflicts are
never retried automatically. PQO checks initial table and sequence states and
records the final ones. Consider differences in data and errors alongside latency.
The original SQL stays unchanged.

Each attempt has a statement timeout and a one-second lock timeout. The total budget
is 120 seconds. JSON exports omit SQL text and result rows. PQO verifies cleanup after
completion or cancellation.

Try [retail-concurrent-load.sql](../examples/transactions/retail-concurrent-load.sql)
on `pqo_insert_source` with the separate reference `pqo_insert_index_lab`. Start
with four clients and four attempts each, comparing `READ COMMITTED` with `SERIALIZABLE`.

## Transaction resources

**Transaction resources** runs a normal control and a separate instrumented pass
on fresh copies of the same sealed snapshot. Profile the baseline alone or compare it
with indexes, rewritten SQL or both. One variant requires three databases and a comparison
up to five. A write runs once per copy. PQO never adds an extra `EXPLAIN` execution
to an already executed transaction.

Controls compare `SELECT` and `RETURNING` values, affected row counts, final tables
and sequences. A mismatch stops comparison before instrumentation. On a separate
copy, supported `SELECT`, `INSERT`, `UPDATE` and `DELETE` statements execute through
`EXPLAIN (ANALYZE, BUFFERS, WAL, TIMING OFF, SUMMARY ON, FORMAT JSON)`. With an
eligible user trigger, `TIMING ON` captures trigger timings. Control statements
including `BEGIN`, `SET TRANSACTION`, savepoints and `COMMIT` or `ROLLBACK` run as
written. Each profile is checked against its control for initial and final states,
sequences, transaction modes and the output counts of `SELECT` and `RETURNING`.

`EXPLAIN` does not return the result values. Only the normal runs can establish that
those values match. For DML without `RETURNING`, PQO does not infer a modified row
count from root `Actual Rows`. It retains selected counters and avoids automatically
saving full JSON plans with predicates and literals.

### Interpret the counters

| Metric | What it measures |
| --- | --- |
| Shared and local hits, reads, dirtied and written blocks | Buffer operations. Repeated accesses count again and a read need not reach physical storage. |
| Temporary reads and writes | Temporary block traffic converted with the actual `block_size`. This can exceed the size of the files. |
| WAL records, full-page images and bytes | Work by instrumented plans. Excludes commit, index builds, control reads and unrelated connections. |
| Operator memory | Largest value reported by any one sort or hash operator. This excludes concurrent totals, backend memory and transaction-wide peak RAM. |
| `EXPLAIN` time | Includes instrumentation. Use ordinary client timings to assess speedup. |

For a direct local TCP connection, PQO verifies which PostgreSQL process owns the
session. During normal execution from `BEGIN` through completion, it collects that
process's user and system CPU time and samples RSS about every 10 ms. RSS includes
resident shared pages. Brief peaks between samples may be missed. Process metrics
are unavailable for remote PostgreSQL, separate containers and inaccessible processes.
Plan counters remain independent of process access.

Root counters already include child work. PQO sums only roots of different statements,
including work later undone by `ROLLBACK TO`. It takes the maximum for memory. A dash
means unavailable. See [EXPLAIN](https://www.postgresql.org/docs/17/sql-explain.html)
and [sort and hash statistics](https://www.postgresql.org/docs/17/using-explain.html).

### Reproduce a spill

Normal and instrumented copies share the same `work_mem`. Inherit the actual value
from the reference or specify 64–65,536 KiB for diagnosis. This leaves the source
and reference settings intact. The profiler uses UTC, ISO, `jit=off` and `parallel=0`.
Control snapshots warm pages. These isolated diagnostics are excluded from training
and do not alter the regular comparison decision.

Run [retail-resource-profile.sql](../examples/transactions/retail-resource-profile.sql)
on `pqo_insert_source` with `retail` and a separate reference. Try `OR` → `IN` on
statement 6 and `incoming(warehouse_id) INCLUDE(quantity)` for the index. At 64 KiB
the final sort spills to disk on the fixture. Raise `work_mem` to inspect operator
memory. Change the final `COMMIT` to `ROLLBACK` to test full rollback.

## Supported execution contract

| Limit | Supported range |
| --- | --- |
| SQL block | `BEGIN` or `START TRANSACTION` through `COMMIT` or `ROLLBACK`, up to 20 statements and 50,000 characters |
| Workload | Reads with `INSERT`, `UPDATE` or `DELETE`, or an explicitly `READ ONLY` transaction with reads |
| Tables | Up to eight direct sources per `SELECT`, one write target, up to eight sources for `INSERT SELECT` and seven for `UPDATE FROM` or `DELETE USING`. Qualify each table with an allowed schema. |
| Writes | `INSERT VALUES` up to 100 rows, `DEFAULT VALUES` or direct `SELECT` with explicit or implicit columns. `UPDATE` and `DELETE` require `WHERE` and may include `FROM` or `USING`. |
| Insert conflicts | `DO NOTHING` or `DO UPDATE SET … [WHERE …]` with plain columns or `ON CONSTRAINT` for an immediate primary or unique key |
| Catalog | 1–8 permanent heap tables with primary keys and supported built-in types |
| Size | Reference up to 256 MiB. Snapshot up to two million rows and 256 MiB. |
| Statement output | Up to 10,000 rows and 8 MiB in comparison format |
| Trials | 1–3 series, total 300 seconds, statement timeout up to 30 seconds, lock timeout one second |
| New indexes | Up to two, at most 64 MiB combined |

### Joins and unsupported constructs

`SELECT` supports `INNER JOIN` and `LEFT [OUTER] JOIN`. An explicit `ON` must equate
columns of the new table with an earlier source. Qualify the columns with source
names or aliases. Connect the parts of a composite key with `AND`. PQO keeps all
conditions. Chains, self joins with distinct aliases, filtering, grouping and allowed
aggregates are supported. Result checks preserve duplicates and nulls. Reads see
preceding writes.

Execution excludes cross, right, full and natural joins, `JOIN … USING`, non-equality
joins, `LATERAL`, recursive or modifying CTEs and arbitrary subqueries. Other exclusions
include unknown functions, nondeterministic expressions, `OVERRIDING`, `MERGE`,
`SELECT INTO`, row locks, arbitrary `SET` or `SET SESSION`, `SNAPSHOT`, `CHAIN` and
prepared transactions. PQO rejects DML in `READ ONLY` and preserves a final rollback.

### Joined writes

`UPDATE … FROM` and `DELETE … USING` allow up to seven direct sources including
self joins with distinct aliases, comma lists and inner or left joins. Connect each
new source to earlier ones with column equalities joined by `AND` in `ON`. Mandatory
equalities in `WHERE` must connect all sources to the target. Only the target receives
writes. Other sources contribute index candidates without being counted as writes.

For `UPDATE`, catalog checks must prove at most one source combination per target row.
Every source must be bound by its complete immediate `PRIMARY KEY` or `UNIQUE` key
to the target, already determined sources or constants. Include all composite key
parts. `INCLUDE` columns do not establish uniqueness. An `OR`, computed key, deferred
uniqueness or circular equality cannot prove the match. A left join's `ON` can constrain
only its right source. If proof fails, PQO refuses before cloning even if the current
rows happen to be unique. It never picks an arbitrary row or adds `DISTINCT` or `LIMIT`.

`DELETE` allows multiple matches if `RETURNING` is absent or uses only the deleted
row. Returning source columns requires the same uniqueness proof. Plain `RETURNING *`
includes `FROM` or `USING` columns. Use `RETURNING target.*` for the target only.
PQO compares returned rows as multisets and checks final data and sequences after
the full transaction. It retains isolation level, statement order, `DEFAULT`, savepoints
and the selected read replacement.

Try [university-joined-writes.sql](../examples/transactions/university-joined-writes.sql)
and [retail-joined-dml-savepoints.sql](../examples/transactions/retail-joined-dml-savepoints.sql).

### Defaults and insert sources

Constant defaults, omitted values or columns, `DEFAULT VALUES` and individual
`UPDATE … SET column = DEFAULT` assignments are supported. The audit checks only
defaults that can run. An unused `DEFAULT now()` or user function in the schema
does not block an explicit-value update. Invoked time, random or user functions
are rejected before cloning. PQO never substitutes constants to force a match.

`INSERT SELECT` allows direct reads, inner and left joins, filters, approved expressions,
`DISTINCT`, grouping, aggregates, `ORDER BY` and `LIMIT` with ordering. The source
may read the target itself. Sequential execution preserves the server's statement
snapshot and visibility of earlier writes. Selecting constants without `FROM` is valid.
Nonrecursive read CTEs and predicate subqueries are allowed. Scalar subqueries,
`UNION` and `LATERAL` are excluded.

### Nonrecursive CTEs

A top-level `WITH … AS (SELECT …)` may precede `SELECT`, `INSERT`, `UPDATE` or
`DELETE`. A statement may use eight definitions and 64 source references, including
chains and repeated references. CTE bodies use the same expression allowlist and
direct inner or left joins. They may include filters, aggregates, `GROUP BY`,
`DISTINCT`, `ORDER BY` and `LIMIT`. Name computed outputs with `AS` or supply a
complete list of CTE column names. Stars expand in catalog order.

A CTE can see only earlier definitions. Qualify physical tables with an allowed schema.
CTEs cannot be write targets. Recursion, forward references, nested `WITH`, modifying
bodies, window functions and arbitrary subqueries are excluded. Execution keeps
`MATERIALIZED` or `NOT MATERIALIZED` as written without expanding the CTE inline.

For `UPDATE FROM` and source columns in `RETURNING`, a CTE retains a provable key
only by projecting a complete immediate key from one source. Filtering and renaming
are allowed. Joins and grouping do not establish uniqueness. Global aggregation
without `GROUP BY` and `SELECT` without `FROM` produce at most one row. When a
unique match is required, losing the key stops the trial before copying.

An outer predicate can suggest an index only through a direct projection of one
physical source without a materialization, `LIMIT` or `DISTINCT` barrier. Other filters
stay in their own scope. PQO never targets a CTE with `CREATE INDEX`. For a reused CTE
without `LIMIT`, test `NOT MATERIALIZED` in the complete transaction, including the
four-way comparison.

Examples include [university-cte-transactions.sql](../examples/transactions/university-cte-transactions.sql)
and [retail-cte-savepoints.sql](../examples/transactions/retail-cte-savepoints.sql).

### Predicate subqueries

`WHERE` and `HAVING` allow `EXISTS`, `NOT EXISTS`, `IN` and `NOT IN` subqueries.
These can correlate with an outer `SELECT`, `UPDATE` or `DELETE` and use earlier
CTEs, chains of inner or left joins and supported aggregates. Limits per statement
are 16 subqueries, three nesting levels and 64 source references. Each `SELECT` has
up to eight direct sources. `IN` compares one value with one output column.
`EXISTS` allows `LIMIT` without ordering, including `LIMIT 0`.

Catalog resolution respects scope. A local alias hides an outer one. A CTE cannot see
aliases in the main statement. A nested aggregate cannot establish uniqueness of the
outer CTE. Index candidates respect inner sources and alias boundaries. PQO preserves
`NOT IN` because nulls in the set affect its result. See
[PostgreSQL subquery expressions](https://www.postgresql.org/docs/17/functions-subquery.html).

For a positive `IN` filter or filtering `INNER JOIN` with `DISTINCT`, PQO can propose
`EXISTS`. Full replay compares every read and `RETURNING` result, final tables and
sequences while preserving DML order, savepoints, isolation and block completion.
Unsupported forms include subqueries in projections, `SET`, `RETURNING` or `ON CONFLICT`,
tuple comparisons, scalar subqueries and arbitrary derived tables in `FROM`.

- [retail-predicate-savepoints.sql](../examples/transactions/retail-predicate-savepoints.sql) uses `pqo_insert_source` and `retail` with a separate reference. Try `JOIN` → `EXISTS` on statement 8 and `IN` → `EXISTS` on statement 9.
- [university-predicate-transactions.sql](../examples/transactions/university-predicate-transactions.sql) uses `pqo_university_unseen` and `university`. Try replacements on statements 7 and 8.

### Insert column mapping and row order

Output columns map to target columns by position. The catalog resolves `*` and
`alias.*` without executing the query. Unknown sources and incorrect column counts
fail before cloning. Omitted columns invoke defaults. Explicit `NULL` stays null.
Potential defaults are audited even for an empty source. A false `WHERE` cannot
authorize an arbitrary function.

PQO preserves the source ordering clause. Without a unique `ORDER BY`, a different
plan can assign generated IDs to different rows. Even if business projections and
sequence consumption agree, a mismatch in final data prevents a recommendation.
Passing one trial cannot guarantee stable ordering under future plans. See
[PostgreSQL row ordering](https://www.postgresql.org/docs/17/queries-order.html).

The 10,000-row limit on changed or returned rows is checked after execution on the
disposable copy. PQO never injects a `LIMIT` to truncate the original query. Exceeding
the cap stops the trial and triggers cleanup. A source table can receive a trial
index without being counted as a write target.

### UPSERT

`INSERT` supports `ON CONFLICT DO NOTHING` and `DO UPDATE` with individual assignments,
target table or alias references, `EXCLUDED`, optional `WHERE` and `RETURNING`.
Specify one to eight plain columns or `ON CONSTRAINT` naming an immediate primary
or unique constraint. `DO NOTHING` may omit the target.

Before cloning, PQO checks the catalog for a suitable full unique index. `INCLUDE`
columns are excluded from uniqueness. Composite keys, ordinary nullable unique keys
and `NULLS NOT DISTINCT` retain PostgreSQL semantics. Partial or expression targets,
special operator classes or collations, deferred arbiters, tuple `SET` assignments
and internal deferred uniqueness triggers are unsupported. PQO does not split
conflicting rows in one `VALUES` list to avoid a PostgreSQL error. An error stops
the trial and triggers cleanup.

Defaults are checked on both the proposed row and the update path. Neither a skipped
conflict nor a currently false filter permits an arbitrary default function.
`RETURNING` contains only inserted or updated rows. No output after `DO NOTHING`
or a false `WHERE` is valid. See [INSERT](https://www.postgresql.org/docs/17/sql-insert.html).

The candidate list flags potential key and `INCLUDE` changes on the update path.
Unknown branch costs remain unknown. The full command time counts toward the workload.
The app does not split the count into separate insert and update totals.

### Identity columns and sequences

`serial`, `GENERATED ALWAYS AS IDENTITY` and `GENERATED BY DEFAULT AS IDENTITY`
require owned integer sequences with `CACHE 1` and `NO CYCLE`. Up to 32 sequences
are allowed across the checked tables. Shared, external and unowned sequences,
explicit `nextval` or `setval` in user SQL and other cache settings are excluded.
`ALWAYS` remains in effect. Invalid explicit inserts end the trial without a recommendation.

PQO compares configuration, `last_value` and `is_called` before and after each run.
Reports store checksums in place of issued numbers. `ROLLBACK` and `ROLLBACK TO`
restore rows but cannot undo `nextval`. Final numbers may differ from the starting
numbers. Final states must agree across A1, B and A2. The reference counters are
neither reset nor consumed. All phases inherit sequences from one sealed snapshot.
See [PostgreSQL sequences](https://www.postgresql.org/docs/17/functions-sequence.html).

### Schema restrictions and audit triggers

The checked schemas exclude generated columns, user-defined types and collations,
partitioning, inheritance, rules, check and exclusion constraints, cascading or
external foreign keys and nonstandard indexes. Ordinary primary and unique keys and
internal `NO ACTION` or `RESTRICT` foreign keys are supported. Extensions other than
`plpgsql`, event triggers and subscriptions block replay. Review the
[execution guard](../src/pqo/transaction_replay_guard.py). Only use this bounded
runner with a trusted test database. It cannot sandbox arbitrary SQL.

Supported user triggers are single-event PL/pgSQL row triggers for `AFTER INSERT`,
`AFTER UPDATE` or `AFTER DELETE`. The body must contain a single insert into another
checked table and `RETURN NULL`. Name the columns explicitly and supply values
from `OLD`, `NEW` or simple string constants. Snapshots include the audit table.
`WHEN` conditions, chains of user triggers and `SECURITY DEFINER` are rejected.

### Row-level security and procedures

For RLS tables, use `SET LOCAL ROLE role_name` once after any initial `SET TRANSACTION`.
Grant the role ordinary privileges on the required laboratory schemas and tables.
Assign table grants separately after transferring an environment. PQO rejects
`SUPERUSER`, `BYPASSRLS` and roles that effectively bypass the policy. The laboratory
account must be able to assume the role and see every row for initial and final
checks. Policies may compare columns to constants or `CURRENT_USER`. Subqueries
and user functions in policies are unsupported. Standalone read trials cannot
use `SET LOCAL ROLE`. Test the complete transaction under the role.

`CALL schema.procedure()` supports a single SQL procedure without arguments,
`SECURITY DEFINER` or local settings. Its `BEGIN ATOMIC` body must contain one
supported write to a checked table. Updates and deletes must filter by every
primary key column. PQO checks data before and after replay. There is no `EXPLAIN`
for `CALL`. Its write contributes to client time and final state while plan counters
remain unavailable.

### Retail fixtures

Use the source in the connection profile and the separate reference for replay.
The setup commands create new databases without replacing existing ones. Each
fixture uses the `retail` schema.

| Example | Create with | Source and reference |
| --- | --- | --- |
| [Defaults and savepoints](../examples/transactions/retail-defaults-savepoints.sql) | `.venv\Scripts\python.exe -m pqo.unseen_database create-defaults` | `pqo_defaults_source` and `pqo_defaults_index_lab` |
| [Upsert](../examples/transactions/retail-upsert-savepoints.sql) | `python -m pqo.unseen_database create-upsert` | `pqo_upsert_source` and `pqo_upsert_index_lab` |
| [Insert from a query](../examples/transactions/retail-insert-select-savepoints.sql) | `python -m pqo.unseen_database create-insert-select` | `pqo_insert_source` and `pqo_insert_index_lab` |

- The defaults example starts with 60,000 orders and covers serial, identity, `DEFAULT`, savepoints and replacing a read.
- The upsert example starts with 30,000 stock records. It inserts, skips a duplicate, increases stock, exercises a false filter, rolls back an update to a savepoint and offers a rewrite. Phase checks account for sequence numbers consumed during conflicts.
- The insert-select example starts with 50,000 input rows and one target row. It changes the source, inserts or updates 1,000 joined items, undoes a trial bulk update and checks a read. The candidate on `retail.incoming(warehouse_id)` helps test reads of the source.

Sequential trials use one user session at a time. They verify the effective isolation
mode for that run without simulating arbitrary concurrency, outside locks or write skew.
SQLSTATE `40001` or `40P01` stops the check without retry or recommendation. A user
savepoint does not automatically catch SQL errors. Client-side error handling branches
are outside replay.

## Workload decision

The default requires two complete series. Set thresholds before starting.
In each series the total gain must reach both 5 ms and 5% by default.
Additional checks apply independently.

- A regression exceeding both 2 ms and 10% in reads, DML or any statement blocks a recommendation.
- A1/A2 drift or cross-series drift exceeding both 2 ms and 20% makes the evidence unreliable.
- Indexes must fit the size budget both before and after writes.
- All results, states and cleanup must be verified.

| Status | Meaning |
| --- | --- |
| `recommended` | All criteria passed for this measured workload. |
| `not_recommended` | Measured performance or size failed the criteria. |
| `inconclusive` | Evidence was insufficient or unstable, an error occurred, the trial was canceled or cleanup was unverified. |

One series is diagnostic only. A successful CLI exit can still report a negative
decision. This mode applies no permanent changes to the source.

## Rewrite SQL inside a transaction

Under **Rewrite SQL**, generate alternatives, choose a single `SELECT` or the entire
transaction and edit the right-hand pane if needed. The automatic full variant
combines local read rewrites with `OR` → `IN` and range → `BETWEEN` in the `WHERE`
clauses of `UPDATE` and `DELETE`. It preserves statement positions and types,
`SET`, `RETURNING`, parameter bindings and transaction boundaries. A manual full
alternative goes through the same structural checks and replay on copies.

Single-query options include `OR` → `IN`, inclusive range → `BETWEEN`, removing an
inner `ORDER BY` without `LIMIT` or `OFFSET` and moving an eligible `HAVING` filter.
Only this mode also permits one `SELECT` in `FROM` beneath an outer aggregate, with
two query levels and one physical table. That derived table cannot be combined with
a join. A flat query with inner or left joins can be replaced under the same rules
and full replay checks.

A read CTE without `LIMIT` may qualify for `NOT MATERIALIZED`. Positive `IN` filters
and filtering inner joins under `DISTINCT` may qualify for `EXISTS`. PQO never
automatically rewrites `NOT IN`. Arbitrary subqueries and other changes to write
statements remain excluded.

A manual single-query replacement must retain all physical tables and their occurrence
counts, outer `ORDER BY` and `LIMIT`. Other statements stay in their original positions.
A1 and A2 execute the original block. B executes the replacement without new indexes.
Compare every intermediate result and the final data before applying the same workload
decision rules. A standalone check before any writes cannot establish this behavior.

## Compare indexes and rewrites together

Send one or two selected index candidates and the prepared SQL alternative to
**Overall optimization**. PQO preserves isolation, savepoints and the original
`COMMIT` or `ROLLBACK`.

PQO checks the reference and creates one sealed snapshot closed to ordinary connections.
Each execution starts on a fresh copy. Each series interleaves three changes
(indexes, rewrite, both) with the original transaction. The order is fixed in advance
and changes between series. Neighboring variants share a baseline measurement.
Each copy executes the transaction once. The total limit is 600 seconds. Individual
commands and DDL retain their own time limits.

| Two-series configuration | Executions | Databases including the sealed snapshot |
| --- | --- | --- |
| Default | 14 | 15 |
| Five runs per phase | 70 | 71 |

With five runs per phase, PQO repeats the seven-run order five times in each series.
For every metric it takes separate medians for A1, B and A2 within that series.
The baseline is the mean of the two control medians. Drift, regression and gain checks
still apply. PQO verifies results, final data, modes and cleanup for every copy and
keeps every raw timing in the report.

Each variant must pass checks for results, `RETURNING`, final rows, sequences,
modes, drift, write regressions and index size. The starting states and baseline
results must also agree across all variants. A shared error, cancellation or unverified
cleanup prevents a winner. The combined variant cannot hide incorrect results from
indexes or rewriting alone.

Only variants passing all checks are eligible. If several pass, the leader must beat
the others by both thresholds in every series. Otherwise the report lists multiple
useful options without choosing one. This comparison covers a specific snapshot and
workload. It does not establish statistical significance or predict concurrent
production traffic.

The first row gives the median of all baseline executions. Each variant's gain uses
its neighboring baseline runs, so recalculating it from the first row can give a
different percentage. Transaction timing excludes index builds and cloning.
Export the full report as JSON.

Try [university-four-way-optimization.sql](../examples/transactions/university-four-way-optimization.sql).

## Cancellation and cleanup

PQO removes only databases created by the current invocation after verifying exact
name, OID and owner. Cleanup never uses name patterns, `FORCE` or termination of
unrelated connections. Normal cancellation waits for cleanup. Each `CREATE` or `DROP`
can take up to 30 seconds to time out. DDL cleanup has a separate budget unaffected
by the measured query timeout.

`artifacts/disposable-recovery` records copy ownership without SQL or row values.
After a crash, compare remaining databases against this journal manually.
PQO never automatically drops databases from an old journal. Unverified cleanup
blocks a positive decision.

## More examples

Browse [transaction examples](../examples/transactions) and follow the
[test environment setup](testing.md). The [join example](../examples/transactions/university-join-replay.sql)
uses `pqo_university_unseen` with the separate `pqo_university_index_lab` reference.
Select `enrollments(student_id)` among the candidates and run it on copies.
In **Rewrite SQL**, try `OR` → `IN` on statement 2. Measure the effect before deciding.

For modes and savepoints, try the [mixed transaction](../examples/transactions/university-isolation-savepoints.sql)
and [SERIALIZABLE READ ONLY DEFERRABLE](../examples/transactions/university-readonly-serializable.sql).
