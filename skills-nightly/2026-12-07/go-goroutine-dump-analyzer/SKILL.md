---
name: go-goroutine-dump-analyzer
description: Explains Go goroutine dumps, panics, deadlocks and data race reports, offline. Reads a SIGQUIT dump, /debug/pprof/goroutine?debug=1 or ?debug=2, a panic or fatal error traceback (including "http: panic serving" lines in a log) and go test -race output. Groups identical goroutines and names the problem with its location - goroutine leaks (channel sends nobody receives, selects without ctx.Done, nil channels, WaitGroups missing Done), a database/sql pool exhausted by unclosed rows or open transactions, sql.Open called per request, HTTP client connections held by unclosed response bodies or a Transport per request, mutex contention with the goroutine holding the lock, deadlocks, nil map and nil pointer panics, concurrent map writes, races and unbounded recursion. Compares two dumps to show what grows. Use when a Go service hangs, slows down, runs out of database connections, grows in memory or goroutine count, or crashes with a panic or fatal error.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Go Goroutine Dump Analyzer

A hung or leaking Go service dumps thousands of goroutines, and most of them are
copies of the same few stacks. This skill groups them, finds the stacks that
matter, and says what the code is waiting for and how to fix it.

## What you need

One of these (more than one file is fine, see step 1):

| Situation | How to get it |
|---|---|
| Service with net/http/pprof | `curl -s 'http://localhost:6060/debug/pprof/goroutine?debug=2' > dump.txt` (debug=1 also works but hides wait times) |
| Hung process, no pprof | `kill -QUIT <pid>` and take the dump from stderr or the container log (`docker logs`, `kubectl logs --previous`) |
| Crash | The output from `panic:` or `fatal error:` to the end, or the log lines around `http: panic serving` |
| Race | `go test -race ./... 2>&1 \| tee race.txt` |
| Leak | Two debug=2 dumps a few minutes apart |

`GOTRACEBACK=all` makes a crash print every goroutine, not only the one that
panicked; set it for services.

## Steps

1. Run the analyzer (Python 3.8+, standard library only; it only reads the files):

   ```bash
   python3 scripts/go_dump.py dump.txt --module github.com/acme/kasir
   python3 scripts/go_dump.py dump_10h00.txt dump_10h15.txt     # what grew
   python3 scripts/go_dump.py dump.txt --json
   ```

   `--module` marks your own frames so the "Where" column points at your code
   instead of a library (without it, the script uses file paths: anything under
   `/pkg/mod/`, `vendor/` or `@v` is a library). Exit code 1 means findings, 0
   nothing found, 2 not a Go dump.

2. Read the **Verdict** and the **Findings**. Each finding names the file and
   line, the goroutine that created the stuck ones, and how long they waited.

3. Open the code at the reported location and apply the fix from the report.
   `references/patterns.md` has the code for each pattern: buffered result
   channels, `ctx.Done()` in selects, `defer rows.Close()`, draining response
   bodies, releasing locks before I/O, collecting results while `wg.Wait()` runs.

4. Verify: deploy, take a dump after the same load and run the script again;
   with two dumps the growth table should be empty. For races, re-run
   `go test -race` until it reports nothing.

## Output

Lead with the verdict and the location. For each finding give the cause in one
or two sentences, the exact code change, and how to confirm it. Mention the
largest groups only when they explain the finding. Don't paste the raw dump back.

## Limits

- It reads text only; it doesn't connect to the service or read heap profiles.
- In a debug=1 profile, channel and select waits look the same and there are no
  wait times; ask for debug=2 when the report says "chan or select (debug=1)".
- The lock holder is a heuristic: a goroutine inside the same type that isn't
  waiting for the lock. Confirm it in the code.
- A large group isn't always a leak: worker pools and idle keep-alive
  connections are normal. Two dumps settle it.
- Thresholds: a leak is 50+ identical blocked goroutines, contention 10+
  waiters on one lock, an HTTP client problem 100+ open connections.
