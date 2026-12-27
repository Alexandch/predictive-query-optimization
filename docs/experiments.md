# Experiments and command-line tools

Experiment tools keep reports and candidates separate from active weights. Each run's
JSON, CSV and manifest files record inputs, random seed, parameters and file fingerprints.
Use Git history for changes to the protocol.

## Command reference

Install with `pip install -e ".[dev]"`. Run any command with `--help` for options and
subcommands. [pyproject.toml](../pyproject.toml) defines the entry points. The CLI
reads the process environment independently of saved desktop profiles.

| Task | Commands |
| --- | --- |
| Collect, export and merge timings | `pqo-collect`, `pqo-generate`, `pqo-export`, `pqo-merge` |
| Train and predict query runtime | `pqo-train`, `pqo-predict`, `pqo-calibrate` |
| Analyze queries and propose structural changes | `pqo-analyze`, `pqo-structure` |
| Try indexes | `pqo-index`, `pqo-recommend` |
| Collect experience and train a single-action DQN | `pqo-dqn-collect`, `pqo-dqn-negative`, `pqo-dqn-sample`, `pqo-merge-dqn`, `pqo-dqn-train` |
| Evaluate sequential index actions | `pqo-sequential-collect`, `pqo-sequential-merge`, `pqo-sequential-train`, `pqo-sequential-control` |
| Rewrite SQL and inspect the journal | `pqo-rewrite`, `pqo-rewrite-journal`, `pqo-rewrite-batch` |
| Evaluate rewrites offline | `pqo-rewrite-learning`, `pqo-rewrite-ranking`, `pqo-rewrite-pairwise` |
| Choose an optimization strategy | `pqo-strategy` |
| Generate domain workloads | `pqo-retail`, `pqo-pagila`, `pqo-chbenchmark` |
| Benchmark and split datasets | `pqo-production-benchmark`, `pqo-retail-control`, `pqo-logistics-control`, `pqo-domain-mix`, `pqo-dqn-domain-mix`, `pqo-baseline`, `pqo-final-experiment` |

## Verify optimizations

Run repeatable index and SQL comparisons against the prepared schemas and datasets.

```powershell
.\.venv\Scripts\python.exe -m pqo.optimization_control --output artifacts\optimization-control --timeout-ms 8000 --repetitions 3
.\.venv\Scripts\python.exe scripts\check_shared_aggregates.py --example examples\aviation-composite-distinct-rewrite.sql --output artifacts\shared-aggregates
```

These commands execute SQL. Index trials create objects and roll them back.
Set thresholds before running the comparison and keep them fixed even if the
measured gain is too small to recommend a change.

Use the [end-to-end transaction checks](testing.md#end-to-end-transaction-checks)
to measure writes and the entire transaction. Standalone `SELECT` trials cover reads only.

## Collect rewrite pairs

`pqo-rewrite-batch` uses the catalogs of allowed schemas to generate a bounded set
of candidates. The default is a preview. Add `--execute` to compare results and measure time.

```powershell
.\.venv\Scripts\pqo-rewrite-batch.exe --output artifacts\rewrite-batch --schema retail --max-cases 28
.\.venv\Scripts\pqo-rewrite-batch.exe --output artifacts\rewrite-batch-measured --schema retail --max-cases 28 --execute
```

The journal records SQL and raw measurements. `pqo-rewrite-learning` audits the
records for training. Assign development and control sets through an explicit manifest.
Keep related SQL forms together, including cases where a rewrite becomes the next
original. Unassigned records and built-in smoke examples are excluded by default.

Features come from the AST and estimated plan. Actual times, execution plans with
actuals and acceptance decisions are excluded. Ranking and the pairwise model run
offline. They neither change the live generator nor bypass equivalence checks.
Use the relevant command's `--help` for formats.

## Extend the runtime models

The [scripts](../scripts) separate data collection, candidate selection and evaluation.

- `renew_training_targets.py` refreshes measurements without mixing target generations.
- `heavy_fresh_experiment.py` and `ordered_features_experiment.py` cover heavy queries, window functions and ordered aggregates.
- `paired_regression_control.py` compares frozen models on paired examples.
- `audit_first_prediction.py`, `audit_paired_targets.py` and `audit_user_control.py` audit first predictions, targets and overlap with control data.
- `window_cte_experiment.py`, `aggregation_development_experiment.py` and `complex_aggregation_experiment.py` cover specific SQL families.

Review `--help` and input manifests first. Some stages require an earlier collection
run. Use a new directory per run. Keep saved control queries out of training when
evaluating against that control set.
