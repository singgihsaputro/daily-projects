---
name: android-r8-missing-class-fixer
description: Fixes Android release builds that R8 breaks, offline. Reads the failing Gradle output ("Missing classes detected while running R8"), missing_rules.txt, a crash trace from the minified app, proguard-rules.pro and gradle.properties. Sorts each missing class into safe to ignore (Error Prone and JSR-305 annotations, OkHttp's optional Conscrypt/BouncyCastle/OpenJSSE, SLF4J bindings, Flutter's Play Core), desktop-Java code paths, old Support Library classes, your own classes missing from the release variant, and real missing dependencies that must not be silenced. Writes the exact -dontwarn and -keep rules, and recognises R8 full-mode crashes at runtime - Gson TypeToken and Retrofit generic signatures, Gson "Abstract classes can't be instantiated", classes loaded by name, kotlinx.serialization - and dangerous rules like -dontwarn ** and -ignorewarnings. Use when an Android or Flutter release build fails in minifyReleaseWithR8, or the release app crashes where debug works.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Android R8 Missing Class Fixer

Since AGP 8, R8 fails the release build on every missing class, and runs in full
mode, which strips more than older setups did. The quick fixes people paste
(`-dontwarn **`, `-ignorewarnings`, `-keep class ** { *; }`) make the build pass
and hide the classes that will crash at runtime. This skill sorts the missing
classes, writes only the rules that are safe, and explains the rest.

## What you need

Any of these; more input gives a better answer:

- The output of the failing build: `./gradlew :app:assembleRelease 2>&1 | tee build.log`
  (Flutter: `flutter build apk --release -v 2>&1 | tee build.log`).
- `app/build/outputs/mapping/release/missing_rules.txt` (Flutter:
  `build/app/outputs/mapping/release/missing_rules.txt`).
- For a crash in the release app: the stack trace from logcat or Play Console.
- `app/proguard-rules.pro` and `gradle.properties`.

## Steps

1. Run the analyzer (Python 3.8+, standard library only; it only reads the files):

   ```bash
   python3 scripts/r8_doctor.py build.log app/proguard-rules.pro gradle.properties --app-package com.tokomaju.pos
   python3 scripts/r8_doctor.py crash.txt
   ```

   `--app-package` lets it recognise your own classes. `--json` for
   machine-readable output. Exit code 1 means findings, 2 means no input it
   recognises.

2. Read the **Verdict**, the table and the findings:

   | Kind | What to do |
   |---|---|
   | annotation, optional | Safe: add the `-dontwarn` rules from the report |
   | desktop Java | Safe if the app never uses that part of the library |
   | support library | Update the library to AndroidX, or enable Jetifier; never `-dontwarn` |
   | your code | A debug-only class, a missing module or generated code: fix the build |
   | dependency | Add the artifact if the feature is used; `-dontwarn` only if it isn't |

3. Add the rules from "Add to proguard-rules.pro" to the file the release build
   type actually lists in `proguardFiles(...)`. If the report says a rule is
   already there but R8 still complains, the file isn't wired in.

4. For crashes: an obfuscated trace must be retraced first
   (`retrace mapping.txt crash.txt`). Then apply the keep rules for Gson,
   Retrofit or the class loaded by name. `references/rules.md` explains each
   rule and what it costs.

5. Verify: build the release again, install it, and walk through the screens
   that parse JSON, load classes by name or use the libraries in the report.
   A build that passes is not proof; the runtime crashes appear only when that
   code runs.

## Output

The verdict, a table of missing classes with what each is and who references
it, findings with the fix, and one block of rules to paste. Say clearly which
classes must not be silenced and why.

## Limits

- It knows the common libraries. An unknown missing class is reported as a
  possible missing dependency, which is the safe default.
- It reads text only: it can't look inside your APK, AAR or mapping.txt.
- Keep rules for reflection are suggestions from the stack trace; check the class
  and member names against your code.
- Duplicate classes ("defined multiple times") are a dependency conflict, not
  R8; the report only points that out.
