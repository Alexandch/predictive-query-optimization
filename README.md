<p align="center">
  <img src="web/mark.svg" width="64" height="64" alt="">
</p>

<h1 align="center">Predictive Query Optimization</h1>

<p align="center">
  Compare PostgreSQL indexes and SQL rewrites on disposable copies of your data.<br>
  See what changed, how much time it saved, and whether the results still match.
</p>

<p align="center">
  <a href="#download"><strong>Download</strong></a> ·
  <a href="https://alexandch.github.io/predictive-query-optimization/?lang=en#demo"><strong>Try the interactive demo</strong></a> ·
  <a href="docs/desktop-application.md">User guide</a> ·
  <a href="https://github.com/Alexandch/predictive-query-optimization/releases/latest">Latest release</a> ·
  <a href="https://github.com/Alexandch/predictive-query-optimization/issues">Report an issue</a>
</p>

## Download

| Platform | Version 1.1.0 | Getting started |
| --- | --- | --- |
| Windows 10 / 11 · x64 | **[Download installer (.exe)][windows]** | Run the installer for your Windows account. |
| Linux · x86-64 | **[Download archive (.tar.gz)][linux]** | Extract the entire folder. Built on Ubuntu 24.04. |
| macOS · Apple Silicon | **[Download app (.zip)][mac]** | Unzip the app or use Homebrew below. |

