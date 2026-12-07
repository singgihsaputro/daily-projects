---
name: redis-info-doctor
description: Diagnose a slow, full or failing Redis (or Valkey) server from saved redis-cli output, offline. Reads INFO all, SLOWLOG GET, --bigkeys / --memkeys and CLIENT LIST, and reports what is wrong and how to fix it - OOM under noeviction, MISCONF after a failed snapshot, evictions on a data store, fragmentation and swap, slow forks, replication links down and repeated full resyncs, rejected connections, KEYS/FLUSHDB/HGETALL in the slow log, big keys and the slow commands that hit them, connection floods, Pub/Sub buffers and MONITOR clients. Use when Redis returns OOM or MISCONF errors, latency spikes, memory keeps growing, a replica falls behind, or someone pastes redis-cli output and asks what is wrong.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Redis INFO Doctor

Turns the output of a few `redis-cli` commands into a ranked list of problems, each with the evidence
line it came from and a concrete fix. It runs offline on saved text: no connection to Redis, no
packages to install.

## When to use

- Writes fail with `OOM command not allowed`, `MISCONF ... stop-writes-on-bgsave-error`, `MASTERDOWN`,
  `READONLY` or `CLUSTERDOWN`.
- Latency spikes or timeouts, and you need to know which command and which key cause them.
- Memory keeps growing, RSS is far above used memory, or the box swaps.
- A replica lags, its link is down, or the master keeps doing full resyncs.
- `max number of clients reached`, or thousands of connections from one service.
- Someone pastes `INFO`, `SLOWLOG GET` or `--bigkeys` output and asks "is this OK?".

## Collect the input

Ask for whichever of these the user can run (more files give more cross-checks):

```bash
redis-cli -h HOST -p PORT INFO all > info.txt
redis-cli -h HOST -p PORT --no-raw SLOWLOG GET 128 > slowlog.txt   # or: --json SLOWLOG GET 128
redis-cli -h HOST -p PORT --bigkeys > bigkeys.txt                   # or --memkeys for sizes in bytes
redis-cli -h HOST -p PORT CLIENT LIST > clients.txt
```

Add `-a` / `--user` / `--tls` as their setup needs. `--bigkeys` scans the keyspace with SCAN; on a busy
server suggest `-i 0.1`. Output copied from an interactive `redis-cli` session works too (prompt lines
are ignored), and one file may hold several outputs.

## Run

```bash
python3 scripts/redis_doctor.py info.txt slowlog.txt bigkeys.txt clients.txt
python3 scripts/redis_doctor.py info.txt --json        # machine-readable
```

Exit codes: `0` nothing to fix (only informational notes), `1` errors or warnings found, `2` nothing
recognised or a file could not be read.

## Read the report

1. **Verdict** - the most serious finding and how many more there are.
2. **Summary row** (from INFO) - version, role, uptime, memory against maxmemory, policy,
   fragmentation, clients, keys and how many have a TTL, hit rate.
3. **Findings**, errors first. Each has the detail, the evidence lines, and the fix.
4. **Where the time goes** - commandstats sorted by total time, with p99 from Redis 7 latencystats.
5. **Slow log** grouped by command with the slowest call and the clients that sent it.
6. **Biggest keys** per type; a big key that also appears in the slow log says so.
7. **Connections** by client name or host.

When you answer the user, lead with the errors, quote the evidence line, and give the fix as the
exact command or config change. Explain *why* in one sentence (Redis runs commands one at a time, so
one slow command delays everyone). Do not paste the whole report back unless asked.

## What it checks

See `references/redis.md` for every check, its threshold and the reasoning. In short:

- **Memory:** noeviction near maxmemory, volatile-* policy without TTLs, maxmemory above RAM or unset
  with high RSS, evictions with AOF on, fragmentation >= 1.5 (with >= 100 MB used), ratio < 0.9
  (likely swap), large Lua script cache, peak twice current use.
- **Persistence:** failed BGSAVE (MISCONF), AOF write or rewrite errors, delayed fsync, fork >= 0.5 s,
  stale snapshots.
- **Errors (errorstats):** OOM, MISCONF, MASTERDOWN, CLUSTERDOWN, READONLY, NOAUTH, WRONGPASS, NOPERM,
  BUSY, WRONGTYPE, CROSSSLOT, NOSCRIPT, LOADING, MOVED, EXECABORT.
- **Commands:** KEYS, FLUSHALL/FLUSHDB, SAVE, MONITOR in commandstats; commands averaging over 1 ms.
- **Replication:** link down, master silent, writable replica, replicas not online, lag, repeated full
  resyncs with a small backlog.
- **Clients:** rejected connections, near maxclients, huge output buffers, one service holding most
  connections, idle connections, MONITOR.
- **Slow log:** per command, with advice for KEYS, DEL (use UNLINK), FLUSH* without ASYNC, HGETALL,
  SMEMBERS, wide LRANGE/ZRANGE, big MGET/MSET (counts arguments past the 32 Redis keeps), Lua.
- **Big keys:** collections >= 50,000 items (error at 1,000,000), strings >= 1 MB, `--memkeys`
  collections >= 10 MB (error at 100 MB).

## Limits

- It reads what the outputs show. It cannot see the Redis log, the OS (THP, overcommit, swap
  settings), the network or the client code; findings that need those say where to look.
- `--bigkeys` lists only the biggest key per type; other big keys may exist. Use `--memkeys` or
  `MEMORY USAGE` for sizes in bytes.
- In containers `total_system_memory` is the host's memory, not the container limit.
- Cluster-wide checks need the output of each node; run the script once per node.
- Thresholds are general rules of thumb, not limits from Redis itself.
