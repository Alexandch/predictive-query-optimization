# PostgreSQL measurements

Each CSV record contains the original SQL, `template_id`, features from the syntax tree,
estimated plan and catalog, and the measured runtime in milliseconds. Index experience
in JSONL records the state, typed action and reward from an actual trial with rollback.
Measurements from `Actual` fields are excluded from pre-execution features.

## Training data

| Files | Purpose |
| --- | --- |
| `aviation_dataset.csv`, `dqn_experience.jsonl` | Base measurements and index experience for aviation |
| `retail_training.csv`, `retail_dqn_experience.jsonl` | Retail training data |
| `multidomain_training.csv`, `multidomain_dqn_experience.jsonl` | Combined aviation and retail data |
| `dqn_negative_experience.jsonl`, `multidomain_dqn_augmented.jsonl` | Negative index examples and the augmented dataset |
| `dqn_hard_negative_v2_experience.jsonl` | Additional hard negatives for selected candidates |
| `chbenchmark_training.csv`, `chbenchmark_dqn_experience.jsonl`, `chbenchmark_dqn_training.jsonl` | CH-benCHmark training templates, raw experience and normalized experience |
| `pagila_training.csv`, `pagila_dqn_experience_v3.jsonl`, `pagila_dqn_training_v3.jsonl` | Pagila development workload, raw experience and normalized experience |
| `strategy_workload.jsonl`, `strategy_experience.jsonl` | Workload and experience for choosing an optimization strategy |

The normalized reward is stored separately from `measured_reward`. A timing fluctuation
for an unused index must not count as a useful action. A candidate trained on hard
negatives still has to pass evaluation before adoption.

## Evaluation data

| Files | Purpose |
| --- | --- |
| `production_control.csv`, `dqn_production_control.jsonl` | Held-out production-like templates |
| `retail_control.csv`, `retail_dqn_control.jsonl` | Separate retail templates |
| `logistics_zero_shot.csv`, `logistics_dqn_zero_shot.jsonl` | Original logistics leave-one-database-out evaluation |
| `chbenchmark_control.csv`, `chbenchmark_dqn_control.jsonl` | Held-out CH-benCHmark templates |

Keep these files out of training when evaluating against the same examples. Once results
have informed model selection, that set is no longer an independent test. Pagila is used
for development.

## Reproduce the datasets

Use `pqo-generate` for the base CSV and `pqo-collect` with a
[manifest](../query_manifest.example.csv) for custom families. See
[experiments](../../docs/experiments.md) for domain and index experience commands
and the [training guide](../../docs/training-guide.md) for model fitting.

CSV generations can use different feature schemas. Never pad missing fields with zeros.
Check measurement conditions before combining old and new timings. Evaluation manifests
alongside the results in [models](../../models) contain fingerprints of data and weights.
