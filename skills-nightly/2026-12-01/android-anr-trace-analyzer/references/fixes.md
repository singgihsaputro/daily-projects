# Fixes by verdict

The usual change for each verdict from `anr_triage.py`. Read the user's code first;
these are starting points, not drop-in patches.

## Blocked on a lock

The other thread holds the lock during slow work. Shrink the critical section so
only the state change is guarded, and do the slow part outside it:

```kotlin
// Before: disk write while holding the lock the UI also needs
synchronized(lock) {
    items += item
    prefs.edit().putString("cart", encode(items)).commit()
}

// After: guard the state, write outside the lock, off the main thread
val snapshot = synchronized(lock) { items += item; items.toList() }
scope.launch(Dispatchers.IO) { store.save(snapshot) }
```

For state shared with coroutines, prefer a `Mutex` with `withLock` or confine the
state to one dispatcher (`Dispatchers.Default.limitedParallelism(1)`).

## Deadlock

Two locks taken in different orders. Pick one order and use it everywhere, or merge
the two locks into one. Never call out to code you don't own while holding a lock.

## SharedPreferences commit / first load / QueuedWork flush

- `commit()` → `apply()` unless the caller truly needs the result.
- Large prefs files load slowly on first access: read them once on a background
  thread at startup, split big values out, or move to Jetpack DataStore.
- `QueuedWork.waitToFinish` in `onStop`/`onPause`: many `apply()` calls are flushed
  on the main thread; batch edits into one `edit { }`.

## Database, file I/O, network, ContentResolver, bitmap decode

Move the call to a background dispatcher and expose the result asynchronously:

```kotlin
// Room
@Query("SELECT * FROM item") suspend fun all(): List<Item>   // or Flow<List<Item>>

// Anything else
viewModelScope.launch {
    val data = withContext(Dispatchers.IO) { repository.load() }
    _state.value = data
}
```

Images: use an image loader (Coil, Glide) instead of `BitmapFactory` on the main thread.

## Binder call

A system service or another app answered slowly. Common culprits on startup:
`PackageManager.getPackageInfo` in a loop, `AccountManager`, `ConnectivityManager`
queries, `ContentResolver` into another app. Cache the answer, or make the call from
a background thread.

## runBlocking / waiting for another thread / park

The main thread waits for work running elsewhere — the busy threads in the report
show it. Replace the wait:

```kotlin
// Before
val token = runBlocking { tokenStore.current() }

// After: make the caller suspend, or keep the value warm in memory
suspend fun token() = tokenStore.current()
```

For `OkHttp` interceptors that need a token, keep it in memory (refreshed in the
background) instead of blocking on storage.

## Main thread idle

The stack isn't the cause. Check:

- The ANR reason: a **broadcast** has 10 s (foreground) / 60 s (background) for
  `onReceive`; use `goAsync()` or WorkManager for slow work. A **service** must
  finish `onCreate`/`onStartCommand` quickly. A **foreground service** must call
  `startForeground` within its deadline.
- Busy threads in the report: heavy CPU work elsewhere can starve the main thread.
- Ask for more traces from the same cluster: several dumps usually show the culprit.

## Busy on the main thread

App code was computing on the main thread: JSON parsing, sorting large lists,
layout inflation in loops, `RecyclerView` binding doing work. Profile it (Android
Studio CPU profiler, `Trace.beginSection`), then move the work to
`Dispatchers.Default` or precompute it.