[Installation and first launch](docs/release-1.1.0.md) · [SHA-256 checksums][hashes] · [All releases](https://github.com/Alexandch/predictive-query-optimization/releases)

The Windows and macOS builds lack a trusted publisher signature. The macOS app has not been notarized.

<details>
<summary>Install with Homebrew on Apple Silicon</summary>

```sh
brew tap alexandch/pqo https://github.com/Alexandch/predictive-query-optimization.git
brew install --cask alexandch/pqo/predictive-query-optimization
```

</details>

**Switch to English** using the **Language** menu on the home screen or in Settings.
The default is Russian. Save your work first. The workspace reopens in the selected language
and clears session passwords. For a single session, start the app with `--language en`.

![Four versions of a stock adjustment compared in the desktop app](web/overview-en.png)

*In the [recorded warehouse demo](web/measurements.csv), the transaction took 307.83 ms
at baseline and 12.42 ms with an index and a rewrite. Timings depend on the data,
hardware and server load.*

## Check your first query

1. **Connect.** On the home screen, choose a local or remote PostgreSQL database and select the schemas to analyze. [Connection settings and privileges](docs/connections.md)
2. **Create a test environment.** Copy the selected schemas to a working database for individual queries and a separate reference database for transactions. This requires PostgreSQL client tools and `CREATEDB` on the test server.
3. **Analyze a query.** Paste a `SELECT` or choose a [matching example](examples). Get an XGBoost estimate from `EXPLAIN`, then test an index, a suggested rewrite or your own SQL on the working copy.
4. **Compare the full transaction.** Send the edited query back to its original position. Compare the baseline, indexes alone, rewritten SQL alone and both changes together on fresh copies. Check read time, write time, index size and the final data.

> [!IMPORTANT]
> Estimated plans do not execute your statements. Measured trials **do execute SQL** and can
> build indexes. Use a trusted test environment. Accepting a suggestion in History records
> a decision. It does not deploy an index to production.

[Transaction checks](docs/transactions.md) also cover savepoints, supported joined writes,
CTEs and subqueries, selected row-level security policies and SQL procedures (`CALL`).
Inspect two-session lock waits, compare isolation levels with 2–12 clients and profile
resource usage. PQO can withhold a recommendation if data differs, timings drift,
a step slows down or a statement falls outside the supported subset.

## Guided demo

[Explore the recorded example in your browser](https://alexandch.github.io/predictive-query-optimization/?lang=en#demo)
or [set up the source environment](#run-from-source) and run the live demo from the repository root.

```powershell
.\.venv\Scripts\python.exe .\scripts\demo.py --language en
```

On Linux or macOS, run `.venv/bin/python scripts/demo.py --language en`.

The live demo starts a temporary local PostgreSQL server. Install `initdb`, `postgres` and
`pg_ctl` in the PostgreSQL installation directory or on `PATH`. It needs neither Docker nor
credentials to your working database. The example uses 300,000 synthetic deliveries,
50,000 SKUs and ten warehouses.

<details>
<summary>Explore all 24 steps, control the live demo and replay saved results</summary>

| Steps | What to look for |
| --- | --- |
| 1–9 | Predict a five-SKU lookup, choose and accept an index in History, build it, reconcile warehouse totals with revised SQL and roll back the index. |
| 10–15 | [Adjust stock for 100 items](examples/transactions/retail-demo-stock-adjustment.sql) with `UPDATE … FROM`, undo a duplicate credit at a `SAVEPOINT`, run `INSERT … ON CONFLICT` and reconcile stock. Test the index and rewrite separately. |
| 16 | Compare the original transaction, an index on `sku`, a change from `MATERIALIZED` to `NOT MATERIALIZED` and both changes together. |
| 17–19 | Profile resources, watch two sessions contend for a lock and run ten transactions per client with eight clients at each of two isolation levels. |
| 20–23 | Remove an unnecessary sort from a warehouse report, then inspect history, the prediction chart and training settings. |
| 24 | Review timings, data checks, index costs and load test results. |

Step 16 takes several minutes. Two series of five repetitions per phase give 70 runs on
fresh copies. See **Series** for the phase medians. A recommendation needs matching results
and final data, gains of at least 5 ms and 5%, and no substantial regressions or drift.

Use `--step` to pause between steps and press Enter in the terminal to advance.
Use `list`, `show 11`, `prev` and `next` to browse results, `pause` to stop advancing,
`run` to resume and `quit` to exit after cleanup. **Transactions → Demo results** shows
the SQL, tables and logs. Add `--train` to train a separate XGBoost candidate.

PQO saves `report.json` and screenshots under `artifacts/demo`. Replay the latest completed
run offline, or pass its directory or report path after `--review`.

```powershell
.\.venv\Scripts\python.exe .\scripts\demo.py --language en --review
```

Use Alt+Left/Right to browse, Alt+Home for the start, Alt+C for the four-way comparison
and Alt+End for the summary. **Autoplay** or `--review --play` starts at the first step.
Set the seven-second interval with `--interval` and toggle playback with Alt+P.
Saved SQL and screenshots keep their original language.

To use an existing local test server, add `--existing-server` and use a role with
`CREATEDB`. Both modes create and remove their own databases. The temporary server
shuts down when the app closes.

</details>

## Run from source

Use Python 3.11+ and the [desktop dependencies](pyproject.toml). From the repository root in PowerShell, run

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[desktop]"
.\.venv\Scripts\python.exe -m pqo.desktop --language en
```

On Linux or macOS, run

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[desktop]"
.venv/bin/python -m pqo.desktop --language en
```

Configure an existing server in Settings or start the sample databases with Docker Compose.
In PowerShell, run the commands below. On Linux and macOS, copy `.env.example` to `.env`
if the latter is missing, then run the same `docker compose` command.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up -d --wait
```

The default endpoint is `localhost:55432`. Both the database and role are `query_optimizer`.
Initialization SQL runs once on a new volume. Restarting a container leaves existing data
and migrations in place. Compose uses `.env`. Python CLI tools read the process environment
and support `--help`. For shared history, configure a separate service database such as
`pqo_service` and initialize its schema in Settings.

## Documentation

| Task | Guides |
| --- | --- |
| Set up the desktop app | [First launch](docs/release-1.1.0.md) · [User guide](docs/desktop-application.md) · [Connections](docs/connections.md) |
| Verify an optimization | [Indexes and SQL rewrites](docs/sql-rewrite-workflow.md) · [Transactions](docs/transactions.md) · [Calibration](docs/database-calibration.md) |
| Manage data | [Service schema](docs/database-model.md) · [Backups and recovery](docs/backup-and-recovery.md) · [Datasets](dataset/postgresql/README.md) |
| Work with models in advanced mode | [Models](models/README.md) · [Training](docs/training-guide.md) · [Experiments and CLI](docs/experiments.md) |
| Develop and test | [Source](src/pqo) · [Database scripts](database) · [Tests](docs/testing.md) · [Windows packaging](docs/windows-packaging.md) |

## License

[GNU GPL v3.0 only](LICENSE). Third-party components and datasets retain their own licenses,
including [Pagila](database/vendor/pagila/LICENSE.txt).

[windows]: https://github.com/Alexandch/predictive-query-optimization/releases/download/v1.1.0/PredictiveQueryOptimization-Setup-1.1.0.exe
[linux]: https://github.com/Alexandch/predictive-query-optimization/releases/download/v1.1.0/PredictiveQueryOptimization-1.1.0-Linux-x86_64.tar.gz
[mac]: https://github.com/Alexandch/predictive-query-optimization/releases/download/v1.1.0/PredictiveQueryOptimization-1.1.0-macOS-arm64.zip
[hashes]: https://github.com/Alexandch/predictive-query-optimization/releases/download/v1.1.0/SHA256SUMS.txt
