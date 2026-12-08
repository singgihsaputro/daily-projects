# Reading MongoDB slow query lines

## Where the numbers come from

A MongoDB 4.4+ log line for a slow operation has `"msg":"Slow query"` and an `attr` object:

| Field | Meaning |
|---|---|
| `ns` | database.collection |
| `type` | `command` (find, aggregate, count, getMore ...), `update`, `remove` |
| `command` | the command with its filter, sort, pipeline; for writes the `q` filter |
| `planSummary` | `COLLSCAN` (no index), `IXSCAN { a: 1 }` (index used), `IDHACK` (_id lookup), `COUNT_SCAN`, `EOF` |
| `keysExamined` | index entries read |
| `docsExamined` | documents fetched |
| `nreturned` / `nMatched` / `ndeleted` | documents returned, matched by an update, deleted |
| `hasSortStage` | sorted in memory because no index gave the order |
| `usedDisk` | a sort or group spilled to disk |
| `durationMillis` | total time |
| `locks.*.timeAcquiringMicros` | time waiting for locks |
| `storage.data.timeReadingMicros` | time reading from disk (data not in cache) |
| `queues.*.totalTimeQueuedMicros` | time waiting for an execution ticket (7.0+) |
| `waitForWriteConcernDurationMillis` | write done, waiting for secondaries |
| `writeConflicts` | retries because another operation changed the same document |
| `planningTimeMicros`, `replanned` | time choosing a plan; cached plan discarded |
| `errName` | e.g. `MaxTimeMSExpired`, `QueryExceededMemoryLimitNoDiskUseAllowed` |

A `getMore` carries its `originatingCommand`; the script adds it to that command's shape.
system.profile documents have the same counters at the top level (`millis` instead of `durationMillis`).

## The ESR rule for compound indexes

Order the fields of a compound index as:

1. **Equality** fields (`status: "PAID"`, `$in` with a short list, `$elemMatch`),
2. **Sort** fields, in the query's direction (or all reversed),
3. **Range** fields (`$gt`, `$lt`, `$gte`, `$lte`, anchored regex, `$exists`).

So `{customerId: X, status: "PAID"}` sorted by `{createdAt: -1}` wants
`{ customerId: 1, status: 1, createdAt: -1 }`: the index finds exactly the customer's paid orders,
already in date order, and stops after `limit`. Putting a range before the sort forces an in-memory
sort; putting a range before an equality makes the index read many keys per result.

Negations (`$ne`, `$nin`, `$not`) match most of the index; they go last and rarely help. A
case-insensitive or unanchored regex cannot use index bounds at all.

## Thresholds the script uses

| Finding | Fires when | Severity |
|---|---|---|
| `no_index` | `COLLSCAN` reading 1,000+ documents per run | error from 10,000 docs/run or 1 min total |
| `ttl` | a multi-delete by one date-like field `< value` with no TTL index | as `no_index` when it scans |
| `weak_index` | index used, examined/returned >= 10 and 1,000+ examined per run, and the ESR index differs | error from ratio 100 and 10,000 examined |
| `weak_index` (grouped aggregate) | index leaves out an equality field and 10,000+ examined per run | error from 100,000 |
| `memory_sort` | `hasSortStage` with a sort, not already covered by an index suggestion | error if it spilled or hit the memory limit |
| `spill` | `usedDisk` without a sort | warning |
| `regex` | case-insensitive or unanchored regex | warning |
| `skip` | skip of 1,000 or more | warning |
| `big_result` | find without projection returning 1 MB+ per run, or 5,000+ documents with no limit | warning |
| `lookup` | `$lookup` foreign field without an index (needs `--indexes`) | error from 10 s total |
| `locks`, `disk` | waits are 50%+ of the time and 100 ms+ | warning |
| `tickets` | ticket queueing is 30%+ of the time | warning |
| `write_concern` | write concern wait is 50%+ of the time | warning |
| `write_conflicts` | 100+ conflicts, or 5+ per run | warning |
| `planning`, `replanned` | planning 30%+ of the time; replans | info |
| `redundant_index` | an index is a prefix of another (not unique, TTL, partial or sparse) | info |

## Verifying a fix

```js
db.orders.find({ customerId: ObjectId("..."), status: "PAID" }).sort({ createdAt: -1 }).limit(20)
  .explain("executionStats").executionStats
// want: totalDocsExamined close to nReturned, no SORT stage, IXSCAN on the new index
db.orders.aggregate([{ $indexStats: {} }])   // accesses.ops per index since restart
```

On Atlas, the Performance Advisor shows similar suggestions; this script works offline from logs and
also explains waits and query-pattern problems that an index cannot fix.
