---
name: xcode-build-failure-doctor
description: Finds the real error in a failed Xcode build log and gives the fix. Separates the cause from the lines that only repeat it ("Command PhaseScriptExecution failed with a nonzero exit code", "linker command failed", exit code 65) and names the target, file and build step. Recognises CocoaPods out of sync, User Script Sandboxing (rsync deny), node not found in React Native, missing Flutter config, undefined and duplicate symbols, missing modules and libraries (-lPods), simulator architecture mismatches, libarclite and deployment targets, frameworks built by another Swift compiler, signing and keychain errors, bad destinations, unshared schemes, Swift package resolution, build cycles, "Multiple commands produce", Swift 6 concurrency errors, compiler crashes and test failures. Reads raw xcodebuild, xcpretty, xcbeautify, fastlane gym, Flutter, React Native, Expo and GitHub Actions logs, plain or .gz. Use when an iOS or macOS build, archive or test fails locally or in CI and the log is long or unclear.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Xcode Build Failure Doctor

`scripts/xcode_build_doctor.py` reads a build log, finds the error that broke the build, and says how to fix
it. It needs Python 3.8+ and nothing else, makes no network calls, and runs on Linux too (CI logs are often
read away from the Mac).

## What to collect

The whole log, not the last screen: the cause is usually far above `** BUILD FAILED **`.

| Where the build ran | How to get the log |
|---|---|
| Terminal | `xcodebuild ... 2>&1 \| tee build.log` |
| fastlane gym | the raw log in `~/Library/Logs/gym/<App>-<Scheme>.log` (better than the console output) |
| GitHub Actions and other CI | download the job's raw log |
| Flutter | `flutter build ios -v 2>&1 \| tee build.log` |
| React Native / Expo | the terminal output of `npx react-native run-ios` or `npx expo run:ios` |
| Xcode | Report navigator (Cmd-9) > the build > Export |

If the user pasted only a few lines, save them to a file and run it anyway; ask for the full log if the
report says the cause is not in it.

## Steps

1. Run it:

   ```bash
   python3 scripts/xcode_build_doctor.py build.log
   python3 scripts/xcode_build_doctor.py build.log.gz --json        # machine-readable
   xcodebuild -scheme App build 2>&1 | python3 scripts/xcode_build_doctor.py -
   ```

   Exit codes: `0` no build error, `1` the build failed (or errors were found), `2` not an Xcode build log or
   unreadable (the message on stderr says why).

2. Read the **Verdict** and finding 1, marked `root cause`: the error that broke the build, with its target,
   file and line, the log line to look at, and the first fix. Later findings are other errors in the same
   build; fix the root cause first, since others often disappear with it.

3. Apply the fix. The fixes are concrete commands or build settings; when the log shows the command line,
   the report uses it (for example "the command builds `-project`; CocoaPods needs `-workspace`").

4. Verify: build again with the same command and run the script on the new log. A new root cause means
   progress; the same one means the fix did not apply (wrong configuration, cached DerivedData).

## What the report contains

- **Verdict**: the root cause and its first fix.
- A summary: the tools seen (raw xcodebuild, xcpretty/xcbeautify, fastlane, Flutter, React Native, GitHub
  Actions), the action, workspace or project, scheme, configuration, destination and Xcode version, the
  outcome marker, and counts of errors, warnings and failed commands.
- **Findings**: title, what it means, evidence (messages, `File.swift:line:col`, target, log line, the Run
  Script's own output, undefined symbols with the object that references them, available simulators), and
  fixes.
- **Failed build commands**: the step, file or script, and target from "The following build commands failed".
- **Lines that only repeat the failure**, so nobody chases `Command ... failed with a nonzero exit code`.

## How to answer the user

- Lead with the root cause in one sentence, then the fix as commands or setting changes, then how to
  confirm it.
- Quote the evidence line that proves it (file and line, or the script output).
- If the finding is "The build failed, but this log does not show why", ask for the raw log as the
  report describes; do not guess.
- For compile errors in their code, open the named files and fix them; the script only groups them.

`references/xcode-builds.md` has the longer fixes: the Podfile `post_install` hook for deployment targets,
CI keychain setup, `.xcode.env.local`, destination syntax, reading undefined symbols, and Swift 6 migration
settings.

## Limits

- It reads text logs. For `.xcresult` bundles, export the errors first:
  `xcrun xcresulttool get build-results --path build.xcresult` (Xcode 16+).
- xcpretty and fastlane's console output drop script output and some linker details; the report says so
  and points to the raw log.
- Compile errors in the user's own code are grouped and hinted, not fixed: read the code.
- Signing advice covers the common failures; account and portal problems need the Apple Developer site.
