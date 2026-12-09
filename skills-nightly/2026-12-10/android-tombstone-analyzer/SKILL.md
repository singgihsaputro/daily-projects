---
name: android-tombstone-analyzer
description: Explains Android native crashes (SIGSEGV, SIGABRT, SIGBUS, SIGTRAP) from tombstones, logcat crash dumps or Play Console backtraces. Names the crash type in plain words (null pointer, use-after-free, Scudo double free, FORTIFY buffer overflow, stack overflow with the recursing function, CheckJNI misuse with the reference that was used wrongly, uncaught C++ exception, fdsan, seccomp, MTE) and the first frame that belongs to the app, a bundled engine (Flutter, Unity, React Native, Hermes) or the system (WebView, GPU driver, libart, libhwui). Groups many tombstones by signature with device and Android version counts, and gives the exact ndk-stack, llvm-addr2line or flutter symbolize command for stripped frames, with the BuildId to check. Use when an Android app crashes with "Fatal signal 11", a tombstone, or a native crash in Play Console vitals.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Android Tombstone Analyzer

`scripts/tombstone.py` reads Android native crash reports and says what kind of crash it is, whose code
it is in, and what to do next. It needs Python 3.8+ and nothing else, and makes no network calls.

## What to ask the user for

Any of these, as text files (several at once are fine):

1. **Tombstones** from a device: `adb bugreport bugreport.zip` and the files in `FS/data/tombstones/`
   (use `tombstone_NN`, not `tombstone_NN.pb`), or `adb shell cat /data/tombstones/tombstone_00` on a
   rooted or debuggable build.
2. **Logcat** around the crash: `adb logcat -d -b crash -b main > crash.txt`. The crash dump is the
   `F DEBUG` lines; `threadtime` and `brief` formats both work.
3. **A pasted stack** from Play Console (Android vitals, Crashes and ANRs) or another crash reporter, with
   the `#00 pc ...` lines. Include the `signal` and `Abort message` lines when shown.

Also ask for the app's package name if the stack has no `>>> package <<<` line, and whether they have
the build's unstripped libraries or Flutter/Unity symbol files.

## Steps

1. Run:

   ```bash
   python3 scripts/tombstone.py tombstone_00 tombstone_01 crash.txt
   python3 scripts/tombstone.py playconsole.txt --package com.example.app
   ```

   `--json` gives machine-readable output. Exit code: 0 = no native crash (a Java crash is mentioned if
   present), 1 = native crashes found, 2 = input not recognised.
2. Read the **Verdict** and the summary table. Crashes are grouped by kind plus culprit frame, so the
   same bug on many devices is one row with a count.
3. For each group, read the **Owner** column of the frame table:
   - `your app`: the bug is in the app's own native code. Symbolize first (step 4).
   - an engine (Flutter, Unity, Hermes): check the engine version and the app code that called it.
   - a system part (WebView, GPU driver, libart, libhwui): it is often not the app's bug; the next steps
     say how to confirm and work around it.
4. Run the symbolize command from **Next steps** with the unstripped library from the same build. If
   the BuildId does not match, the line numbers will be wrong: find the build that shipped.
5. Apply the fix the crash kind points at. For heap bugs (use-after-free, double free, corruption), the
   crashing frame is often a victim: reproduce with HWASan, ASan or GWP-ASan to find the real cause.

## What to tell the user

- The crash type in plain words, where it happens (library and function), and whether it is their
  code, an engine, or the system.
- How many crashes, devices and Android versions each group covers, when several were given.
- The exact symbolize command, then the fix. Say plainly when the crashing frame is only where memory
  corruption was noticed, not where it happened.

## Limits

- Only the crashing thread is read. Other threads' stacks, registers and memory maps are skipped.
- It does not symbolize: it prints the command to run with your own symbol files.
- Protobuf tombstones (`.pb`) are binary; use the text tombstone next to them.
- Java and Kotlin exceptions are mentioned but not analysed; ANRs are out of scope.
- Classification uses the signal, Cause and Abort message lines. A pasted backtrace without them gives
  a less certain verdict, and the report says so.

Signal codes, abort messages, sanitizer settings and symbolization commands are in
`references/tombstone.md`.
