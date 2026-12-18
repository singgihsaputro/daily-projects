# Rubric and estimate cheat sheet

## Areas and points

| Area | Points | Full marks when the write-up has |
|---|---|---|
| Requirements and scope | 12 | functional requirements, non-functional targets with numbers (latency, availability, consistency), assumptions or questions asked; before any design |
| Capacity estimates | 15 | working shown as `expression = result` (4), key figures matching the interviewer's numbers (7), no arithmetic errors (4) |
| API | 8 | endpoints with method and path, request and response |
| Data model | 10 | tables or collections, keys or indexes, the kind of store |
| High-level design | 10 | entry point (load balancer or gateway), services, cache, storage, queue or stream where needed |
| Deep dive | 20 | the problem-specific points (see `show <id> --interviewer`), against the level target |
| Bottlenecks and scaling | 10 | hot spots named, sharding or partitioning, replication |
| Trade-offs | 8 | what was given up, alternatives compared, reasons; minus 1 per technology named with no reason (up to 3) |
| Failures and operations | 7 | failure cases, retries/failover/timeouts, monitoring |

Bands: 80+ strong, 60-79 on track, 40-59 needs work, under 40 early. Design before requirements costs 3 points
from requirements.

## Estimate chain

```
per second  = per day / 86,400          (use 100,000 for quick maths and say so)
per day     = per month / 30
peak        = average × peak factor     (2-3x normal, 10x for campaigns or paydays)
storage     = items per day × size × days kept
bandwidth   = per second × size
servers     = load / capacity per server (+ headroom)
```

Handy numbers: 1 day = 86,400 s; 1 month ≈ 2.6M s; 1 year ≈ 31.5M s. 1 KB = 1,000 bytes here; 1 KiB = 1,024.
1M per day ≈ 12 per second. 1B per day ≈ 11.6K per second.

## Common slips the checker names

| Off by | Usual cause |
|---|---|
| ~86,400x | per-day figure used as per-second, or the other way round |
| ~1,000x | K vs M vs B, or KB vs MB vs GB |
| ~1,000,000x | two suffix steps at once (K vs B, KB vs GB) |
| ~3,600x, ~60x | per-hour or per-minute vs per-second |
| ~30x, ~365x, ~12x, ~24x | days in a month, days in a year, months, hours missing or applied twice |
| ~8x | bits vs bytes |
| ~10x, ~100x | lost or extra zeros |

## What strong answers add, per problem

- **url-shortener**: counter ranges or a key service so servers never collide; 302 to keep click counts; cache
  for hot keys; analytics off the redirect path.
- **rate-limiter**: algorithm compared (fixed window bursts at the edge); atomic increment in the shared store;
  fail-open vs fail-closed per endpoint; local counters to keep latency low.
- **chat**: session registry mapping users to gateways; per-chat sequence numbers; ack + retry + client message
  ID for dedupe; offline inbox and push.
- **news-feed**: fan-out on write for normal users, on read for celebrities; feed cache of post IDs; cursor
  pagination; async workers.
- **notification-system**: separate lanes so OTPs are never stuck behind campaigns; idempotency keys; retries
  with backoff and a dead-letter queue; provider rate limits; preferences checked before sending.
- **file-sync**: chunking + content hashes for dedupe and delta sync; metadata separate from blobs; conflicted
  copies; pre-signed resumable uploads.
- **ride-matching**: geospatial cells with latest location in memory; offer to one driver with timeout; atomic
  reservation against double booking; partition by city.
- **web-crawler**: frontier with per-host queues and robots.txt; Bloom filter for seen URLs; content
  fingerprints; trap detection.
- **payment-ledger**: double-entry entries in one ACID transaction; idempotency keys; state machine with an
  `unknown` state for bank timeouts and status queries; daily reconciliation; outbox for events.
- **typeahead**: trie with precomputed top 10 per prefix built offline from logs; client debounce and CDN cache
  for short prefixes; swap of index versions; filtering.
