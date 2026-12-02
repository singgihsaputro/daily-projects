---
name: gradle-duplicate-class-fixer
description: Fixes Android and JVM Gradle builds that fail with "Duplicate class ... found in modules ..." (checkDebugDuplicateClasses / checkReleaseDuplicateClasses) or D8/R8 "Type ... is defined multiple times". Groups the clashes by cause, names known ones (Kotlin stdlib jdk7/jdk8 split, Guava listenablefuture, AndroidX Lifecycle/-ktx version skew, Support Library next to AndroidX, Bouncy Castle jdk15on/jdk18on, protobuf-java vs javalite, local jars), traces which dependency pulls each side in, and gives the exact build.gradle.kts or Groovy change. Use when a Gradle build fails with duplicate classes or the user pastes that error.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Gradle Duplicate Class Fixer

A "Duplicate class" error means two jars on the runtime classpath contain the same
class. Gradle prints every class, often hundreds of lines, which hides the fact that
there are usually only one to three causes. This skill groups them, explains each,
and gives the smallest build change that removes one side.

## What you need

1. **The failing build output**, as text. From Android Studio's Build window
   (switch to the text view) or from the terminal:

   ```bash
   ./gradlew :app:assembleDebug > build.txt 2>&1
   ```

2. **The dependency tree** for the same variant (strongly recommended; without it the
   skill can't say which of your dependencies brings each side):

   ```bash
   ./gradlew :app:dependencies --configuration debugRuntimeClasspath > deps.txt
   ```

   Use `releaseRuntimeClasspath` if the release build is the one failing, and the
   module that fails (`:app` is the usual one).

## Steps

1. Run the analyzer (Python 3.8+, standard library only; it only reads the files):

   ```bash
   python3 scripts/gradle_conflicts.py build.txt --deps deps.txt
   ```

   `--json` prints machine-readable output. The exit code is 1 when conflicts are
   found, so it also works as a CI step.

2. For each cause in the report:
   - **A known cause** (Kotlin stdlib split, Guava listenablefuture, AndroidX
     artifacts at different versions, Support Library, Bouncy Castle, protobuf,
     annotations, Hamcrest): apply the fix it prints. These are the standard fixes;
     `references/known-conflicts.md` explains each one.
   - **Two libraries ship the same classes**: one usually bundles (shades) the
     other. The report suggests excluding the side that is only a transitive
     dependency, from the direct dependency that brings it. Check with the user
     before excluding something their code calls directly.
   - **A local jar duplicates a dependency**: remove the jar from `libs/` and keep
     the Maven artifact, unless the jar is a patched copy the project relies on.

3. Open the user's `build.gradle.kts` / `build.gradle` (and `gradle/libs.versions.toml`
   if they use a version catalog) and write the change in their style: Kotlin DSL or
   Groovy, catalog alias or literal coordinates.

4. Verify: run the same build again, and re-run the `dependencies` task to see the
   excluded module gone or the versions aligned. If new duplicate classes appear,
   run the analyzer again on the new output.

## Output

For each cause: one sentence on why it happens, the dependency path that brings it
(`your-lib → transitive-lib`), and the exact edit to their build file. Finish with
the command to verify.

## Limits

- Prefer aligning versions (BOM, newer version) over excluding modules: an exclude
  can remove classes a library needs at runtime. Excludes in the report are the
  fallback for unknown pairs.
- Old AGP versions print module names without coordinates; the report then can't
  name the group and artifact, and says less.
- The analyzer doesn't read the user's build files; step 3 is yours.
