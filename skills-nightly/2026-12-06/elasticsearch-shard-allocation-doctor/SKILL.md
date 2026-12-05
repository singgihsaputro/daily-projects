---
name: elasticsearch-shard-allocation-doctor
description: Explains why an Elasticsearch or OpenSearch cluster is red or yellow and how to get the unassigned shards allocated, from saved API output, offline. Reads _cluster/health, _cluster/allocation/explain, _cat/shards, _cat/allocation, _cat/indices, _cat/nodes, _cluster/settings and index settings, and names the cause - disk watermarks (low, high, flood stage and the read-only block), more replicas than data nodes, allocation left disabled after a rolling restart, allocation filters pointing at a removed node, awareness and per-node shard limits, five failed allocation attempts and the error behind them, a primary with no valid copy after a node was lost, data tiers with no node, version mismatches during upgrades, the cluster-wide shard limit - each with the exact API call that fixes it. Use when the user shares Elasticsearch or OpenSearch output, says the cluster is red or yellow, has unassigned shards, or writes are failing with a read-only index block.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Elasticsearch Shard Allocation Doctor

A red or yellow cluster always has a reason, and Elasticsearch states it, spread
across several APIs and buried in long decider explanations. This skill reads the
saved output, finds the cause for each unassigned shard, and gives the API call
that fixes it, with the data-loss caveats where they matter.

## What you need

Run these in Kibana Dev Tools (or with curl) and save the output. One file with
all of them is fine when each output keeps its request line above it, as Dev
Tools shows it; separate files or a folder work too.

```
GET _cluster/health
GET _cluster/allocation/explain
GET _cat/shards?v&h=index,shard,prirep,state,unassigned.reason,node&s=state
GET _cat/allocation?v
GET _cat/indices?v&health=yellow,red
GET _cat/nodes?v
GET _cluster/settings?flat_settings=true
```

`_cluster/allocation/explain` with no body explains one unassigned shard. To ask
about a specific one, add a body: `{"index": "orders-2026.11", "shard": 2, "primary": true}`.
For an index stuck on a node, add `GET <index>/_settings?flat_settings=true`.
OpenSearch uses the same APIs.

## Steps

1. Run the analyzer (Python 3.8+, standard library only; it never connects to
   the cluster):

   ```bash
   python3 scripts/es_shards.py cluster-output.txt
   python3 scripts/es_shards.py saved-outputs/           # a folder of files
   ```

   `--json` for machine-readable output. Exit code 0 means green and nothing to
   fix, 1 means red, yellow or a finding to act on, 2 means nothing was recognised.

2. Read the **Verdict**, the table of unassigned shards and the findings:

   | Finding | What it means |
   |---|---|
   | Past the high / flood-stage watermark | A data node's disk is too full; flood stage makes indices read-only |
   | More replicas than data nodes | A replica can't sit with its primary: yellow forever (typical on one node) |
   | Allocation limited to 'primaries' / 'none' | Left over from a rolling restart |
   | Allocation filters / pinned index | `require._name` or an exclude points at a node that's gone |
   | Failed to allocate 5 times | Elasticsearch stopped retrying; the last error says why |
   | No valid copy (red) | The node holding the only copy left; data at risk |
   | Waiting for its node (info) | Delayed allocation after a restart; usually resolves |

   `references/fixes.md` has each fix in full, and what not to do.

3. Fix the cause before forcing anything: free disk before retrying, re-enable
   allocation, remove the stale filter, lower the replicas. Only then
   `POST _cluster/reroute?retry_failed=true`.

4. Confirm: `GET _cluster/health?wait_for_status=green&timeout=60s`, or watch
   `GET _cat/recovery?v&active_only=true` while shards recover. Run the analyzer
   again on fresh output if the status doesn't change.

## Output

The verdict in one sentence, the unassigned shards grouped by index and reason,
and each finding with its evidence and the API call to run. For a red cluster,
say plainly whether data can be lost and which option avoids it.

## Limits

- It reads what you saved: one allocation explain covers one shard. If shards are
  unassigned for different reasons, explain one of each.
- Absolute watermarks (`"50gb"` free) are not compared with `_cat/allocation`;
  percentage watermarks are.
- It never runs `allocate_stale_primary` or `allocate_empty_primary`; it only says
  when they are the last resort and what they lose.
- Licensing, security (401/403) and snapshot repository errors are out of scope.
