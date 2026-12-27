# Models and evaluation results

| Path | Purpose |
| --- | --- |
| `xgboost/trial/xgboost_query_time.joblib` | XGBoost plan-v1, the default for new desktop profiles |
| `xgboost/xgboost_query_time.joblib` | Retained sql-v2 model for existing configurations |
| `xgboost/previous` | Previous XGBoost version |
| `dqn/dqn_index_advisor.pt` | Single index action with generic-v2 encoding |
| `dqn/dqn_index_advisor.npz` | NumPy export of the same DQN |
| `sequential_dqn/sequential_dqn_index_advisor.pt` | Sequential index decisions with generic-v4-sequential encoding |
| `sequential_dqn/sequential_dqn_index_advisor.npz` | NumPy export of the sequential model |
| `strategy/strategy_selector.joblib` | Initial choice between NOOP, an index and a rewrite |

Existing profiles retain their model selection. The bundled `plan-v1` model in `trial`
was evaluated on local aviation and retail workloads. Its accuracy on other servers can vary.

XGBoost uses SQL, estimated plan and catalog features available before execution.
The actual runtime is excluded from the input. Calibration profiles are stored separately
and keyed by the hash of the model weights.

## Metrics and provenance

Look next to the weights for `metrics.json`, feature importances and available manifests.
`xgboost/trial/trial-info.json` records the origin and acceptance checks for `plan-v1`.
Each metric describes the dataset and protocol under which it was measured.

`control` contains JSON and CSV results for production-like, multidomain,
leave-one-database-out, negative_augmented, chbenchmark and sequential evaluations.
These may compare older models. Files under `baseline`, `candidates`, `evaluation` and
`final_experiment` preserve individual comparisons. The desktop app uses only the
selected model.

## Compatibility and replacement

Keep feature names, feature order, target transformation and action encoding consistent.
Never fill missing features with zeros. The NumPy export must match the DQN weights in
the corresponding PT file. On Windows, deep analysis uses NumPy for inference and
PyTorch for training.

Train candidates separately, evaluate them on held-out data before switching and keep
previous weights for rollback. See the [training guide](../docs/training-guide.md) and
[dataset descriptions](../dataset/postgresql/README.md). Always measure the effect of
an index, regardless of its Q-value or the strategy probability.
