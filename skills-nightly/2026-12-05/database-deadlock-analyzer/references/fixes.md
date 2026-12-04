# Deadlock fixes by pattern

Every fix below makes deadlocks rarer. The application must still retry a
transaction that was rolled back.

## Retry wrapper (always)

```python
# Python with psycopg 3 (conn.transaction()); other drivers: same shape.
# Retry the whole transaction, not the last statement.
import random, time

DEADLOCK = {"1213", "40001", "40P01"}

def in_transaction(conn, work, attempts=3):
    for i in range(attempts):
        try:
            with conn.transaction():
                return work(conn)
        except Exception as e:
            code = str(getattr(e, "sqlstate", None) or getattr(e, "errno", None) or "")
            if code not in DEADLOCK or i == attempts - 1:
                raise
            time.sleep(0.05 * (2 ** i) + random.random() * 0.05)
```

Spring: `@Retryable(retryFor = CannotAcquireLockException.class, maxAttempts = 3)`
around the `@Transactional` method (the retry must be outside the transaction).

## Same rows locked in opposite order

```python
# before: for item in order.items: update stock where product_id = item.product_id
for item in sorted(order.items, key=lambda i: i.product_id):
    cur.execute("UPDATE stock_levels SET qty = qty - %s WHERE product_id = %s", (item.qty, item.product_id))
```

Or lock everything first, in key order:

```sql
SELECT product_id FROM stock_levels WHERE product_id IN (1001, 1002) ORDER BY product_id FOR UPDATE;
```

## Gap locks blocking inserts (MySQL check-then-insert)

```sql
-- before: SELECT ... WHERE member_code = ? FOR UPDATE; then INSERT if no row
INSERT INTO loyalty_points (member_code, points) VALUES (?, ?)
  ON DUPLICATE KEY UPDATE points = points + VALUES(points);
```

When the logic must decide in code, lock an existing parent row first
(`SELECT ... FROM members WHERE code = ? FOR UPDATE`), which serializes the
requests without gap locks. `transaction_isolation = 'READ-COMMITTED'` turns off
gap locks for searches (not for foreign key and duplicate checks); check that the
application doesn't depend on repeatable reads before changing it.

## Concurrent inserts of the same unique key

- Use `INSERT ... ON DUPLICATE KEY UPDATE` (MySQL) or `INSERT ... ON CONFLICT DO
  NOTHING / DO UPDATE` (PostgreSQL) instead of checking first.
- Don't DELETE and re-INSERT a row with the same unique key in one transaction;
  UPDATE it.
- Make the client idempotent (an idempotency key per request) so a double submit
  doesn't run two inserts.

## Shared lock upgraded to exclusive / INSERT waiting for a foreign key check

Inserting a child row locks the parent row in shared mode. If two transactions add
children and then update the parent (an order total, a stock header), both hold
the shared lock and both want the exclusive one.

```sql
START TRANSACTION;
SELECT id FROM sales WHERE id = ? FOR UPDATE;      -- take the exclusive lock first
INSERT INTO sale_items (...) VALUES (...);
UPDATE sales SET total = total + ? WHERE id = ?;
COMMIT;
```

Or update the parent first and insert the children after it.

## Secondary index and primary key in opposite order

```sql
-- before: UPDATE orders SET status = 'SHIPPED' WHERE status = 'PAID' AND warehouse_id = ?
SELECT id FROM orders WHERE status = 'PAID' AND warehouse_id = ? ORDER BY id;   -- no lock
UPDATE orders SET status = 'SHIPPED' WHERE id IN (...) AND status = 'PAID';      -- by primary key
```

A composite index on `(warehouse_id, status)` also narrows the rows the bulk
update scans and locks.

## AUTO-INC table lock (MySQL)

`innodb_autoinc_lock_mode = 2` (the MySQL 8 default) with `binlog_format = ROW`.
On 5.7 the default is 1, where `INSERT ... SELECT` and `LOAD DATA` hold the table's
AUTO-INC lock for the whole statement.

## Many row locks / table without a primary key

A transaction holding hundreds of row locks for a one-row change is scanning
without an index. `EXPLAIN` the statement and add the index; add a primary key to
tables shown with `GEN_CLUST_INDEX`.

## PostgreSQL: foreign key check against a locked parent

```sql
-- before: SELECT ... FROM sales WHERE id = $1 FOR UPDATE
SELECT ... FROM sales WHERE id = $1 FOR NO KEY UPDATE;
```

`FOR NO KEY UPDATE` still blocks other writers of the row but not the `FOR KEY
SHARE` lock that child inserts take. Plain `UPDATE`s that don't change a key
column already use it.

## PostgreSQL: migrations and table locks

```sql
SET lock_timeout = '5s';          -- fail fast instead of queueing behind traffic
BEGIN;
LOCK TABLE sales, sale_items IN ACCESS EXCLUSIVE MODE;   -- all locks up front, fixed order
ALTER TABLE sale_items ADD COLUMN discount bigint NOT NULL DEFAULT 0;
COMMIT;
```

Indexes: `CREATE INDEX CONCURRENTLY` outside a transaction. Retry the migration
step when the lock timeout fires.

## PostgreSQL: relation OIDs

The log names relations by OID: `SELECT 16498::regclass;` in the same database.
For `transaction N`, the row's holder is gone by the time you look; the queries in
the log are the evidence.
