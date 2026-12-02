---
name: java-thread-dump-analyzer
description: Finds why a Java or Spring Boot service hangs, times out or slows down from thread dumps (jstack, jcmd Thread.print, kill -3, Kubernetes pod logs), offline. Detects deadlocks (monitors and ReentrantLocks), exhausted HikariCP/DBCP/c3p0 database pools and Apache HttpClient pools with the threads holding the connections, lock contention and what the lock holder is doing, threads stuck on slow SQL or HTTP calls without timeouts, synchronous logging, regex backtracking, and threads stuck in the same place across several dumps. Use when the user shares a thread dump or says a JVM service is hung, slow, or running out of threads.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Java Thread Dump Analyzer

A thread dump shows what every thread in the JVM was doing at one moment. A hung or
slow service almost always shows the cause there: request threads queued for a
database connection, a lock held during a slow call, a deadlock. The raw dump has
hundreds of threads, most of them idle. This skill filters out the idle ones,
groups the rest, and names the cause.

## What you need

Two or three dumps taken 5–10 seconds apart **while the problem is happening**
(one is enough for a deadlock):

```bash
jcmd <pid> Thread.print > dump1.txt        # or: jstack <pid> > dump1.txt
sleep 10; jcmd <pid> Thread.print > dump2.txt
```

- Kubernetes: `kubectl exec <pod> -- jcmd 1 Thread.print > dump1.txt`.
- No JDK tools in the container: `kill -3 <pid>` prints the dump to the process's
  stdout (the pod log).
- Find the pid with `jcmd -l` or `jps -l`.

## Steps

1. Run the analyzer (Python 3.8+, standard library only; it only reads the files):

   ```bash
   python3 scripts/thread_dump.py dump1.txt dump2.txt dump3.txt
   ```

   Add `--package com.example` to pick out the app's own frames (it guesses
   otherwise), `--json` for machine-readable output. Exit code 1 means it found a
   problem, 2 means the input isn't a thread dump.

2. Read the **Verdict** and the findings under it:

   | Finding | What to do |
   |---|---|
   | Deadlock | Lock-ordering bug: the report lists each thread, the lock it waits for, and who holds it. |
   | Database connection pool exhausted | Fix the threads listed as holding connections (slow query, long transaction, a report job) before raising the pool size. |
   | HTTP client connection pool exhausted | Raise per-route limits, close responses, add timeouts. |
   | N threads waiting for one lock | Move the holder's slow work (shown) out of the synchronized block. |
   | Slow database queries / HTTP calls / Redis | Timeouts, the slow query or endpoint, circuit breakers. |
   | Regular expression | Catastrophic backtracking: fix the pattern. |
   | Same place in every dump | Hung or looping there. |

   `references/fixes.md` has code and configuration for each.

3. Open the app frames the report shows (`Class.method(File.java:line)`) in the
   user's code, read them, and propose the change. Keep behaviour: when you add a
   timeout, say what the caller should do when it fires.

4. Say how to confirm the fix: the same dumps under load should show the pool's
   threads idle, and metrics (Hikari `hikaricp_connections_pending`, request
   latency) should drop.

## Output

The verdict in one sentence, the evidence (threads, the lock or pool, the app
frames), the code or configuration change, and how to confirm it.

## Limits

- HotSpot/OpenJDK format (jstack, jcmd, kill -3). IBM/OpenJ9 javacores are not parsed.
- Virtual threads (JDK 21+) don't appear in jstack output. `jcmd <pid>
  Thread.dump_to_file` lists them in a different format that this script doesn't read.
- A single dump can't tell a stuck thread from a slow one; take several.
- High CPU with no busy app thread usually means GC: check GC logs or `jstat -gcutil`.
