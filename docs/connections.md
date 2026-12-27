# Connecting to PostgreSQL

PQO uses two independent connections. They can point to different servers.

| Connection | Purpose |
| --- | --- |
| Source or working database | SQL analysis, estimated plans, predictions and measured trials |
| Service database | The `pqo` schema, history and decisions about recommendations from multiple sources |

The source requires no PQO service objects. A profile stores the address, role, selected
schemas and SSL options. Passwords last only for the current process.

## Add a source

1. Open **Settings → Add connection** and name the profile.
2. Enter the host, port, existing database, role and password.
3. Choose SSL settings. `require` requires encryption. `verify-full` also verifies the server name and certificate against a trusted CA. Supply the root CA certificate for this mode.
4. Click **Connect and load schemas**, select the schemas to analyze and save.
5. Qualify table names in SQL, for example `sales.orders`.

Selecting `public` selects just that schema. The analyzer accepts schema names matching
`[A-Za-z_][A-Za-z0-9_]*`. The selection limits analysis scope. PostgreSQL privileges still apply.

Switch profiles using the database selector at the top. PQO keeps the original SQL but clears
plans, results and the ability to apply earlier recommendations. The selector is locked during
background operations. For a remote server, check network access, the port, `pg_hba.conf` and
certificates. PQO supports PostgreSQL only.

## Set up history

Expand **History • Separate service database** and enter the connection details, for example
for a database named `pqo_service`.

- **Test service connection** checks connectivity and whether the schema exists.
- **Create service database** creates an empty database through `postgres`. This requires access to `postgres` and `CREATEDB`. Existing databases are preserved.
- **Prepare service schema** applies the `pqo` migrations only. It needs DDL privileges in the service database and installs no sample schemas or data.

An administrator can provision the schema in advance and grant the application read and write
access to history. Loading schemas and making quick predictions never run migrations. If saving
fails, the analysis stays on screen with an error. PQO never redirects history to the source.

## Create a test environment

After testing the connection, open **Home → Create test environment**. PQO reads the trusted
source with `pg_dump` without forcing other connections to close. It restores the selected schemas
into a new baseline named `<name>_base` and clones that baseline into a working database named
`<name>`. Existing databases are never overwritten. Run standalone tests in the working database.
Full transaction trials use fresh disposable copies of the baseline. Keep the baseline out of
normal use.

You need compatible `pg_dump` and `pg_restore` clients. PQO searches `PATH` and standard Windows
PostgreSQL installations. You can specify the `bin` directory in advanced mode. The destination
needs space for both databases and later trials, access to `postgres` and the `CREATEDB` privilege.
To use another server, add its profile in Settings, enter its password and choose it as the copy
server. PQO uses that profile's role and SSL options. Client tools receive passwords only in their
child process environment.

**Restore only from trusted sources.** A restore loads executable SQL objects. Objects outside the
selected schemas are not added automatically. Missing dependencies can prevent the restore.
Provision external extensions and server settings separately. See the PostgreSQL
[pg_dump schema filter](https://www.postgresql.org/docs/17/app-pgdump.html).

Cancellation stops preparation. On cancellation or failure, partially created databases stay on
the server. The message lists their names. The local `artifacts/laboratory-preparation` log
records names and identifiers without passwords. Remove working and baseline databases manually
only after all dependent checks finish.

## Permissions for trials

| Operation | Requirements |
| --- | --- |
| Prediction | `CONNECT`, schema `USAGE` and table `SELECT` |
| Rewrite comparison | Access to run both queries in a read-only transaction |
| Index trial | Permission to build indexes and enough storage |
| Replay with writes | `CREATEDB`, access to the baseline and explicit confirmation |

See [transaction replay](transactions.md) for additional restrictions.

## Environment variables

CLI connections use `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`,
`POSTGRES_PASSWORD`, `POSTGRES_CONNECT_TIMEOUT`, `POSTGRES_STATEMENT_TIMEOUT_MS`,
`POSTGRES_SSLMODE`, `POSTGRES_SSLROOTCERT` and `PQO_ALLOWED_SCHEMAS`.
See [config.py](../src/pqo/config.py) for defaults.

Data collection commands use a single connection. Check the target before writing history
or creating trial objects. CLI commands do not pick up desktop profiles automatically.

For isolated checks, set `PQO_SETTINGS_FILE` to an absolute INI path. Otherwise Windows uses
the existing QSettings store. `PQO_APP_DATA_ROOT` changes the local log directory only.
See [testing](testing.md) for an isolated profile example.
