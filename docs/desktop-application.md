# Desktop user guide

**Home** walks you through four steps. The workspace has **Analysis**, **Transactions**,
**History** and **Settings** tabs. Turn on **Advanced mode** for training, experiments,
model selection and extra checks. To switch the interface to English, use **Language**
on the home screen or in Settings. Save your work before the workspace reopens.

## From connection to full transaction

1. On **Home**, set up a connection, test it and choose schemas.
2. Enter a new name and click **Create test environment**. Use the source server or another saved test connection. PQO creates a working database and a reference database with the suffix `_base`. It retains the source profile and switches to the working copy.
3. Open **Analysis** on the working copy. Get a prediction, test indexes or compare the original `SELECT` with a highlighted alternative in the adjacent editor.
4. Open **Transactions**, load and parse your SQL, select a `SELECT` and click **Test selected SELECT separately**. Use **Return alternative to transaction** to send the edit back. Confirm and run the complete transaction. Each variant starts on a fresh copy of the reference database.

A standalone query sees the working database without any preceding writes from the
transaction. Returning an alternative preserves the original transaction text. The full
run keeps the original statement order and checks query results, final rows and sequence states.

Click **Home** to the left of the tabs to switch back to the source, reopen the working
copy or view the last result. History has a separate settings panel. PQO excludes the
service database from the copy of the selected schemas. See
[required tools and privileges](connections.md).

Passwords last for one session. After restarting, reenter the password for the active
profile, including a working copy. If the server requires a password to fetch plans,
click **Enter password and retry plans**. This repeats only `EXPLAIN` and preserves
the transaction text. Changing the SQL or connection invalidates the retry.

## Analyze one query

Put a `SELECT` or `WITH` query on the left. The editor on the right holds an independent
alternative. **Quick ML prediction** retrieves `EXPLAIN` without `ANALYZE` and extracts
features from the SQL, plan and catalog without executing the query.

The result includes predicted time, estimated cost and rows, root node and initial
candidates. PostgreSQL cost uses planner units. The probabilities for `NOOP`,
`CREATE_INDEX` and `REWRITE_QUERY` help prioritize trials. Only a measured comparison
can establish a benefit. Structural hypotheses appear separately from measured index
and rewrite results.

An estimate from earlier measurements of the same SQL has its own label. Calibration
depends on the database and model weights. See [database calibration](database-calibration.md).

## Measure an optimization

**Test indexes** executes the `SELECT` and builds trial indexes. The sequential model
considers a bounded number of steps. PQO checks actual index use, timings, minimum
gains and the size budget. Trial changes roll back regardless of the outcome.

Creating the verified set permanently requires a separate action and confirmation.
Check the active database first. A local journal records the exact index names so
rollback removes only those objects. Review size, build time and write impact separately.
An index that speeds up one read can still slow down the overall workload.

For SQL rewrites, use an automatic suggestion or edit the alternative yourself.
Yellow highlights changed lines, green marks insertions and red on the left marks
deletions. Hover to see the old text. Run an explicit comparison to check equivalence.
See [rewrite rules and measurement](sql-rewrite-workflow.md).

Editors, settings and conflicting actions are disabled during an operation. Cancellation
interrupts SQL and returns control after cleanup. If the baseline times out, the displayed
duration is a lower bound.

## Compare transactions

Switch between **SQL**, **Analysis and checks**, **SQL + analysis** and **Detailed report**
to give the editor or results more space. Drag the dividers to resize panels. The app
remembers the layout. In **Rewrite SQL**, expand the editors and use the same control
to restore the test settings.

Parsing, retrieving plans, binding parameters, finding indexes, testing reads and
executing on disposable copies are separate actions. Follow the
[transaction guide](transactions.md) for the full procedure.

Nonrecursive `SELECT` CTEs can feed `INSERT`, `UPDATE FROM` and `DELETE USING`.
Try `NOT MATERIALIZED` for a reused CTE in **Rewrite SQL**. Statement 7 in
`university-cte-transactions.sql` demonstrates the change. See
[CTE restrictions and key checks](transactions.md#nonrecursive-ctes).

For **Overall optimization**, find index candidates and select one or two. Prepare an
alternative in **Rewrite SQL**, then open the comparison. The app fills in the reference
database from the prepared environment. Compare four variants on identical starting data.

| Variant | Change |
| --- | --- |
| Baseline | Original statements |
| Indexes | Selected indexes only |
| SQL | Selected rewrite only |
| Combined | Selected indexes and rewrite |

The main table shows timings, gain and the decision. Expand the details for reads,
writes, index size and build time. Settings collapse after completion. Similar beneficial
variants can tie. Unstable measurements or differences in data block a recommendation.
The comparison JSON contains measurements and checksums and omits source SQL and passwords.

## History and export

**Save to history** applies to regular and deep analysis. The separate service database
stores the source context, prediction, actual measurements, rejection reasons and
tested index steps.

Accepting or rejecting a saved index candidate updates its status only. See
[status transitions and audit records](database-model.md). Structural suggestions
have their own feedback and validation records.

Export history and results as JSON or CSV with a byte order mark. The optional local
rewrite journal contains SQL and timings. Review its contents before sharing exports.
Transaction SQL is excluded from automatic history and training.

## Settings and models

[Source and service connections](connections.md) have separate settings. Only the
service database combines history across sources.

New profiles use the bundled XGBoost `plan-v1`. Existing selections take precedence.
Switching sources keeps the selected model. Advanced mode lets you load compatible
weights or restore the previous set. Missing features indicate a compatibility error.
Never replace them with zeros.

On Windows, the installed app stores local results in
`%LOCALAPPDATA%\PredictiveQueryOptimization\artifacts` and settings in QSettings.
See [models and verification](../models/README.md).
