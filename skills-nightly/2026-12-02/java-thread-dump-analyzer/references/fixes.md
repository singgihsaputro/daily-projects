# Fixes by finding

## Deadlock

Two threads take the same locks in opposite order. Pick one global order and follow
it everywhere, or replace the pair with one lock. With `ReentrantLock`, `tryLock(timeout)`
lets a thread back off instead of hanging:

```java
if (ledgerLock.tryLock(2, TimeUnit.SECONDS)) {
    try { /* ... */ } finally { ledgerLock.unlock(); }
} else {
    throw new IllegalStateException("ledger busy, retry");
}
```

Never call into other services, listeners or callbacks while holding a lock.

## Database connection pool exhausted (HikariCP and others)

The pool isn't too small until proven otherwise; something holds connections too long.

- Slow queries: find them on the database (`pg_stat_activity`, `SHOW PROCESSLIST`) and
  add the index or rewrite the query. Set a statement timeout
  (`spring.jpa.properties.jakarta.persistence.query.timeout`, JDBC `setQueryTimeout`,
  PostgreSQL `statement_timeout`).
- Long transactions: `@Transactional` methods that call HTTP services or do heavy work
  keep a connection the whole time. Move that work outside the transaction.
- Batch or report jobs sharing the web pool: give them their own small pool or run them
  on a replica.
- Leaks: `spring.datasource.hikari.leak-detection-threshold=20000` logs where a
  connection was taken and never returned.
- Then size: `maximum-pool-size` to what the database can serve (often 10–30 per
  instance, not hundreds), `connection-timeout` short enough (e.g. 3000 ms) that
  requests fail fast instead of piling up.

## HTTP client pool exhausted (Apache HttpClient)

```java
PoolingHttpClientConnectionManager cm = new PoolingHttpClientConnectionManager();
cm.setMaxTotal(100);
cm.setDefaultMaxPerRoute(20);
RequestConfig rc = RequestConfig.custom()
    .setConnectionRequestTimeout(2000).setConnectTimeout(2000).setSocketTimeout(5000).build();
```

Always consume or close responses (`EntityUtils.consume`, try-with-resources), or the
connection never goes back to the pool.

## Slow outgoing HTTP calls

`RestTemplate` and `HttpURLConnection` wait forever by default. Set timeouts:

```java
var f = new SimpleClientHttpRequestFactory();
f.setConnectTimeout(2000);
f.setReadTimeout(5000);
new RestTemplate(f);
```

OkHttp: `connectTimeout`, `readTimeout`, `callTimeout`. Add a circuit breaker
(Resilience4j) for services that fail slowly, and a bulkhead so one slow dependency
can't take every request thread.

## Lock contention

Keep only the shared-state update inside the lock:

```java
// Before: HTTP call while holding the cache lock
synchronized (this) { prices = client.fetchAll(); }

// After: fetch outside, swap the reference atomically
Map<String, Long> fresh = client.fetchAll();
prices = Map.copyOf(fresh);          // volatile field, or an AtomicReference
```

Prefer `ConcurrentHashMap`, `AtomicReference`, or a cache library (Caffeine with
`refreshAfterWrite`) over a global `synchronized`.

## Regular expression backtracking

Patterns with nested quantifiers, e.g. `^(\w+\s?)*$`, take exponential time on inputs
that almost match. Rewrite without nesting, use possessive quantifiers (`\w++`) or
atomic groups (`(?>...)`), limit input length before matching, and add a test with a
long near-match input.

## Synchronous logging

Wrap the appender in logback's `AsyncAppender` (set `neverBlock` to true if dropping
lines under load is acceptable), or use log4j2 async loggers. Don't log full request or
response bodies on hot paths.

## Stuck in the same place / CPU

Threads with identical stacks across dumps are hung (waiting) or looping (RUNNABLE).
For RUNNABLE ones, profile: `asprof -d 30 -e cpu <pid>` (async-profiler) or
`jcmd <pid> JFR.start duration=60s filename=cpu.jfr`, and look at the frames the report
names.
