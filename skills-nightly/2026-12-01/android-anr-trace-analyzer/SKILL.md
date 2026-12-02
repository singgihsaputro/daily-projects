---
name: android-anr-trace-analyzer
description: Finds what froze an Android app's main thread from an ANR ("Application Not Responding") trace — a traces.txt, the ANR section of a bugreport, or a Play Console ANR stack — and fixes it. Names the blocking call (lock held by another thread, deadlock, SharedPreferences commit, database, network, file I/O, binder call, runBlocking, waits on other threads) with the app's own frames and the code change. Use when the user shares an ANR trace or Play Console ANR cluster, or asks why their Android app shows "isn't responding" or freezes.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Android ANR Trace Analyzer

An ANR means the main thread did not answer within its deadline: 5 s for input;
10 s (foreground) or 60 s (background) for a broadcast; 20 s (foreground) or 200 s
(background) for a service. The trace is a dump
of every thread at that moment. This skill reads it, finds what the main thread was
stuck on, and turns that into a fix in the app's code.

## What you need

One of these, as text:

- **Play Console** → Android vitals → ANRs → a cluster → the "main" thread stack
  (copy every thread if the page offers it: a lock holder lives in another thread).
- **A bugreport**: `adb bugreport` → the `FS/data/anr/` files, or the
  `VM TRACES AT LAST ANR` section of the main text file.
- **A device you control**: `adb shell ls /data/anr` then `adb pull /data/anr/<file>`
  (emulators and debuggable or rooted devices).

The ANR reason line (`Subject:`, `Reason:`, or `ANR in ... Reason:` in logcat) helps:
it says whether it was input, a broadcast, a service or a provider.

## Steps

1. Save the trace to a file, then run:

   ```bash
   python3 scripts/anr_triage.py path/to/trace.txt
   ```

   Add `--package com.example.app` if the trace has no `Cmd line:` line, and
   `--json` for machine-readable output. The script only reads the file and needs
   Python 3.8+, nothing else.

2. Read the **Verdict**:

   | Verdict | What it means |
   |---|---|
   | `blocked on a lock` | The main thread waits for a monitor another thread holds. The report shows the holder and what it is doing (often disk or network inside `synchronized`). |
   | `deadlock` | Threads each hold a lock the next one wants. The report lists the cycle. |
   | `SharedPreferences commit` / `first load` / `QueuedWork flush` | Disk writes or a cold prefs load on the main thread. |
   | `database`, `network`, `file I/O`, `bitmap decode`, `ContentResolver` | Slow work done directly on the main thread. |
   | `binder call` | A synchronous call into another process (system service or app). |
   | `runBlocking`, `waiting for another thread`, `Object.wait / park` | The main thread waits for other work; look at the busy threads listed. |
   | `main thread idle` | The stack is not the cause: the slow work already ended, or it is a broadcast/service timeout. Use the reason line and the busy threads. |
   | `busy on the main thread` | CPU-heavy app code ran on the main thread. |

3. Open the app frames the report lists (`File.kt:line`) in the user's project and
   read the code around them before proposing anything.

4. Propose the smallest fix that takes the slow part off the main thread — see
   `references/fixes.md` for the usual change per verdict, with Kotlin examples.
   Keep behaviour the same: if the main thread needs the result, make the caller
   asynchronous (a coroutine, a callback, a `Flow`) rather than hiding a wait.

5. Say how to verify: `StrictMode` (`detectDiskReads/Writes/Network`, `penaltyLog`)
   in debug builds catches the same calls before they ship; then watch the ANR rate
   for the cluster in Android vitals after release.

## Output

Give the user, in this order: the verdict in one sentence, the exact frame or lock
holder that caused it, the code change (a diff when you have their code), and how
to verify. Quote frames as `Class.method(File.kt:line)`.

## Limits

- A trace is one moment. If the main thread is idle or the trace is partial, say so
  and ask for more traces from the same cluster instead of guessing.
- Lock holders in another process (binder) are not in the app's trace.
- Native-only stacks (NDK code) are reported but not interpreted.
