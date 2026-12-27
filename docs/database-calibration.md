# Calibrating runtime estimates

Calibration adjusts predictions for one database without changing the XGBoost weights.
PQO stores the profile locally and identifies it by `host:port/database` and the model's SHA-256 digest.
Switching databases or models selects a different profile.

## Collect representative timings

In **Advanced mode**, choose **Calibrate from SQL file** and select representative read-only queries.
Use a test database. Calibration executes each query with `EXPLAIN ANALYZE`, warms it up once,
then collects five timed runs with a timeout. The profile stores the median and range of execution
times. Time spent waiting for the UI is excluded.

Subsequent quick predictions can use this profile without rerunning the SELECT. An estimate marked
as based on past measurements of the same SQL is a historical observation. To evaluate prediction
quality, reserve queries that were never used in calibration.

## When PQO applies a correction

A stable session of five measurements can inform the next prediction for that exact SQL immediately.
PQO uses up to the three most recent sessions. Group corrections consider joins, subqueries,
aggregation, sorting and the scale of the original prediction.

A group needs at least three distinct queries and a familiar normalized template. The general
correction requires ten distinct queries and a reduction in mean absolute error (MAE) of at least
**0.5 ms and 2%**. PQO avoids transferring a factor to unfamiliar query structures.

The MAE shown in the profile describes calibration observations. Cache state, data distribution,
hardware load and PostgreSQL settings can all affect independent measurements.

## Command line

Replace the example table with your own and set the [connection variables](connections.md).
`add` executes SQL. `status` reads the local profile.

```powershell
.\.venv\Scripts\pqo-calibrate.exe add models\xgboost\trial\xgboost_query_time.joblib artifacts\calibration\database.json "SELECT * FROM public.orders WHERE customer_id = 100"
.\.venv\Scripts\pqo-calibrate.exe status artifacts\calibration\database.json
.\.venv\Scripts\pqo-predict.exe models\xgboost\trial\xgboost_query_time.joblib "SELECT * FROM public.orders WHERE customer_id = 200" --calibration artifacts\calibration\database.json
```

To separate calibration from evaluation, run the two split strategies below.

```powershell
.\.venv\Scripts\pqo-calibrate.exe experiment dataset\postgresql\production_control.csv models\xgboost\trial\xgboost_query_time.joblib artifacts\calibration\evaluation --calibration-fraction 0.20 --seed 1701 --split-mode parameter
.\.venv\Scripts\pqo-calibrate.exe cross-validate dataset\postgresql\production_control.csv models\xgboost\trial\xgboost_query_time.joblib artifacts\calibration\cross-validation --runs 20 --seed-start 1 --split-mode both
```

`parameter` puts different queries from known families on each side of the split.
`unseen-template` holds out entire families. Neither split shares exact SQL between the two sets.
Both commands write reports and leave the application's active model unchanged.
