# PostgreSQL connection errors: messages, causes and fixes

## Where the connection stopped

| Stage | Typical message | Means |
|---|---|---|
| Name lookup | `could not translate host name`, `ENOTFOUND`, `UnknownHostException` | The client cannot resolve the host name |
| TCP | `Connection refused`, `ECONNREFUSED`, `Connection to host:5432 refused` | The address answers, but nothing listens on that port |
| TCP | `timeout expired`, `Connection timed out`, `ETIMEDOUT` | No answer: firewall, security group, wrong address |
| Unix socket | `connection to server on socket "/var/run/postgresql/.s.PGSQL.5432" failed: No such file or directory` | No server on this machine, or another socket directory |
| SSL | `server does not support SSL, but SSL was required`, `certificate verify failed` | sslmode and the server's SSL settings disagree |
| pg_hba.conf | `no pg_hba.conf entry for host ...`, `pg_hba.conf rejects connection` | Reached the server; no line allowed it |
| Authentication | `password authentication failed`, `Peer authentication failed`, `Ident authentication failed` | A line matched and its method failed |
| Authorization | `role "x" does not exist`, `database "x" does not exist`, `permission denied for database` | Logged in name is wrong, or has no CONNECT privilege |
| Slots | `sorry, too many clients already`, `remaining connection slots are reserved`, `too many connections for role` | max_connections or a CONNECTION LIMIT is reached |
| Pool | `Connection is not available, request timed out` (HikariCP), `QueuePool limit` (SQLAlchemy), `P2024` (Prisma) | The app's own pool ran out; the database may be fine |

## The DETAIL line after "password authentication failed"

| DETAIL | Cause | Fix |
|---|---|---|
| `Password does not match for user "x"` | Wrong password | Check the secret the app uses; percent-encode special characters in URLs |
| `User "x" does not have a valid SCRAM secret` | Password stored as md5, line asks for scram-sha-256 | `SET password_encryption = 'scram-sha-256'; \password x` |
| `User "x" has no password assigned` | No password set | `\password x` |
| `User "x" has an expired password` | VALID UNTIL passed | `ALTER ROLE x VALID UNTIL 'infinity';` |
| `Role "x" does not exist` | No such role (often a bot guessing names) | Create the role, or ignore if it is a scan and close the port |
| `Connection matched pg_hba.conf line N: "..."` | Which line decided the method | Compare with the file you are editing |

`log_connections = on` and the DETAIL lines are only in the server log; clients get the FATAL line only.

## How pg_hba.conf is matched

- Lines are read top to bottom; the first line whose type, database, user and address all match decides. Later
  lines are never tried, even if the first one fails authentication.
- `local` = Unix socket only. `host` = TCP with or without SSL. `hostssl` = TCP with SSL only. `hostnossl` =
  TCP without SSL only.
- Database `all` does not match replication connections; only the keyword `replication` does. `sameuser` matches
  a database with the user's name. A quoted `"all"` is a database named all.
- User `+group` matches members of that role (and the role itself). `@file` reads names from a file.
- An IPv4 address range never matches an IPv6 connection. `localhost` often resolves to `::1` first, so a
  `127.0.0.1/32` line alone does not cover it: add `::1/128` too. IPv4-mapped addresses (`::ffff:10.0.0.5`)
  match IPv4 lines.
- The old form `10.1.0.0 255.255.0.0` is the same as `10.1.0.0/16`.
- Changes need a reload (`SELECT pg_reload_conf();`), not a restart. `SELECT * FROM pg_hba_file_rules;` (10+)
  shows what the server parsed and any errors in the file.

## Methods

| Method | Use |
|---|---|
| scram-sha-256 | Default for passwords since PostgreSQL 14. Needs libpq 10+, PgJDBC 42.2.0+ or another SCRAM-capable driver |
| md5 | Older password method. An md5 line also accepts SCRAM-stored passwords (it switches to SCRAM) |
| peer | Unix socket only: OS user name must equal the role name (or match a pg_ident.conf map) |
| ident | TCP: asks an ident server on the client; rarely works - replace with scram-sha-256 |
| trust | No password. Only for local sockets on single-user machines, never for network ranges |
| reject | Refuses; use it above broader allowing lines, never above the lines it should not hide |
| cert | Client certificate whose CN equals the role name |

