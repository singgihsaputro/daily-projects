---
name: postgres-connection-doctor
description: Finds why an app or psql cannot connect to PostgreSQL, or runs out of connections, from what you already have - the client error (psql, libpq, JDBC/HikariCP, psycopg, SQLAlchemy, node-postgres, Prisma, Django, Rails), the server log, pg_hba.conf, postgresql.conf or SHOW ALL, a pg_stat_activity export and PgBouncer's log and ini. Groups errors by cause with users, databases and clients, and checks pg_hba.conf the way PostgreSQL does (first matching line wins) for every refused connection. Catches missing lines for Docker networks, localhost resolving to ::1, reject lines hiding later lines, md5 passwords under scram-sha-256, drivers too old for SCRAM, listen_addresses = localhost, wrong ports, peer and ident failures, idle pools filling max_connections, sessions idle in transaction, PgBouncer max_client_conn, query_wait_timeout and prepared statements in transaction pooling, and password guessing from the internet. Use when a database connection is refused or fails, or the app runs out of connections.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# PostgreSQL Connection Doctor

`scripts/pg_conn_doctor.py` reads connection errors, logs and configuration, and reports each cause with the
change to make. Python 3.8+, standard library only, no network calls. It never needs a password and does not
connect to the database.

## What to collect

Each item is optional; give what you have. The type of each file is detected from its content.

| Item | How to get it |
|---|---|
| Client error | The error from the app log or terminal, with its stack trace (`grep -i -A3 -E "psql|PSQLException|OperationalError|ECONNREFUSED|P10|Hikari" app.log > client.txt`) |
| Server log | Debian/Ubuntu `/var/log/postgresql/postgresql-16-main.log`, RHEL `$PGDATA/log/`, Docker `docker logs <db> 2>&1`. `log_connections = on` adds client addresses |
| pg_hba.conf | Its path is in `psql -c 'SHOW hba_file'`. It holds no passwords |
| postgresql.conf | The file, or `psql -c 'SHOW ALL' > show_all.txt` |
| pg_stat_activity | `psql -c "\copy (SELECT now(), * FROM pg_stat_activity) TO 'activity.csv' CSV HEADER"`, or plain `psql` table output |
| PgBouncer | `pgbouncer.ini` (blank out any `password=` in `[databases]`; never share `userlist.txt`) and its log |

Take logs from the time of the failure. Server logs can contain SQL text with customer data: cut them to the
connection lines if needed (`grep -E "FATAL|DETAIL|connection received|listening on"`).

## Steps

1. Run it on everything collected:
   ```bash
   python3 scripts/pg_conn_doctor.py client.txt postgresql.log pg_hba.conf postgresql.conf activity.csv
   ```
   Options: `--attempt 'host=10.0.2.15 user=app db=shop ssl=off'` (check a connection against pg_hba.conf
   without a log; repeatable; `'local user=postgres db=postgres'` for the Unix socket), `--max-connections N`
   (when postgresql.conf is not given), `--idle-tx-minutes N` (default 5), `--json`. Exit codes: `0` nothing to
   fix, `1` problems found, `2` input not recognised.
2. Read the **Verdict** and **Errors by cause**. Client-side errors (refused, timeout, DNS, old driver) say the
   connection never reached authentication; server-side ones (pg_hba.conf, password, role, database) say it did.
3. Read **pg_hba.conf check**: for each refused or failed connection, the first line that matches and its result.
   A note appears when the server reported a different line than the file you gave: the server is reading another
   file, or the file was edited without a reload.
4. Read **Connections now** and the findings: who holds the slots, idle pools, sessions idle in transaction,
   PgBouncer pool sizes against max_connections.
5. Apply the fixes, errors first. pg_hba.conf changes need only a reload (`SELECT pg_reload_conf();`);
   listen_addresses, port and max_connections need a restart.
6. Try the connection again (`pg_isready -h <host> -p <port>`, then the app) and run the script on the new log.

## What to output

The verdict, then each cause with its count, the users, databases and clients affected, the explanation and the
exact change (the pg_hba.conf line to add, the setting to change, the driver to upgrade). Quote the pg_hba.conf
line that decided each refused connection. `references/pg-connection-errors.md` maps every error message to its
cause, and has the pg_hba.conf matching rules, connection sizing and PgBouncer notes.

## Limits

- It reads the files given; it does not connect to the database, so it cannot see role membership (`+role`
  lines), `@file` lists or DNS for host names in pg_hba.conf. Those lines are reported as "may match".
- Managed services (Amazon RDS, Cloud SQL, Azure, Supabase, Neon) do not expose pg_hba.conf; there, the
  equivalents are security groups, authorized networks and the provider's SSL settings, and the client and log
  checks still apply.
- `include` directives in pg_hba.conf are listed, not followed; give the included files too.
- Log line prefixes vary: user, database and client address are read from the common formats (`%u@%d`,
  `user=%u,db=%d,client=%h`, `%r`) or from `connection received` lines; other prefixes still give the causes.
