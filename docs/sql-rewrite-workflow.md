# Test indexes and SQL rewrites

Quick analysis supplies candidates. Before applying a change, run the corresponding
measured check. Prediction scores and structural hypotheses alone cannot establish
that an optimization works.

## Index candidates

The generator considers filters, joins, ordering, keys and `INCLUDE` columns.
It checks coverage against existing indexes. A partial or expression index cannot
automatically stand in for a regular candidate.

**Test indexes** builds trial indexes, collects actual plans and times the query.
PostgreSQL must use the index. The baseline runtime must pass its threshold, and the
improvement must meet both the absolute and relative thresholds. The defaults are
5 ms and 5%. Adjust them in the desktop app. Sequential trials allow up to two steps
within the budget for new indexes.

Trial changes roll back. Permanent creation of a verified set requires a separate
confirmation. PQO records the exact names of indexes it created in a local journal
for rollback. Review build cost, size and write impact separately. The gain shown
here applies to the current SQL.

To list actions and run a trial from the CLI, use

```powershell
.\.venv\Scripts\pqo-index.exe "SELECT flight_id FROM aviation.flights WHERE departure_airport = 'MSQ'"
.\.venv\Scripts\pqo-index.exe --action-index 1 --repetitions 3 "SELECT flight_id FROM aviation.flights WHERE departure_airport = 'MSQ'"
```

The second command executes the query, creates a trial index and rolls it back.

## Compare the two editors

Keep the original SQL on the left. Generate an alternative or type one on the right.
Changed lines are highlighted in place. Hover to see the previous text.

**Verify alternative and time both queries** performs four checks.

1. Validate both statements as supported read-only queries.
2. Compare multisets with `EXCEPT ALL` in both directions, one after the other.
3. Warm up and alternate timed executions within one `READ ONLY REPEATABLE READ` snapshot.
4. Compare the medians against the configured gain thresholds.

A mismatch, timeout or error prevents confirmation. Editing the alternative invalidates
the previous check. Only the verified text can replace the original. Use the restore
action to bring the original back.

> [!NOTE]
> Matching multisets on one snapshot cannot establish equivalence for all possible data
> or guarantee row order. Check duplicates, `NULL`, nondeterministic expressions and
> `LIMIT` with non-unique ordering.

## Automatic rules

| Pattern | Candidate change |
| --- | --- |
| Positive or zero `COUNT(*)` test | Use `EXISTS` or `NOT EXISTS` respectively. |
| Equalities on the same column joined by `OR` | Use `IN`. |
| Inclusive range bounds | Use `BETWEEN`. |
| Inner `ORDER BY` without a result-dependent restriction | Remove the sort. |
| Reused CTE | Try `NOT MATERIALIZED`. |
| Aggregation before a window function | Try `MATERIALIZED`. |
| Eligible nonaggregate `HAVING` condition | Move the condition to `WHERE`. |
| Correlated scalar aggregate | Group rows and use `LEFT JOIN`. |
| Compatible correlated aggregates | Combine them into one grouping. |
| Filtering `INNER JOIN` chain under `DISTINCT` | Use `EXISTS` and retain `DISTINCT`. |
| Positive `IN` subquery in `WHERE` or `HAVING` | Try `EXISTS` after checking qualifiers and shadowed names. Exclude `NOT IN`, projections and `IS NULL` tests. |

Some rules can form a bounded two-step rewrite. Each has eligibility checks in the
[rule registry](../src/pqo/sql_rewrite.py). The generator preserves composite keys
and keeps `COUNT` at zero for absent child rows. It cannot infer the intended business
meaning of `SUM` after a join multiplies rows.

Any rewrite can be slower. An empty list means no supported rule matched this query.
Other optimizations may still exist.

## CLI and examples

```powershell
.\.venv\Scripts\pqo-rewrite.exe --generate-only "SELECT flight_id FROM aviation.flights WHERE departure_airport = 'MSQ' OR departure_airport = 'SVO'"
.\.venv\Scripts\pqo-rewrite.exe "SELECT flight_id FROM aviation.flights WHERE departure_airport = 'MSQ' OR departure_airport = 'SVO'"
```

The first command generates alternatives only. The second runs a measured check.
Try [correlated aggregates](../examples/aviation-shared-aggregates-rewrite.sql),
[filtering joins](../examples/retail-customer-join-chain-rewrite.sql) or an
[index trial](../examples/logistics-index-check.sql) with the matching schemas and data.

Inspect the local journal with `pqo-rewrite-journal`. Learned ranking currently runs
[offline](experiments.md) and leaves the live generator unchanged. For a `SELECT`
inside a transaction, follow the narrower [transaction rules](transactions.md).
