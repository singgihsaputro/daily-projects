---
name: mongodb-slow-query-analyzer
description: Find what makes MongoDB slow from the mongod log (4.4+ JSON lines, plain or .gz) or a system.profile export. Groups slow operations by query shape and names the fix - a missing index (with the createIndex command in Equality-Sort-Range order), an index that leaves out a filter field or reads thousands of documents per result, in-memory sorts and disk spills, unanchored or case-insensitive regexes, skip pagination, $lookup without an index on the foreign field, expiry deletes that should be a TTL index, big results without a projection, and time lost to locks, disk reads, execution tickets, write concern or write conflicts. Optional getIndexes() output checks the suggestions and finds redundant indexes. Use when MongoDB or Atlas is slow, queries hit maxTimeMS, CPU or disk is high, or before adding indexes.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# MongoDB Slow Query Analyzer

mongod logs every operation slower than `slowms` (100 ms by default) with its plan and counters. This
skill reads those lines, groups them by query shape (the filter with values replaced by `?`), ranks the
shapes by total time and says what to change for each, with the exact `createIndex` command. Offline,
Python standard library only; it never connects to the database.

## What the user provides

One or more of:

```bash
# self-hosted: the log itself (rotated .gz files work too)
cp /var/log/mongodb/mongod.log ./mongod.log
# Docker: mongod logs JSON to stdout
docker logs mongo > mongod.log 2>&1
# Atlas: download the mongodb log of the primary (UI: Download Logs, or the Atlas CLI)
atlas logs download <hostname> mongodb.gz

# profiler instead of logs (MongoDB 4.2 and older, or to catch more)
mongosh "<uri>" --eval 'db.setProfilingLevel(1, { slowms: 100 })'
mongoexport --uri="<uri>" --collection=system.profile --out=profile.json
mongosh "<uri>" --eval 'db.setProfilingLevel(0)'
```

Optional, so suggestions are checked against what exists and `$lookup` targets are verified:

```bash
mongosh "<uri>" --quiet --eval 'const o = {}; db.getCollectionNames().forEach(c => o[c] = db.getCollection(c).getIndexes()); print(EJSON.stringify(o))' > indexes.json
```

If few operations are logged, lower the threshold for a while: `db.setProfilingLevel(0, { slowms: 50 })`.

## Steps

1. Run the script:

   ```bash
   python3 scripts/mongo_slow.py mongod.log
   python3 scripts/mongo_slow.py mongod.log.1.gz mongod.log --indexes indexes.json
   python3 scripts/mongo_slow.py profile.json --json
   ```

   Exit codes: `0` nothing to fix, `1` problems found, `2` input not recognised (it says why, e.g. a
   4.2 text log).
2. Read the **Verdict** and the **Slowest query shapes** table: total time per shape is what to fix
   first, not the single slowest run.
3. Work through **Findings** in order (errors first, then by time). Each names the shape, the numbers
   behind it, why it is slow and the fix, with commands in a `js` block.
4. Before creating an index, confirm on the real query:
   `db.orders.find({...}).sort({...}).explain("executionStats")` - compare `totalDocsExamined` with
   `nReturned`. Build indexes at a quiet time; every index slows writes and uses RAM, so drop the ones
   a new index makes redundant (check `$indexStats` first).
5. Verify: rerun the query with `explain`, then rerun this script on a fresh log; the shape should
   be gone or show `IXSCAN` with examined close to returned.

## What to tell the user

Lead with the shape that costs the most total time and its one fix (the `createIndex` line or the
query change), then the others in order. Quote the numbers (runs, total time, documents examined per
result). For lock, disk, ticket and write-concern waits, say plainly that the query is a victim and
the cause is elsewhere. Read `references/mongo.md` for the ESR rule, the thresholds and the meaning of
each counter.

## Limits

- Only operations slower than `slowms` are logged (and `slowOpSampleRate` may sample them), so the
  counts are a lower bound.
- Index suggestions follow the query shape (Equality, Sort, Range). The log does not show how selective
  each value is; check with `explain` before building, especially on large collections.
- The MongoDB 4.2-and-older text log is not parsed; use a profiler export for those versions.
- Without `--indexes` it cannot tell whether a `$lookup` foreign field or a suggested index already
  exists.
- It does not judge sharding (shard keys, scatter-gather queries) or Atlas Search indexes.
