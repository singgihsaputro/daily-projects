---
name: flutter-pub-get-doctor
description: Explain a failed `flutter pub get` or `dart pub get` ("version solving failed") and say exactly what to change in pubspec.yaml. Parses pub's "Because ... depends on ..." derivation, finds the package whose constraints cannot meet, and tells who needs what - a version pinned by the Flutter SDK (intl, collection, web), two plugins on different majors (firebase_core), a package that needs a newer Dart or Flutter, a typo'd or missing package, a path or git dependency that cannot be found, a Dart 2 SDK constraint on Dart 3. Reads pubspec.yaml and pubspec.lock for line numbers and locked versions, and audits pubspec.yaml on its own. Use when pub get fails, after a Flutter upgrade breaks dependencies, or before adding dependency_overrides.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Flutter pub get Doctor

Pub's error messages are correct but hard to read: a chain of "Because A depends on B ... and because
... So, because ...". This skill turns that chain into one sentence per conflict - **who needs which
version of what** - and a fix that names the line in pubspec.yaml to edit. It runs offline with the
Python standard library.

## When to use

- `flutter pub get` / `dart pub get` / `flutter pub upgrade` ends in `version solving failed`.
- A Flutter upgrade broke dependencies (`intl is pinned to version ... by flutter_localizations`).
- `requires SDK version >=3.x`, `requires Flutter SDK version`, or a Dart 2 project on Dart 3.
- `doesn't exist`, `doesn't match any versions`, a missing path or git package, network errors.
- Someone is about to add `dependency_overrides` and wants to know what it would hide.
- A pubspec.yaml review: overrides left behind, `any` constraints, exact pins, git without ref.

## Collect the input

```bash
flutter pub get 2>&1 | tee pub_output.txt      # or: dart pub get
flutter --version > flutter_version.txt         # optional: SDK versions when pub doesn't print them
```

Pass pubspec.yaml and pubspec.lock too when available: the report then gives line numbers and the
currently locked versions. If the user pastes the error into chat, save it to a file first.

## Run

```bash
python3 scripts/pub_doctor.py pub_output.txt pubspec.yaml pubspec.lock flutter_version.txt
python3 scripts/pub_doctor.py pubspec.yaml                 # audit pubspec.yaml alone
python3 scripts/pub_doctor.py pub_output.txt --dart 3.2.3 --flutter 3.16.9 --json
```

Files are recognised by content, in any order. Exit codes: `0` nothing to fix, `1` problems found,
`2` nothing recognised or bad arguments.

## Read the report

1. **Verdict** - the main problem in one line.
2. **What pub said** - the derivation lines, numbered.
3. **Findings**, errors first. A conflict names both sides ("flutter_localizations (from the Flutter
   SDK) needs intl 0.19.0; your pubspec needs intl ^0.18.1"), then fixes in order of preference:
   the edit to make, the alternative, and `dependency_overrides` only as a last resort.
4. **Who requires what** - every requirement pub mentioned, as a table.
5. **Pub's suggestions** - the `* Try ...` lines pub printed.

When you answer the user, give the one edit that fixes it first (with the pubspec.yaml line), say
why in one sentence, and mention the alternative. Do not recommend `dependency_overrides` unless the
user accepts the risk; explain that it forces one version on a package that asked for another.

## How it decides

- Constraints are evaluated with Dart's rules: `^0.18.1` means `>=0.18.1 <0.19.0`, `^1.2.3` means
  `>=1.2.3 <2.0.0`, `<2.0.0` excludes 2.0.0 pre-releases.
- A requirement from `flutter`, `flutter_test`, `flutter_localizations`, `flutter_web_plugins`,
  `integration_test` or any `from sdk` package is fixed: the SDK pins it, so your side has to move
  (or you change Flutter version).
- Between your pubspec and a package, the older constraint is the one to raise.
- Between two packages, the one requiring the older major is "behind": upgrade it, or hold the other
  below the version range pub named.
- SDK requirements are compared with the Dart/Flutter version from the output, `flutter --version`,
  or `--dart` / `--flutter`. Dart versions are mapped to the first Flutter release that ships them.

Details and the full list of checks: `references/pub.md`.

## Limits

- It cannot see pub.dev, so it does not know which newer release of a package fixes a conflict; it
  says which package must move and in which direction, and the derivation's version ranges.
- It explains the first failure pub reports. After a fix, run pub again: another conflict may follow.
- The pubspec.yaml reader handles the usual layout (two-space indentation, standard keys), not
  every YAML feature (anchors, flow mappings).
- The Flutter/Dart release table stops at Flutter 3.35 / Dart 3.9; newer SDKs are treated as newer.
