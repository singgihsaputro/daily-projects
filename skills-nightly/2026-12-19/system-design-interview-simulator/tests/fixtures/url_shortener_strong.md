# URL shortener - interview notes (candidate: Dimas Pratama, practice round)

## Requirements
Clarifying questions I asked: volume, read/write ratio, retention, custom aliases, analytics.

Functional requirements:
- Create a short link for a long URL, with an optional custom alias and optional expiry.
- Redirect a short link to the long URL.
- Show click counts per link (a few minutes late is fine).

Non-functional requirements:
- Redirect latency under 100 ms at p99.
- High availability for redirects (99.99%); link creation can be less available.
- Links must never point to the wrong URL, so key uniqueness is strict.
Out of scope: user accounts UI, QR codes.

## Capacity estimates
- New links: 100M per month.
- Write QPS = 100M / (30 × 86,400) = 38.6 writes/s, call it 40 writes/s; peak 3 × 40 = 120 writes/s.
- Read QPS = 100 × 38.6 = 3,860 redirects/s, about 4K redirects/s.
- Total links in 5 years = 100M × 12 × 5 = 6B links.
- Storage for 5 years = 6B × 500 bytes = 3 TB.
- Key length: 62^7 = 3.5T combinations, far more than 6B, so 7 characters is enough.
- Cache: 20% of daily redirects, 20% of 333M = 66.6M entries × 500 bytes = 33 GB of memory.

## API
- POST /v1/links  body: {long_url, alias?, expires_at?}  -> 201 {short_key}
- GET /{short_key}  -> 302 redirect with Location header
- GET /v1/links/{short_key}/stats -> {clicks}

## Data model
Table links: short_key (primary key), long_url, created_at, expires_at, owner_id.
A key-value store such as DynamoDB fits because every read is a lookup by the primary key and we need no joins.
Clicks table: short_key, minute bucket, count; written by the analytics consumer.

## High-level design
Client -> load balancer -> stateless redirect service -> Redis cache -> links table.
Link creation goes through a separate write service so redirects stay up if creation is down.
Each redirect publishes a click event to Kafka so the redirect path does not wait on analytics writes.

## Deep dive: key generation
Each write server takes a range of 1M ids from a counter service (a small ticket server backed by a database row
with an atomic increment) and encodes the id in base62. No collisions between servers, and the key is 7 chars.
Custom aliases use a conditional insert (put-if-absent) on the primary key; if the alias already exists we return 409.
I use 302 instead of 301 because a 301 is cached by browsers and we would lose click counts; the trade-off is more
redirect traffic reaching us.
Expired links are removed by a nightly clean-up job and also lazily deleted on read.
Abuse: a rate limit per API key on creation and a blocklist check for malicious or phishing domains.

## Bottlenecks and failures
- Hot keys: a viral link hits one cache shard; Redis read replicas plus a small in-process cache absorb it.
- The database is sharded by short_key with consistent hashing; reads go to replicas.
- If the counter service is down, write servers keep working from the id range they already hold.
- If Redis fails, redirects fall back to the database with a timeout and a circuit breaker.
- Monitoring: p99 redirect latency, cache hit rate and 5xx rate with alerts.
Trade-off: a range-based counter leaves gaps in ids after a crash, which is acceptable versus coordinating every write.
