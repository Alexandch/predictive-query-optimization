# Train and evaluate models

See [models](../models/README.md) for active weights and their roles. Save each new
model to a separate directory. Collecting timings and index experience executes SQL.
Use a prepared PostgreSQL test instance.

## Environment

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Set the [connection environment variables](connections.md). Python commands do not
automatically read `.env`. For a new local database, follow the
[Docker setup](../README.md#run-from-source) and [test instructions](testing.md).
Reinstall the package after updating the source to refresh CLI entry points.

## Collect runtime data

The CSV stores `template_id`, original SQL, AST features, estimated plan features,
database catalog features and measured time. Use `Actual` fields only as targets or
diagnostics. They are unavailable at prediction time.

```powershell
.\.venv\Scripts\pqo-generate.exe 5200 artifacts\training\aviation.csv --seed 4242 --repetitions 2 --no-persist
.\.venv\Scripts\pqo-generate.exe 5200 artifacts\training\aviation.csv --seed 4242 --repetitions 2 --no-persist --resume
```

Use the second command only to resume the same unfinished run.
For custom query families, fill out the [manifest](../dataset/query_manifest.example.csv).

```powershell
.\.venv\Scripts\pqo-collect.exe dataset\query_manifest.example.csv artifacts\training\custom.csv
.\.venv\Scripts\pqo-merge.exe artifacts\training\combined.csv artifacts\training\aviation.csv artifacts\training\custom.csv
```

`pqo-collect` and `pqo-export` can access service history in the current CLI database.
Check the target and `--help` before collecting. Only merge CSV files with compatible
feature schemas.

## XGBoost

For fresh data with the `plan-v1` feature set, run

```powershell
.\.venv\Scripts\pqo-train.exe artifacts\training\combined.csv artifacts\models\xgb-candidate --feature-version plan-v1 --target-transform identity --seed 42
.\.venv\Scripts\pqo-predict.exe artifacts\models\xgb-candidate\xgboost_query_time.joblib "SELECT flight_id FROM aviation.flights WHERE departure_airport = 'MSQ'"
```

Supported feature sets include `legacy`, `sql-v2`, `sql-v3`, `plan-v1` and `plan-v2`.
The target can use `identity` or `log1p`. Choose a contract supported by the data.
Adding zero columns to an older CSV cannot recover missing features.

PQO takes the median of repeated measurements of identical SQL. A parameter holdout
tests new parameter values in known families. An unseen-template split holds out
entire families. Evaluate MAE, RMSE, Q-error and errors by domain and family alongside
R². Compare candidate and active models on identical SQL and measurements.

## Index models

DQN experience collection creates indexes inside transactions that roll back.

```powershell
.\.venv\Scripts\pqo-dqn-collect.exe 1040 artifacts\training\dqn.jsonl --actions-per-query 3 --repetitions 1 --seed 2027 --resume
.\.venv\Scripts\pqo-dqn-train.exe artifacts\training\dqn.jsonl artifacts\models\dqn-candidate --epochs 2000 --batch-size 128 --learning-rate 0.001 --ranking-weight 0.10 --seed 42
```

Sequential experience captures state transitions after each accepted step.

```powershell
.\.venv\Scripts\pqo-sequential-collect.exe aviation 100 artifacts\training\sequential.jsonl --max-steps 2 --budget-mb 64 --seed 42
.\.venv\Scripts\pqo-sequential-train.exe artifacts\training\sequential.jsonl artifacts\models\sequential-candidate --seed 42
```

Merge with `pqo-merge-dqn` or `pqo-sequential-merge` as appropriate. State and action
encodings must agree. Check regret, NOOP and Random baselines, unused indexes and
domain-specific errors. `pqo-dqn-negative` collects extra negative examples.
The measured reward is stored separately from the normalized training reward.

## Keep training and evaluation separate

- Record the seed, weights, feature set and splits before evaluation.
- Keep control and zero-shot sets and related SQL families out of training.
- Choose parameters on validation data. Run the final control after selection.
- Once you tune against a control set, results on that set are no longer independent.
- Report uncalibrated first predictions separately from estimates using past measurements.

See [dataset roles](../dataset/postgresql/README.md) and
[domain generators, controls and offline ranking](experiments.md).
Check for timing shifts before mixing targets from different hardware or cache states.

## Activate a candidate

In advanced mode, the desktop app saves training results separately, checks replacement
criteria and backs up the old weights before switching. When switching manually,
check feature compatibility and independent evaluation results. Never fill missing
features with zeros. A change of weights invalidates the previous calibration profile.
