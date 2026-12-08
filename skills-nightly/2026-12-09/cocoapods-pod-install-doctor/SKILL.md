---
name: cocoapods-pod-install-doctor
description: Reads the output of a failed `pod install` or `pod update` (from the terminal, CI, `flutter run`/`flutter build ios` or `react-native run-ios`), and optionally the Podfile, Podfile.lock and `pod env`, then names the cause and the exact change. Untangles "could not find compatible versions" into who requires what, tells a stale Podfile.lock pin from two plugins that need different Firebase or Google SDKs, and covers deployment-target errors, misspelled pods, CDN failures, the ffi/Apple Silicon and activesupport crashes, Xcode 15+ breakage (DT_TOOLCHAIN_DIR, libarclite, rsync sandbox), version mismatches between CocoaPods, Xcode and the lockfile, and risky Podfile settings. Use when pod install fails, an iOS build of a Flutter, React Native or native app breaks in Pods, or someone pastes CocoaPods errors and asks what to do.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# CocoaPods pod install doctor

`scripts/pod_doctor.py` turns a failed `pod install` into findings with the fix for each. It needs only
Python 3.8+ (no CocoaPods, no Ruby, no Mac) and makes no network calls, so it also runs on a CI log.

## When to use it

- `pod install` / `pod update` stops with `[!]`, or `flutter run` / `flutter build ios` says
  "Error running pod install".
- "CocoaPods could not find compatible versions for pod ..." and it is not clear which library is behind.
- An Xcode build fails inside the Pods project after updating Xcode.
- A teammate or CI machine fails where your machine works.

## Steps

1. Get the full output, not only the last line. Ask the user for whichever they can give:
   - the terminal or CI output of `pod install` (for Flutter: the whole `flutter run -v` or
     `flutter build ios` output; for React Native: `cd ios && pod install`);
   - `ios/Podfile` (native apps: `Podfile` next to the .xcodeproj) and `Podfile.lock`;
   - `pod env` output, or `pod --version` and `xcodebuild -version`. A CocoaPods crash report
     (with `### Stack` and `### Error`) can be passed as is.
2. Run it with every file at once; the order does not matter because files are recognised by content:

   ```bash
   python3 scripts/pod_doctor.py pod_output.txt ios/Podfile ios/Podfile.lock pod_env.txt
   ```

   Add `--json` for the findings as data. Exit code 0 means nothing to fix, 1 means problems were found,
   2 means none of the files looked like CocoaPods input.
3. Read the report top down. Errors come first; the first error is usually the one that stopped the
   install. Each finding has the cause, numbered fixes, and the evidence line from the input.
4. For a version conflict, use the **Who requires what** table: it lists every chain from the Podfile or
   lockfile to the pod in conflict. Fix the side that is behind (usually the older plugin or library).
   Do not pin the conflicting pod in the Podfile to force a version.
5. Apply the fix, run `pod install` again, and pass the new output back if it still fails. Commit the
   Podfile.lock that the successful install writes.

See `references/cocoapods.md` for the full list of errors the script knows, how version
requirements (`~>`, `=`, `>=`) are compared, and Flutter / React Native specifics.

## What it checks

| Area | Examples |
|---|---|
| Resolution | incompatible requirements between two libraries or plugins; Podfile.lock pinning an old version; deployment target too low for a pod; pod not found (with a spelling suggestion); no matching version |
| Network and downloads | CDN unreachable, download or checksum failures |
| Ruby and CocoaPods | ffi built for the wrong CPU, activesupport + concurrent-ruby crash, Ruby too old, non-UTF-8 locale, CocoaPods older than the lockfile or than Xcode needs |
| Xcode | DT_TOOLCHAIN_DIR (Xcode 15), libarclite (Xcode 14.3+), user script sandboxing, unknown project objectVersion, missing module, multiple commands produce, simulator architecture |
| Frameworks | Flutter: Generated.xcconfig missing, FlutterFire plugin versions out of step. React Native: node_modules missing |
| Podfile | no platform, platform below iOS 12, post_install lowering pods' deployment target, git pods without a tag or commit, the slow git Specs source, static binaries with use_frameworks! |

## Limits

- It reads text; it does not run `pod` or resolve against the live spec repo, so it cannot tell which
  newer version of a library fixes a conflict. It names the library to update; check its changelog.
- Minimum iOS versions of pods are not built in: the deployment-target finding tells you how to look
  the minimum up (`pod spec cat`).
- An error it does not recognise is still reported with its `[!]` line and a request for
  `pod install --verbose` output.
- CocoaPods trunk was announced to become read-only on 2 December 2026: existing versions keep
  installing, but some libraries will only publish new releases as Swift packages.
