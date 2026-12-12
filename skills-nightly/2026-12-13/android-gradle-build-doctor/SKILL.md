---
name: android-gradle-build-doctor
description: Finds the root cause of a failed Android Gradle build - native Android, Flutter (`flutter build apk`) or React Native (`run-android`) - and gives the fix with the project's own versions and paths. Reads the build log plus optional gradle-wrapper.properties, build.gradle(.kts), settings.gradle, gradle.properties, libs.versions.toml and `./gradlew --version`. Recognises JDK/Gradle/AGP mismatches ("requires Java 17", "Unsupported class file major version", "Minimum supported Gradle version"), Kotlin metadata and KSP version clashes, JVM-target mismatch, missing namespace (AGP 8), AAR metadata compileSdk/AGP demands, manifest merger (minSdk, android:exported, tools:replace), Flutter NDK mismatch, missing dependencies, JCenter, JitPack, proxy errors, daemon out of memory, 64K dex limit, duplicate classes, R8 missing classes, keystore errors, lint, AAPT and install failures. Use when an Android, Flutter or React Native build fails, Gradle sync breaks after an upgrade, or a log shows "BUILD FAILED".
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Android Gradle Build Doctor

`scripts/gradle_doctor.py` reads a failed Gradle build and says which problem to fix first and how, using the
versions and file paths from the project. It needs Python 3.8+ and nothing else, and makes no network calls.

## What to collect

1. **The build output**, complete, from the terminal or CI (the IDE's Build window hides part of it):
   - Native: `./gradlew assembleDebug --stacktrace 2>&1 | tee build.log` (or the task that failed).
   - Flutter: `flutter build apk -v 2>&1 | tee build.log`, or `cd android && ./gradlew assembleRelease`.
   - React Native: `npx react-native run-android 2>&1 | tee build.log`, or `cd android && ./gradlew assembleRelease`.
2. **Project files** (optional, they turn general advice into exact versions):
   `gradle/wrapper/gradle-wrapper.properties`, `settings.gradle(.kts)`, the root and app `build.gradle(.kts)`,
   `gradle.properties`, `gradle/libs.versions.toml`. Flutter and React Native keep them under `android/`.
3. **Which JDK runs Gradle** (optional): `./gradlew --version > gradle-version.txt` (shows Gradle and JVM).

Never ask for keystores, key.properties values or `local.properties` secrets; the script does not need them.

## Run it

```bash
python3 scripts/gradle_doctor.py build.log
python3 scripts/gradle_doctor.py build.log gradle/wrapper/gradle-wrapper.properties app/build.gradle.kts \
    gradle/libs.versions.toml gradle.properties gradle-version.txt
./gradlew assembleRelease 2>&1 | python3 scripts/gradle_doctor.py -
python3 scripts/gradle_doctor.py build.log --json
```

Files can be given in any order; each is recognised by its content. Exit codes: `0` build succeeded or nothing
to fix, `1` problems found, `2` nothing recognisable was given (stderr says what was expected).

## What the report contains

- **Verdict**: the problem to fix first and its first fix. Setup problems (JDK, Gradle, AGP, Kotlin, SDK) come
  before code errors, because they cause errors further down.
- **Versions** found and where: AGP, Gradle, JDK, Kotlin, compileSdk, minSdk, targetSdk, NDK, and whether it
  is a Flutter or React Native project.
- **Findings**, errors first: title, explanation, the log lines that prove it, and fixes.

| Area | What it recognises |
|---|---|
| JDK and Gradle | AGP needs Java 17/11; Gradle too old for the JDK (class file major version 61/65/...); JDK 16+ module access errors; Flutter's Java/Gradle incompatibility; minimum Gradle for AGP |
| AGP, Kotlin | library needs a newer AGP; Kotlin metadata version (Flutter's "requires a newer version of the Kotlin Gradle plugin"); KSP/Kotlin mismatch; JVM-target mismatch; namespace and package attribute (AGP 8); BuildConfig off |
| SDK, NDK | SDK location, licences, missing platforms and build tools; Flutter plugin NDK versions; NDK and CMake not installed |
| Dependencies | plugin not found; repository in build file vs settings; JCenter; Could not find/resolve (JitPack for com.github.*); 401/403; offline mode; HTTPS proxy certificates; wrapper download |
| Build | daemon out of memory; 64K methods; duplicate classes (kotlin-stdlib-jdk8); duplicate native libraries |
| Release | R8 missing classes; keystore not found, wrong password or alias, key.properties not loaded; lint fatal errors |
| Manifest, resources | minSdk from a library; android:exported (API 31+); attribute conflicts and Support Library/AndroidX mix; lStar; AAPT errors |
| Other | kapt failures; Flutter v1 embedding; node_modules missing (React Native); corrupted cache, locks; INSTALL_FAILED_* codes |

With project files it also checks, even when the log does not say so: AGP vs Gradle vs JDK, compileSdk vs AGP,
modules without namespace, Java vs Kotlin targets, jcenter() and a small Gradle heap.

## How to use the result

1. Fix the first finding, then build again: one setup problem often produces several messages (a Kotlin
   version clash shows up as dozens of "Unresolved reference" errors).
2. Use the fixes as written; they already contain the versions and files from the log. For Flutter and React
   Native, the Gradle files are in `android/`.
3. When a fix changes AGP, Gradle or the JDK, re-run with the project files so the script checks the new set
   fits together (AGP 8.x needs JDK 17 and a minimum Gradle per minor version).
4. If the report says "No known cause matched", ask for the full log with `--stacktrace` and read the deepest
   `Caused by:`; `references/android-gradle.md` has the version tables and the meaning of common messages.

## Limits

- It reads logs and build files as text; it does not run Gradle, evaluate build scripts or resolve
  dependencies. Versions set through variables it cannot see show as missing.
- Version tables cover AGP 7.0 to 8.13 and JDK 11 to 25. For newer releases it relies on the messages Gradle
  and AGP print, which name the required version.
- Code errors are listed, not fixed: it shows the first Kotlin and Java compiler errors with file and line.
- iOS, web and desktop builds of Flutter or React Native are out of scope.
