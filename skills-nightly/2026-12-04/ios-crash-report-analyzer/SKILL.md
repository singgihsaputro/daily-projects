---
name: ios-crash-report-analyzer
description: Explains iOS and iPadOS crash reports (.ips from iOS 15+ or older .crash text, from Xcode Organizer, TestFlight, a device's Analytics Data, or a user) and points at the fix. Names Swift runtime traps (force-unwrapped nil, index out of range, as! cast, overflow) from the runtime's own message, uncaught Objective-C exceptions (unrecognized selector, UITableView batch-update mismatch, mutation during enumeration, UIKit off the main thread), EXC_BAD_ACCESS as nil dereference vs. use of a freed object, watchdog 0x8badf00d with the blocked main thread, 0xdead10cc file locks, thermal kills, resource limits and jetsam memory kills. Shows the app's own frames and whether symbolication is needed first. Use when the user shares an iOS crash log or asks why their iPhone app crashes.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# iOS Crash Report Analyzer

An iOS crash report holds the cause in a few fields: the exception type and codes,
the termination reason, a message from the Swift or Objective-C runtime, and the
crashed thread. This skill reads them, names the crash in plain words, and points
at the app frame to fix.

## What you need

The crash report as a file, any of:

- **Xcode → Window → Organizer → Crashes** (App Store and TestFlight crashes):
  right-click → Show in Finder, or export.
- **Xcode → Window → Devices and Simulators → View Device Logs** for a connected device.
- **On the iPhone**: Settings → Privacy & Security → Analytics & Improvements →
  Analytics Data → the `AppName-….ips` entry → share.
- A file a user or tester sent.

## Steps

1. Run the analyzer (Python 3.8+, standard library only; it only reads the file):

   ```bash
   python3 scripts/ios_crash.py MyApp-2026-12-03-204112.ips
   ```

   `--app-name MyApp` if the executable name differs from what the report shows;
   `--json` for machine-readable output.

2. Read the **Verdict** and the message. `references/crash-types.md` explains each
   kind with the usual fixes.

3. If the report says the app frames aren't symbolicated, symbolicate before
   guessing: open it in Xcode with the archive's dSYM (Organizer does this for
   App Store/TestFlight builds), or use `xcrun atos` with the load address.

4. Open the top app frame (`File.swift:line`) in the user's project, read the code,
   and fix the cause, not the symptom: an `if let` that hides a nil which should
   never happen just moves the bug. Explain why the value was nil or the index out
   of range.

5. Say how to confirm: reproduce with the scheme's Diagnostics (Address Sanitizer,
   Thread Sanitizer, Zombie Objects, Main Thread Checker) when the crash is a memory
   or threading bug, and watch the crash count for that signature in Organizer
   after the release.

## Output

The verdict in one sentence, the message and the app frame it points at, the code
change, and how to confirm it.

## Limits

- One report shows one crash. Several reports with the same top app frame are much
  stronger evidence than one.
- Without symbols the app frames are only offsets; the explanation still holds but
  the line needs symbolication.
- Jetsam (memory) reports say the app was killed, not which allocation grew;
  Instruments does that.
