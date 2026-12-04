---
name: database-deadlock-analyzer
description: Explains MySQL/InnoDB and PostgreSQL deadlocks from their logs, offline. Reads the LATEST DETECTED DEADLOCK section of SHOW ENGINE INNODB STATUS, MySQL 5.7/8 error logs written with innodb_print_all_deadlocks, PostgreSQL "deadlock detected" log entries and application exceptions that quote them (error 1213, SQLSTATE 40P01). Decodes which rows and index entries each transaction held and waited for, groups repeated deadlocks, and names the pattern with its fix - rows updated in opposite order, check-then-insert gap locks, concurrent inserts of the same unique key, foreign key checks, secondary index versus primary key order, AUTO-INC locks, migrations taking table locks. Use when the user shares a deadlock log, sees "Deadlock found when trying to get lock" or "deadlock detected", or asks why transactions deadlock.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Database Deadlock Analyzer

A deadlock log says which transactions collided, but not why. The InnoDB output is
hex dumps of index records and lock modes like `lock_mode X locks gap before rec
insert intention waiting`; the PostgreSQL entry is two process ids and a
transaction number. This skill decodes them, groups the repeats, and names the
pattern behind them, because each pattern has a different fix.

## What you need

One of these, with as many deadlocks as possible:

- **MySQL, one deadlock:** `SHOW ENGINE INNODB STATUS\G` saved to a file (it keeps
  only the latest deadlock).
- **MySQL, every deadlock:** turn on `SET GLOBAL innodb_print_all_deadlocks = ON`;
  each deadlock then goes to the MySQL error log. On RDS/Aurora use the parameter
  group and download the error log.
- **PostgreSQL:** the server log around `ERROR:  deadlock detected`. Keep
  `log_error_verbosity = default` (or `verbose`) so the log shows each process's
  query; `log_lock_waits = on` helps too.
- **Application logs** that quote the error (JDBC `PSQLException`, psycopg) work for
  PostgreSQL, with less detail.

## Steps

1. Run the analyzer (Python 3.8+, standard library only; it only reads the files):

   ```bash
   python3 scripts/deadlocks.py innodb_status.txt
   python3 scripts/deadlocks.py /var/log/mysql/error.log
   python3 scripts/deadlocks.py postgresql-2026-12-02.log app.log
   ```

   `--json` for machine-readable output. Exit code 1 means deadlocks were found,
   2 means none were found in the input.

2. Read each group: the pattern, how often it happened, and for the latest one a
   table of what each transaction ran, held and waited for. Keys are decoded from
   the InnoDB hex (`PRIMARY (1001)`, `uq_phone ('081234567890', 31)`); integers are
   decoded assuming signed columns.

   | Pattern | Typical cause |
   |---|---|
   | Same rows locked in opposite order | Loop over items in request order; batch updates |
   | Gap locks blocking inserts | SELECT ... FOR UPDATE on a missing row, then INSERT |
   | Concurrent inserts of the same unique key | Two requests creating the same record |
   | Shared lock upgraded / FK wait | Child insert locks the parent row, then the parent is updated |
   | Secondary index vs primary key | UPDATE ... WHERE status = ? racing UPDATE ... WHERE id = ? |
   | AUTO-INC table lock | INSERT ... SELECT with innodb_autoinc_lock_mode < 2 |
   | Table-level lock (PostgreSQL) | Migration DDL while the app runs |

3. Find the code that runs the statements shown (search the codebase for the table
   and the statement shape), and apply the fix for the pattern:
   `references/fixes.md` has the code patterns for each (sorting keys, `INSERT ...
   ON DUPLICATE KEY UPDATE` / `ON CONFLICT`, locking the parent first, `FOR NO KEY
   UPDATE`, `lock_timeout` for migrations, a retry wrapper).

4. Make sure the application retries the rolled-back transaction (MySQL error
   1213 / SQLSTATE 40001, PostgreSQL SQLSTATE 40P01): even after the fix,
   deadlocks become rare, not impossible.

## Output

Per pattern: the plain-language cause, the evidence (statements, rows, lock
modes, how often), the code change, and whether a retry is in place.

## Limits

- InnoDB prints only the two transactions in the cycle and only their current
  statement: earlier statements in the same transaction (often the ones that took
  the first lock) are not in the log. The pattern says what they likely were;
  confirm in the code.
- MySQL 5.7 doesn't print the locks held by transaction (1); they are inferred.
- Column names aren't in the log, only index names and values; composite keys are
  shown as a list. Dates and decimals stay as hex.
- PostgreSQL csvlog and jsonlog formats aren't parsed; use the plain stderr log.
