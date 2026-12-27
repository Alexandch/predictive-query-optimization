# Backup and recovery on Windows

These scripts target PostgreSQL in the local Docker Compose environment. A snapshot
contains one database, local application and project artifacts, Windows settings if
present, and a manifest with file sizes and SHA-256 checksums. It excludes `.env`.

The scripts read `POSTGRES_DB` and `POSTGRES_USER`, both defaulting to `query_optimizer`.
Desktop connection profiles are ignored. Back up a separate service database such as
`pqo_service` independently. Use the regular backup procedure for any external server.

## Create a snapshot

Start Docker Desktop and the PostgreSQL container before running the script.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\backup_windows.ps1
```

For a separate service database, use a dedicated destination.

```powershell
$env:POSTGRES_DB = "pqo_service"
powershell -ExecutionPolicy Bypass -File scripts\backup_windows.ps1 -BackupRoot "E:\PQO Backups\service"
```

Use a distinct backup root for each database. The default comes from `PQO_BACKUP_ROOT`,
OneDrive or a `PQO Backups` folder next to the repository. Incomplete snapshots use
`.partial-*` names and are excluded from restores. A snapshot receives its final name
only on success. Background runs record their result in `last-backup-status.json`.

The default policy keeps at least seven snapshots and removes older copies after
30 days. Adjust it with `-MinimumCopies` and `-RetentionDays`. The script cleans up
its own incomplete directories older than one day separately.

## Schedule backups

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_backup_task.ps1 -DailyAt "20:00"
```

The scheduled task runs as the current user and requires Docker Engine. The default
database is `query_optimizer`. To change it, configure the task's environment.
Variables in an open PowerShell session do not persist in Task Scheduler.
Use `-Remove` to unregister the task.

## Restore a snapshot

```powershell
powershell -ExecutionPolicy Bypass -File scripts\restore_windows.ps1
```

The default destination for the latest complete snapshot is a separate database
named `query_optimizer_restored`. Use `-Snapshot` to choose a snapshot, `-BackupRoot`
to select the store and `-DatabaseName` to set the destination.

The restore verifies the manifest and SHA-256 checksums first. Replacing an existing
database requires `-ReplaceDatabase`. Restore files and settings independently with
`-RestoreArtifacts` and `-RestoreSettings`. Artifact files with matching names are
overwritten during the merge. Other files stay in place.

> [!WARNING]
> Snapshots are unencrypted. Protect their contents, including SQL logs and local results.
