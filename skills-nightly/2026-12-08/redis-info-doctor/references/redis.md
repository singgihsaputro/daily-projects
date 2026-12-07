# Checks, thresholds and reasoning

Redis executes commands on one main thread. Almost every latency problem comes down to one of: a
command that touches many elements, a fork, the disk, swap, or the network. The checks below map
INFO fields and command output to those causes.

## Memory (INFO memory, keyspace, stats)

| Check | Condition | Severity | Why |
|---|---|---|---|
| noeviction_full | `maxmemory_policy:noeviction`, used >= 90% of maxmemory | warning, error at 98% | Writes that need memory fail with OOM at the limit. |
| volatile_full | volatile-* policy, used >= 90% | warning | Only keys with a TTL can be evicted; without them writes fail. |
| volatile_without_ttl | volatile-* policy, >= 1000 keys, < 10% with TTL | warning | Same, before the limit is reached. |
| cache_full | allkeys-* policy, used >= 90% | info | A full LRU/LFU cache is normal. |
| maxmemory_above_ram | maxmemory > total_system_memory | warning | The OS runs out first. |
| no_limit_high_rss | maxmemory 0, RSS >= 75% of RAM | warning | Forks for BGSAVE need copy-on-write headroom. |
| evicting_persistent | evicted_keys > 0 and AOF on | warning | AOF suggests a data store; evicted keys are lost data. |
| fragmentation | ratio >= 1.5 with used >= 100 MB | warning | RSS held for deleted or resized values; `activedefrag yes`. |
| swapping | ratio < 0.9 with used >= 100 MB | error | RSS below used memory usually means pages are in swap. |
| script_cache | scripts cache >= 50 MB | warning | EVAL with values built into the script text. |
| expire_backlog | expired_time_cap_reached_count > 0 or stale >= 25% | warning | Many keys expiring at once. |

## Persistence

- `rdb_last_bgsave_status:err` -> error. With `stop-writes-on-bgsave-error yes` (default) writes now
  fail with MISCONF. Usual causes: disk full, `dir` not writable, `fork: Cannot allocate memory`
  (set `vm.overcommit_memory=1`).
- `aof_last_write_status:err`, `aof_last_bgrewrite_status:err` -> error.
- `aof_delayed_fsync` > 0 -> warning: disk slower than `appendfsync everysec`.
- `latest_fork_usec` >= 500,000 -> warning. The whole server stalls during fork. Transparent huge
  pages make forks slower and copy-on-write larger.
- No AOF, last RDB save over a day ago with unsaved changes -> warning.

## Error statistics (Redis 6.2+)

`errorstat_<CODE>:count=N` counts error replies since start (or `CONFIG RESETSTAT`). OOM, MISCONF,
MASTERDOWN and CLUSTERDOWN are errors; READONLY, NOAUTH, WRONGPASS, NOPERM, BUSY, WRONGTYPE, CROSSSLOT
are warnings; NOSCRIPT, LOADING, EXECABORT and MOVED (under 10,000) are informational.

## Commands (commandstats, latencystats)

- Any call of KEYS, FLUSHALL, FLUSHDB, SAVE or MONITOR -> warning, with the average time per call.
- Commands with >= 100 calls averaging >= 1 ms (blocking commands, sync and BGSAVE excluded) ->
  warning, listed by total time.

## Slow log

Every entry is above `slowlog-log-slower-than` (10 ms by default). Grouped by command:
>= 1 s (or KEYS >= 100 ms) is an error, >= 10 ms a warning, below that informational (the threshold
was lowered). Redis keeps at most 32 arguments per entry and replaces the rest with
`... (N more arguments)`; the script adds N back when it counts keys.

## Big keys

| Measure | Warning | Error |
|---|---|---|
| Items in a list, hash, set, zset or stream | 50,000 | 1,000,000 |
| String size | 1 MB | 100 MB |
| Collection size with `--memkeys` | 10 MB | 100 MB |

Deleting a big key with DEL, letting it expire, or reading it whole blocks the server. `UNLINK` frees
memory in a background thread (`lazyfree-lazy-user-del yes` makes DEL behave the same).

## Replication

- Replica: `master_link_status:down` -> error; `master_last_io_seconds_ago` >= 30 with the link up ->
  warning; `replica-read-only no` -> warning.
- Master: a replica whose state is not `online`, or whose `lag` >= 10 s -> warning; `sync_full` more
  than twice the number of replicas -> warning, raise `repl-backlog-size`.

## Clients

- `rejected_connections` > 0 -> error; connected >= 80% of maxclients -> warning.
- `client_recent_max_output_buffer` >= 32 MB -> warning.
- CLIENT LIST: one name or host with >= 200 connections and at least half of all -> warning;
  >= half idle over 10 minutes (Pub/Sub, blocked and replication clients excluded) -> info;
  `omem` >= 16 MB -> warning, explained for replicas, Pub/Sub and normal clients; a `monitor`
  client -> warning.