## Listening and ports

- `listen_addresses = 'localhost'` (the default in many packages) means remote clients and containers get
  "Connection refused". Set `'*'` or the private IP and restart; then allow clients in pg_hba.conf.
- The server log says what it listens on: `listening on IPv4 address "0.0.0.0", port 5432`.
- In Docker Compose, the app reaches the database at the service name (`db:5432`); `localhost` inside the app
  container is the app container. From the host, the port must be published (`5432:5432`).
- Debian/Ubuntu clusters can run side by side on 5432, 5433, ...: `pg_lsclusters` lists them.

## Connection slots and pools

- Usable slots = `max_connections` - `superuser_reserved_connections` (default 3) - `reserved_connections`
  (PostgreSQL 16+, default 0).
- Total demand = sum over every app instance, worker, cron job and admin tool of its pool maximum. Keep it below
  the usable slots, with headroom for deploys (old and new instances overlap).
- A pool sized above what the database can run in parallel does not help: a few connections per database CPU core
  is a good start. Waiting in the pool is cheaper than too many backends.
- `idle in transaction` sessions hold locks and block vacuum. Find them with
  `SELECT pid, usename, application_name, now() - xact_start FROM pg_stat_activity WHERE state LIKE 'idle in transaction%' ORDER BY 4 DESC;`
  and set `idle_in_transaction_session_timeout` (e.g. `'5min'`) per database or role.
- Pool settings by library:

| Library | Size | Wait | Lifetime / validation |
|---|---|---|---|
| HikariCP | maximumPoolSize, minimumIdle | connectionTimeout (30 s) | maxLifetime, keepaliveTime, leakDetectionThreshold |
| SQLAlchemy | pool_size, max_overflow | pool_timeout | pool_recycle, pool_pre_ping |
| node-postgres (`pg.Pool`) | max | connectionTimeoutMillis | idleTimeoutMillis |
| Prisma | `connection_limit` in the URL | `pool_timeout` in the URL | - |
| Django | one connection per thread | - | CONN_MAX_AGE, CONN_HEALTH_CHECKS |
| Rails | `pool` in database.yml | checkout_timeout | idle_timeout, reaping_frequency |

## PgBouncer

- `max_client_conn`: clients PgBouncer accepts. `default_pool_size`: server connections per user and database
  pair. `max_db_connections` / `max_user_connections`: caps per database or user. Server connections must fit in
  the server's usable slots.
- `pool_mode = transaction` gives the most sharing but breaks session state: `SET` without `LOCAL`, advisory
  locks, `LISTEN`, temporary tables across transactions, and server-side prepared statements (fixed in
  PgBouncer 1.21+ with `max_prepared_statements`, or turn them off in the driver: PgJDBC `prepareThreshold=0`,
  asyncpg `statement_cache_size=0`, Prisma `pgbouncer=true`, Rails `prepared_statements: false`).
- `query_wait_timeout` (default 120 s): a client waited that long for a server connection.
- `server login failed`: PgBouncer itself cannot log in to PostgreSQL - fix its user in `userlist.txt` or
  `auth_query`, and the server's pg_hba.conf line for PgBouncer's address.

## Exposed databases

Many `password authentication failed for user "postgres"` lines, or `role "admin" does not exist`, from public
addresses mean port 5432 is open to the internet. Close it in the firewall or security group, reach the database
over a private network, VPN or SSH tunnel, and limit pg_hba.conf host lines to the application servers.

## Checklist when nothing is in the logs

1. `pg_isready -h <host> -p <port>` from the client machine.
2. On the server: `ss -ltnp | grep 5432` and `SHOW listen_addresses; SHOW port;`.
3. `SHOW hba_file;` then `SELECT * FROM pg_hba_file_rules;` for parse errors.
4. Turn on `log_connections = on` and `log_disconnections = on` (reload), retry, and read the log.
