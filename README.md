# pg-restore-check

A nightly backup restores cleanly and the order count looks right. Is the last paid order actually there?

Run a PostgreSQL custom archive against checks you keep outside the backup. The CLI starts a temporary server on a private Unix socket, restores the data and reports which checks passed.

## Try it

Use Python 3.11+ and a local PostgreSQL server installation on Linux or macOS.
Run as an ordinary user. The CLI finds all binaries through `pg_config --bindir`.
No running server, database credentials, Docker or Python packages are needed.

**Use only trusted archives and checks.** A [PostgreSQL restore](https://www.postgresql.org/docs/17/app-pgdump.html)
can execute code with your account's permissions. A separate cluster isolates database state.
It provides no OS sandbox.

```sh
python3 example.py
python3 pg_restore_check.py paid.dump checks.toml
python3 pg_restore_check.py stale.dump checks.toml
```

The example creates two files in the current directory and refuses to overwrite them.
Both contain two orders. The stale copy predates the payment on order 42.
The second check exits with code 1 and reports these results inside the JSON summary.

```json
{"two_orders": "pass", "last_payment": "fail"}
```

## Write checks

Keep expectations independent of the dump. For example, use the last payment confirmed
by a separate settlement record. Each entry in [checks.toml](checks.toml) is one SQL
query returning one boolean, without a trailing semicolon. Each runs in a new session
with read-only transactions by default and a 25-second statement timeout.

| Exit | Meaning |
| --- | --- |
| 0 | All checks returned true |
| 1 | At least one check returned false, null or no row |
| 2 | Invalid input, setup or restore failure, SQL error, multiple rows or cleanup failure |
| 130 | Interrupted by SIGINT or SIGTERM |

A SQL error takes precedence over a failed assertion. The report includes check names,
the SHA-256 of the restored archive, server version and elapsed time. It omits SQL,
row data and server errors. Use non-sensitive check names. The digest identifies the
copy that was checked. Compare it with an independently stored digest to verify provenance.

## What gets restored

Use a regular, non-symlink file produced by `pg_dump -Fc`. Finish writing it before
starting the drill. Allow room in `/tmp` for the archive copy and expanded database.
The CLI disables TCP, ignores inherited PostgreSQL connection settings and restores
into a new cluster with a five-minute restore timeout. Checks run against the restored
database before shutdown and removal. A forced kill or machine crash can leave a
server or data under `/tmp/pgcheck-*`.

Ownership, permissions, tablespace placement, physical backups and point-in-time recovery
are outside this drill. Install required extensions locally. A passing run establishes
only the assertions you supplied on this PostgreSQL version.

Run `python3 -m unittest -v` for the integration suite. It generates real dumps,
truncates one and interrupts a running check to exercise cleanup.
