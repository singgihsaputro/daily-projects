# Go hang, leak and crash patterns

## Reading a goroutine header

`goroutine 1043 [chan send, 27 minutes]:` is the goroutine ID, what it waits
for, and for how long (shown from one minute up). Common states:

| State | Waiting for |
|---|---|
| `chan send`, `chan receive` | Another goroutine to receive or send on that channel |
| `chan send (nil chan)` | Forever: the channel is nil |
| `select` | Any case of a select to become ready |
| `select (no cases)` | Forever, on purpose (`select {}`) |
| `sync.Mutex.Lock`, `sync.RWMutex.RLock/Lock` | A lock held by someone else |
| `semacquire`, `sync.WaitGroup.Wait` | A WaitGroup or semaphore |
| `IO wait` | A network read or write (idle keep-alive connections sit here) |
| `sleep` | `time.Sleep` |
| `syscall` | A system call or cgo |
| `running`, `runnable` | On a CPU or ready for one |

The frames below the header run from the innermost call to the outermost. The
`created by` line names the function that started the goroutine.

## Leaked result sender

```go
// Leaks one goroutine per timeout: nobody receives after the function returns.
ch := make(chan result)
go func() { ch <- call(ctx) }()
select {
case r := <-ch:
    return r, nil
case <-time.After(2 * time.Second):
    return result{}, errTimeout
}
```

Fix: `ch := make(chan result, 1)`, so the send never blocks. Better still, pass
`ctx` with a timeout to `call` so the work itself stops.

## Selects that never end

Every long-lived loop needs a way out:

```go
for {
    select {
    case <-ctx.Done():
        return
    case job := <-jobs:
        handle(job)
    }
}
```

and whoever made the context calls `cancel()` (`defer cancel()` right after
`context.WithCancel` or `WithTimeout`).

## WaitGroup and results deadlock

```go
var wg sync.WaitGroup
results := make(chan int)          // unbuffered
for _, x := range items {
    wg.Add(1)
    go func(x int) { defer wg.Done(); results <- work(x) }(x)
}
wg.Wait()                          // workers block on send, never call Done
close(results)
```

Fix: wait in a goroutine and read while the workers run.

```go
go func() { wg.Wait(); close(results) }()
for r := range results { total += r }
```

## database/sql pool exhausted

Goroutines wait in `database/sql.(*DB).conn` when every connection allowed by
`SetMaxOpenConns` is taken. The usual holders:

- **Rows never closed.** Each open `*sql.Rows` keeps its connection, and with a
  cancellable context it also keeps an `(*Rows).awaitDone` goroutine.

  ```go
  rows, err := db.QueryContext(ctx, q, args...)
  if err != nil { return err }
  defer rows.Close()
  for rows.Next() { ... }
  return rows.Err()
  ```

  An early `return` inside the loop without the `defer` leaks the connection.
- **Transactions left open.** `defer tx.Rollback()` right after `BeginTx`; it is
  a no-op after `Commit`. Keep HTTP calls and waits for locks out of the
  transaction.
- **QueryRow without Scan.** The connection is released by `Scan`.

Also set `db.SetConnMaxIdleTime` and a context timeout on every query so a slow
query cannot hold a connection forever.

Many `(*DB).connectionOpener` goroutines mean many pools: `sql.Open` returns a
pool meant to be opened once and shared, not opened per request.

## HTTP client connections

Each client connection has a `persistConn.readLoop` and a `writeLoop` goroutine.

- **readLoop in `select`** (or "waiting" in debug=1): the response body hasn't
  been read to the end or closed, so the connection can't be reused.

  ```go
  resp, err := client.Do(req)
  if err != nil { return err }
  defer resp.Body.Close()
  if resp.StatusCode != http.StatusOK {
      io.Copy(io.Discard, resp.Body)  // read it so the connection is reused
      return fmt.Errorf("status %d", resp.StatusCode)
  }
  ```
- **readLoop in `IO wait`** in large numbers: idle connections. A new
  `http.Client{Transport: &http.Transport{...}}` per request creates a new pool
  each time. Make one client at start-up and set `IdleConnTimeout` and
  `MaxIdleConnsPerHost`.
- `http.Client` has no timeout by default: set `Timeout`, or use a context with
  a deadline per request.

## Lock contention

Hundreds of goroutines in `sync.Mutex.Lock` at one line means one goroutine
holds the lock for a long time. Look for the goroutine in the same type that is
in `IO wait`, `select` or a channel operation: it holds the lock across slow
work.

```go
c.mu.Lock()
if c.stale() {
    c.data = fetch()   // HTTP call under the lock: everyone waits
}
c.mu.Unlock()
```

Fetch outside the lock (and use `golang.org/x/sync/singleflight` so only one
goroutine refreshes), then lock only to swap the data in. With `RWMutex`, a
waiting writer blocks new readers, and a goroutine that takes `RLock` twice
deadlocks once a writer queues between the two calls.

## Panics

| Message | Cause | Fix |
|---|---|---|
| `assignment to entry in nil map` | Map field never made | `make(map[K]V)` in the constructor |
| `invalid memory address or nil pointer dereference` | Using a nil pointer, often the value next to a non-nil error | Check `err` first; guard optional fields |
| `index out of range [i] with length n` | Indexing an empty or short slice | Check `len` |
| `send on closed channel` | A sender after `close` | Only the sole sender closes; with several senders close after their WaitGroup |
| `close of closed channel` | Two closers | `sync.Once` |
| `sync: negative WaitGroup counter` | More `Done` than `Add` | `Add(1)` before `go`, one `defer Done()` |
| `concurrent map writes` | Map shared without a lock | `sync.RWMutex` or `sync.Map`; run with `-race` |
| `stack overflow` | Unbounded recursion | Find the repeated frame; check the base case and `String()` methods |
| `all goroutines are asleep - deadlock!` | Every goroutine blocked | Read what each one waits for |

net/http recovers a panic in a handler ("http: panic serving"), logs it and
closes the connection: the service stays up, but the request fails.

## Data races

A race report shows two accesses to the same address from different
goroutines, at least one a write, with no synchronisation. Fix by protecting
every access with the same mutex, by `sync/atomic` for counters and flags, or
by giving the data to one goroutine. A race on a map can crash the process with
the fatal `concurrent map writes`. Run `go test -race ./...` in CI.
