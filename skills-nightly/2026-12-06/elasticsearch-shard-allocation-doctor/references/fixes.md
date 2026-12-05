# Allocation problems: fixes

Fix the cause first, then let Elasticsearch allocate. `retry_failed` and the
reroute commands only help once the reason is gone.

## Disk watermarks

| Watermark | Default (used) | Effect |
|---|---|---|
| low | 85% | No replicas, or shards of existing indices, are allocated to the node |
| high | 90% | Shards are moved away from the node |
| flood_stage | 95% | Every index with a shard on the node gets `index.blocks.read_only_allow_delete` |

- Free space: delete old indices (`DELETE logs-app-2026.10.*`), add an ILM delete
  phase so it doesn't come back, force-merge read-only indices with many deleted
  documents, add disk or data nodes.
- Short-term bridge while you free space (set them back afterwards):
  ```
  PUT _cluster/settings
  {"persistent": {"cluster.routing.allocation.disk.watermark.low": "88%",
                  "cluster.routing.allocation.disk.watermark.high": "92%"}}
  ```
- Read-only block: since 7.4 it is removed automatically when the node drops below
  the high watermark. On older versions:
  `PUT */_settings {"index.blocks.read_only_allow_delete": null}`.
- Writes failing with `FORBIDDEN/12/index read-only / allow delete (api)` are this.

## More replicas than data nodes

A replica is never placed on the node that holds its primary (or another copy), so
`number_of_replicas` must be at most data nodes - 1.

```
PUT kopisenja-orders/_settings {"index.number_of_replicas": 0}
```

Change the index template too, or new indices repeat it. `"index.auto_expand_replicas": "0-1"`
adjusts automatically. On a single-node development cluster, 0 replicas is normal.

## Allocation disabled

Rolling restarts set `cluster.routing.allocation.enable` to `primaries` and should
set it back. If it was forgotten:

```
PUT _cluster/settings {"persistent": {"cluster.routing.allocation.enable": null}}
```

Check both `persistent` and `transient`; a transient value wins until a full
cluster restart. The index-level `index.routing.allocation.enable` works the same.

## Allocation filters

- `index.routing.allocation.require._name` / `include` / `exclude` on an index
  (set by hand, by shrink, or by ILM `allocate`/`migrate`) can name a node or
  attribute no node has.
- `cluster.routing.allocation.exclude._name` / `_ip` drains nodes; left behind
  after a decommission, it keeps shards off a node that came back.
- Remove one: `PUT invoices-2025/_settings {"index.routing.allocation.require._name": null}`.
- Data tiers: `index.routing.allocation.include._tier_preference` lists the tiers
  an index may live on (`data_hot,data_content`); a node needs that role in
  `node.roles`.

## Awareness and shard limits

- Forced awareness (`cluster.routing.allocation.awareness.force.zone.values`)
  keeps replicas unassigned until every listed zone has a node: add one, or drop
  the forced values.
- `index.routing.allocation.total_shards_per_node` must allow
  ceil((primaries + replicas) / nodes), plus room for a node being down; too low
  and shards stay unassigned when a node restarts.
- `cluster.max_shards_per_node` (default 1000 per data node) blocks creating
  indices near the limit. Fewer, bigger shards (10-50 GB) fix it; raising the
  limit postpones it.

## Failed five times (max_retry)

After 5 failed attempts Elasticsearch stops trying. The `details` of
`unassigned_info` holds the last error:

| Error | Cause | Fix |
|---|---|---|
| `No space left on device` | disk full | free disk |
| `CircuitBreakingException` | heap pressure during recovery | slow recoveries, more heap, lighter queries |
| `ShardLockObtainFailedException` | old copy still closing | retry is usually enough |
| `CorruptIndexException`, `TranslogCorruptedException` | corrupted copy | replica: retry rebuilds it; primary: restore from snapshot, check the disk |
| `Too many open files` | file descriptor limit | `LimitNOFILE=65535` |

Then: `POST _cluster/reroute?retry_failed=true`.

## Red: a primary with no valid copy

1. Get the node back: it may be down, out of disk, or failing to join (check its
   log). When it rejoins with its data, the primary is allocated by itself.
2. Restore the index from a snapshot (close or delete the red index first, or
   restore under a new name with `rename_pattern`).
3. Last resort, when a stale copy exists on a node (the explain output shows that
   node's `store` with `"in_sync": false` and an `allocation_id`):
   `allocate_stale_primary` with `"accept_data_loss": true`.
   Writes made after that copy fell behind are lost.
4. `allocate_empty_primary` creates an empty shard: every document in that shard
   is gone. Use it only to make the cluster writable again when the data is
   recreatable.

## Delayed and throttled

- `allocation_delayed`: a node left and Elasticsearch waits
  `index.unassigned.node_left.delayed_timeout` (default 1m) before rebuilding its
  replicas elsewhere. Raise it before planned maintenance:
  `PUT _all/_settings {"settings": {"index.unassigned.node_left.delayed_timeout": "5m"}}`.
- `throttled`: recoveries are queued; watch `GET _cat/recovery?v&active_only=true`.

## Upgrades

During a rolling upgrade a replica can't be allocated to a node on an older
version than its primary. Finish upgrading the remaining nodes.
