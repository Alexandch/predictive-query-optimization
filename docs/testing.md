# Testing PQO

## Unit tests

From the repository root in PowerShell, run

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider
```

PostgreSQL integration tests are opt-in. A skipped group has not passed integration
testing. Parser, model, UI and recommendation policy tests can run without those groups.

## Prepare a local test server

```powershell
docker compose up -d --wait
```

Use a dedicated trusted instance with the seeded `query_optimizer` database and
[environment variables](connections.md). Tests ignore desktop profiles. A role with
`CREATEDB` is required for tests that create temporary databases.

University tests also require `pqo_university_unseen` and `pqo_university_index_lab`.
If they do not yet exist, run

```powershell
.\.venv\Scripts\python.exe -m pqo.unseen_database create
.\.venv\Scripts\python.exe -m pqo.transaction_index_trial create-university-lab
```

These commands create new databases. The second clones the prepared source, so active
connections to it may prevent creation.

## Integration groups

| Set to `1` | Coverage |
| --- | --- |
| `PQO_INTEGRATION_TESTS` | Basic PostgreSQL access, data collection and index checks |
| `PQO_UNIVERSITY_TESTS` | Plans and candidates on the university fixture |
| `PQO_TRANSACTION_TRIAL_TESTS` | Measured `SELECT` trials on a separate copy |
| `PQO_DISPOSABLE_REPLAY_TESTS` | Ordered execution and cleanup on disposable databases |
| `PQO_STATUS_INTEGRATION_TESTS` | Status procedure, auditing and concurrency |
| `PQO_CONNECTION_INTEGRATION_TESTS` | Separate connections, history and copies with `pg_dump` and `pg_restore` |

To run all groups after setup, use

```powershell
$env:PQO_INTEGRATION_TESTS = "1"
$env:PQO_UNIVERSITY_TESTS = "1"
$env:PQO_TRANSACTION_TRIAL_TESTS = "1"
$env:PQO_DISPOSABLE_REPLAY_TESTS = "1"
$env:PQO_STATUS_INTEGRATION_TESTS = "1"
$env:PQO_CONNECTION_INTEGRATION_TESTS = "1"
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider --maxfail=1
```

`scripts/verify.ps1` starts Docker, enables only `PQO_INTEGRATION_TESTS` and checks
the bundled models. Enable the remaining five groups separately.

## End-to-end transaction checks

```powershell
.\.venv\Scripts\python.exe -m pqo.transaction_acceptance --output artifacts\transaction-acceptance --confirm-trusted-laboratory-server
```

Choose a new output directory. The runner creates fixtures and disposable databases
across three schemas. It checks indexes, `SELECT` replacement, mismatched results,
cancellation and cleanup. A valid run can conclude that a change offers no measurable
benefit. See [execution modes and limits](transactions.md).

## Desktop checks

Load Qt and the models without analyzing SQL.

```powershell
.\.venv\Scripts\python.exe -m pqo.desktop --smoke-test
```

For a clean profile, run the SSL fixture with two sources, a service database and a
read-only role.

```powershell
.\.venv\Scripts\python.exe scripts\clean_profile_acceptance.py --postgres-bin "C:\Program Files\PostgreSQL\18\bin" --openssl "C:\Program Files\Git\mingw64\bin\openssl.exe" --output C:\Temp\pqo-clean-check --confirm-local-laboratory
```

Supply your installed PostgreSQL binaries and a new output directory with an ASCII
path. Use `--executable` for the packaged EXE or omit it to run from source.
The test covers SSL, initial launch and restart, profiles, history, service database
outage, a read-only role, rewrites and preservation of existing settings. It stops
its own cluster, leaves a report and connects only to its own servers.

This local test also maps a session to a live PostgreSQL server process and samples
CPU and RSS. Install `psutil` from the `desktop` or `dev` group. Remote servers and
other machines require separate tests.

[Desktop builds](../.github/workflows/desktop-platforms.yml) runs the full unit suite
on Linux and SQL, prediction and transaction checks on macOS. Each platform then runs
the packaged app with `--smoke-test` and saves the archive. Offscreen checks verify
interface and model loading. For native Windows events, use `QT_QPA_PLATFORM=windows`
and follow [Windows packaging](windows-packaging.md).

## Native workflow tests

> [!IMPORTANT]
> Use a new `PQO_SETTINGS_FILE` and a separate `PQO_APP_DATA_ROOT` for every native
> test. Never use your working profile. These tests execute writes on their own copies.

`--workflow-smoke-test` follows **Home → connect → create reference and working
databases → compare a SELECT → return the alternative → replay the full transaction**.

- Prepare `pqo_insert_source` with `python -m pqo.unseen_database create-insert-select`. Only that known synthetic source is accepted. Select `retail` and install the PostgreSQL client tools.
- Set `PQO_WORKFLOW_COPY_CONFIRMED=1` explicitly and use the isolated paths above.
- The runner removes seven disposable databases. It retains two prepared `pqo_wflow_*` databases for independent verification and records exact names, OIDs and owners. Check all three identifiers before removing either database.

For a broader UI test from source, run

```powershell
.\.venv\Scripts\python.exe scripts\workflow_acceptance.py --output artifacts\workflow-acceptance --confirm-local-laboratory
```

This script requires trusted local PostgreSQL, `CREATEDB`, client tools and a new output
directory. It creates databases for retail, logistics and university. It clicks through
environment setup, prediction, measured index trials, shared index selection and rewriting
in a native Qt window. It checks statement order, resulting data, unchanged source and
settings, cancellation after a write and removal of its databases.

A standalone `SELECT` that matches on initial data must be rejected if it differs after a
preceding `UPDATE`. Thresholds are set before measurement and unstable runs cannot produce
a recommendation. The output contains JSON reports, SQL examples and screenshots.
Use the built-in smoke scenarios to test the installed EXE separately.

### Four-way comparison

Add `--matrix` for **Overall optimization**. Two series use one sealed snapshot,
four variants, 14 executions and 15 disposable databases. Compare all statement
results and final rows against manually calculated expectations. Use `--domain retail`
to rerun just that schema. With `--workflow-smoke-test`, set `PQO_SMOKE_OPTIMIZATION=1`
to add the same comparison after the normal workflow. The synthetic source, separate
paths and explicit copy confirmation are still required.

### Replay and rewrite fixtures

Pick one mode and one fixture below. Disable the other fixture selectors.

| Mode | Required settings |
| --- | --- |
| `--transaction-replay-smoke-test` | `PQO_REPLAY_COPY_CONFIRMED=1` and `PQO_REPLAY_REFERENCE` set to the reference database |
| `--transaction-select-rewrite-smoke-test` | `PQO_SELECT_REWRITE_COPY_CONFIRMED=1` and `PQO_SELECT_REWRITE_REFERENCE` set to the reference database |

| Selector | Source / schema | Reference | Fixture setup or example |
| --- | --- | --- | --- |
| `PQO_SMOKE_JOIN_REPLAY=1` | `pqo_university_unseen` / `university` | `pqo_university_index_lab` | `university-join-replay.sql` |
| `PQO_SMOKE_ISOLATION_REPLAY=1` | `pqo_university_unseen` / `university` | `pqo_university_index_lab` | `university-isolation-savepoints.sql` |
| `PQO_SMOKE_DEFAULTS_REPLAY=1` | `pqo_defaults_source` / `retail` | `pqo_defaults_index_lab` | `python -m pqo.unseen_database create-defaults` |
| `PQO_SMOKE_UPSERT_REPLAY=1` | `pqo_upsert_source` / `retail` | `pqo_upsert_index_lab` | `python -m pqo.unseen_database create-upsert` |
| `PQO_SMOKE_INSERT_SELECT_REPLAY=1` | `pqo_insert_source` / `retail` | `pqo_insert_index_lab` | `python -m pqo.unseen_database create-insert-select` |

Allow only the listed schema. For the university reference, set
`PQO_REPLAY_REFERENCE=pqo_university_index_lab` or
`PQO_SELECT_REWRITE_REFERENCE=pqo_university_index_lab`. The isolation fixture checks
effective `REPEATABLE READ` and preservation of `ROLLBACK TO` for both modes.
Defaults tests compare rows, issued IDs and sequence states across all six phases.
The insert-select modes use six fresh copies of the same sealed snapshot to test
a source index or standalone query replacement while keeping `INSERT SELECT` intact.

### Additional workflow scenarios

Use `--workflow-smoke-test` with the isolated insert-select fixture and the same
confirmation as above. Verify the source, results, sequence numbers and cleanup.
The working database and reference remain available for independent checks.

| Selector | Expected behavior |
| --- | --- |
| `PQO_SMOKE_JOINED_DML=1` | `retail-joined-dml-savepoints.sql` runs `UPDATE FROM`, `INSERT SELECT` with UPSERT, `DELETE USING` inside a rolled-back savepoint and a replacement for statement 8. |
| `PQO_SMOKE_AUTH_RECOVERY=1` | Recover from an authentication failure on an isolated profile and retry estimated plans. |
| `PQO_SMOKE_CTE=1` | `retail-cte-savepoints.sql` compares `MATERIALIZED` and `NOT MATERIALIZED` for statement 8, then verifies the replacement across writes and rollback. |
| `PQO_SMOKE_PREDICATES=1` | `retail-predicate-savepoints.sql` tests statement 8 alone, then replaces a join with `EXISTS` across writes, UPSERT, a savepoint and rollback. |

Add `PQO_SMOKE_OPTIMIZATION=1` for the four-way comparison in the joined DML, CTE
and predicate scenarios.

## Transaction regression coverage

The following suites live in [tests](../tests). Enable `PQO_DISPOSABLE_REPLAY_TESTS=1`
for disposable PostgreSQL runs. The authentication suite uses `PQO_UNIVERSITY_TESTS=1`
for its live plan check.

- **`test_transaction_replay.py`** checks two-connection visibility at all four isolation levels, timeout setup without an early snapshot, inherited reference modes, `READ ONLY DEFERRABLE`, nested and repeated savepoints, full rollback, a real `40001` failure and cleanup.
- **`test_transaction_defaults.py`** covers serial, both identity forms, constant, unused and prohibited evaluated defaults, implicit columns, savepoints, full rollback, mismatched reads, cancellation after number allocation, negative sequence increments and unchanged reference sequence numbers.
- **`test_transaction_upsert.py`** covers `DO NOTHING`, `DO UPDATE`, `WHERE`, `RETURNING`, `EXCLUDED`, aliases, composite and nullable keys, `NULLS NOT DISTINCT` and defaults on both paths. It checks all four isolation levels, commit, rollback, savepoints, `21000`, cancellation and query replacement. Parsing, binding and rewriting must keep `DEFAULT VALUES` before `ON CONFLICT`.
- **`test_transaction_insert_select.py`** checks direct reads and joins, aggregates, catalog expansion of stars, implicit columns, self-insertion, empty sources, explicit nulls, prior updates, UPSERT and savepoints. It covers all isolation levels, replacement, cancellation and row caps. An index that changes the association of generated IDs with business rows must be rejected even when business projections match.
- **`test_transaction_joined_dml.py`** verifies `UPDATE FROM` and `DELETE USING` with immediate composite unique keys, left and self joins, source lists, repeated delete matches, `RETURNING`, evaluated defaults, serial, earlier writes, all isolation levels and savepoint rollback. Ambiguity and deferred uniqueness fail before copying. The suite also checks cancellation after writing, `23505`, four-way comparison with a replacement and unchanged source and reference data.
- **`test_transaction_auth.py`** checks missing and wrong passwords, cancellation, profile and SQL changes, locked actions during a repeated `EXPLAIN` and absence of persisted passwords. The live test retries the joined DML example after authentication fails and compares reference data before and after.
- **`test_transaction_cte.py`** covers scope, chains, repeated references, both materialization modes, aggregates and nulls, CTEs before writes, stars, defaults, serial, all isolation levels, savepoints and full rollback. It checks ambiguity before copying, plans without writes, cancellation, `22012`, four-way comparison and rejection of an incorrect rewrite.
- **`test_transaction_predicates.py`** covers correlated `EXISTS`, `NOT EXISTS`, `IN` and `NOT IN`, nulls, duplicates, alias shadowing, CTE boundaries, star expansion, statement preservation and rejection of unsupported scalar or side-effecting expressions. Live tests add writes across isolation levels, savepoints, rollback, plans, index candidates, four-way comparison, cancellation, errors, cleanup and rejection of an invalid `NOT IN` rewrite.

## Concurrency and resource checks

Both native checks below use `pqo_insert_source`, `pqo_insert_index_lab`, isolated
settings and data paths and `PQO_WORKFLOW_COPY_CONFIRMED=1`. Run the installed EXE
and source separately. Both checks independently read two known synthetic records
before cleanup.

### Concurrent sessions

`--concurrency-smoke-test` runs seven UI cases on the known fixture only. It covers
four built-in examples, a repeated read under `READ COMMITTED`, a write conflict under
`REPEATABLE READ` and cancellation. The report includes measured results, sample rows,
UI locking while busy and cleanup.

`tests/test_transaction_concurrency.py` checks actual write waits, deadlock `40P01`,
serialization failures `40001`, repeated reads across all four isolation levels,
statement timeout and background cancellation. It verifies final rows independently,
unchanged reference data and removal of owned databases. Division by zero (`22012`),
unexpected waits, unsupported triggers or schedules and missing passwords must fail.
UI tests cover duplicate starts, competing actions, export and stale results.

### Resources, roles and procedures

`--resources-smoke-test` covers the baseline, indexes, rewrite, both changes together,
a spill to disk, full rollback and cancellation. It verifies counters, state, duplicate
start prevention and preservation of the source, reference, settings and model.

`tests/test_transaction_resources.py` checks inclusive root counters without double
counting child nodes, unknown values, operator memory, actual temporary spills and
WAL, isolated copies, `RETURNING`, insert-select, UPSERT, CTEs, savepoints, sequences
and all isolation levels. Incorrect rewrites and mismatched row counts block profile
confirmation. It also checks cancellation, expression errors and rejection of
unsupported triggers before cloning. A separate end-to-end test compares alternative
filters on `UPDATE`, `DELETE` and `SELECT`, checks audit trigger rows and rejects
divergent data.

`test_transaction_roles_and_calls.py` covers an actual `CALL` under RLS, results
visible to the role, the full final snapshot and rejection of unsupported policies and
procedures before creating copies. The laboratory connection needs permission to
create test roles. Enable `PQO_DISPOSABLE_REPLAY_TESTS=1` for live PostgreSQL tests.
