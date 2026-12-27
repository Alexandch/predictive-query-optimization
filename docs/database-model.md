# Service schema and sample data

PQO connects independently to the source and service databases. Only the service
database needs the `pqo` schema. See [connections and migrations](connections.md).

## The pqo schema

| Table | Contents |
| --- | --- |
| `query_run` | SQL text, run status and source context |
| `query_features` | SQL structure features |
| `execution_plan` | JSON plan and aggregated plan and catalog features |
| `model_prediction` | Prediction and model version |
| `index_recommendation` | Index candidates and their statuses |
| `recommendation_audit` | Index candidate status changes |
| `sequential_analysis` | Sequential index analysis result |
| `sequential_analysis_step` | Steps tested and measurements |
| `structural_recommendation` | Structural optimization hypotheses |
| `structural_validation` | Measured validation results for structural hypotheses |

Plans and features reference a run through `query_run_id`. One run can have multiple
predictions and recommendations. The pair `(sequential_analysis_id, step_number)`
identifies a step. Audit and validation records refer to their recommendation.
Deleting an analysis removes its dependent records while leaving source data intact.

`query_run.target_context` stores the server address, database, role and selected schemas
without the password. It distinguishes identical SQL analyzed against different sources.
Registration, features and the plan are saved in one transaction.

The [SQL migrations](../database/init) define the fields, constraints and routines.
Use migrations 001–009 and 012–014 for a standalone service database. Install sample
schemas separately.

## Status transitions and auditing

`pqo.register_query_run` registers a run. The procedure
`pqo.set_recommendation_status(bigint, text, text)` locks the recommendation,
checks the expected previous status and allows these transitions.

- `proposed` → `accepted` or `rejected`
- `accepted` → `applied`
- `applied` → `reverted`

The procedure rejects invalid transitions, missing rows and stale status values.
A guard trigger checks direct updates, and another trigger writes the audit record.
Changes and their audit records roll back together. The procedure runs no DDL.
Accepting an index in History only records a decision.

## Sample schemas

The local Docker environment includes `aviation`, `retail`, `logistics`, `chbenchmark`
and `pagila` for air travel, retail, logistics, warehouse orders and video rental.
Their definitions and seed data live in `database/init`. Restarting a container
does not reseed an existing volume.

`pqo.unseen_database` creates the synthetic `pqo_university_unseen` database from
[university.sql](../database/unseen/university.sql). Transaction examples and tests
use this local fixture. See [setup instructions](testing.md).

For dataset sources and intended use, see [PostgreSQL measurements](../dataset/postgresql/README.md).
The [vendor README](../database/vendor/pagila/README.md) records Pagila's origin and license.
