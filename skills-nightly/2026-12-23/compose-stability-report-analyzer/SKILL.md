---
name: compose-stability-report-analyzer
description: Explains Jetpack Compose compiler reports (composables.txt, classes.txt, module.json) and turns them into fixes. Finds composables that cannot skip recomposition, traces each unstable parameter through nested classes to its real cause (List/Set/Map, var properties, java.time types, classes from modules without the Compose compiler), flags objects that can show stale UI under strong skipping, @Immutable/@Stable classes with mutable properties, and call sites that build a new list or copy() on every recomposition. Compares with a baseline in CI. Use when a Compose screen janks or recomposes too often, when Layout Inspector shows high recomposition counts and few skips, when a report says "unstable" or "restartable" without "skippable", before turning on strong skipping, or when asked to check Compose stability.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Compose stability report analyzer

## What you need

The Compose compiler's reports. If the project does not write them yet, add this to
the `build.gradle.kts` of each UI module (Kotlin 2.0 or newer):

```kotlin
composeCompiler {
    reportsDestination = layout.buildDirectory.dir("compose_compiler")
    metricsDestination = layout.buildDirectory.dir("compose_compiler")
}
```

Then compile the release variant. A cached build writes no reports, so force it:

```bash
./gradlew :app:compileReleaseKotlin --rerun
```

For Kotlin 1.9 and older, see `references/fixes.md`.

## Steps

1. Run the script on the report folder, with the Kotlin sources if you have them:

   ```bash
   python3 scripts/compose_stability.py app/build/compose_compiler --source app/src/main
   ```

   Pass several folders, or the project root, to read all modules together. Causes
   are then followed from one module into another.
2. Read the verdict and the "Strong skipping" column first. It decides what matters:
   - **on** (default since Kotlin 2.0.20): unstable parameters are compared by
     instance. An unstable type alone is not a bug.
   - **off**: a composable with an unstable parameter never skips.
3. Fix in this order:
   1. **Stale UI risk** and **Promises to check**. These are correctness bugs: the
      screen can keep showing old data.
   2. **New objects at the call site**. Move the `filter`, `map` or `copy()` to the
      ViewModel, or wrap it in `remember(keys)`.
   3. **Causes**, widest first. With strong skipping on, change a type only when
      profiling shows that the recomposition costs something.
4. Open the class or call site the report names and check it before editing. Read
   `references/fixes.md` for the code of each fix and its traps.
5. Compile again and rerun the script. The composables you fixed must be gone from
   the report. Then confirm the effect in Layout Inspector or a Macrobenchmark.

## Options

| Option | Use |
|---|---|
| `--source DIR` | Adds file and line, full class names, and the call-site check |
| `--baseline DIR` | Compares with earlier reports; exit 1 only if a composable got worse |
| `--strict` | Exit 1 for unstable parameters even with strong skipping on |
| `--top N` | Entries per section, 0 for all (default 20) |
| `--json` | Machine-readable output |
| `--output FILE` | Write the report to a file |

Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.

In CI, keep the reports of the main branch as an artifact and run:

```bash
python3 scripts/compose_stability.py app/build/compose_compiler --baseline main-reports
```

## What to give the user

- One sentence: how many composables are affected and the main cause.
- The correctness problems first, with file, line and the corrected code.
- The type or call-site changes worth making, and which ones to leave alone.
- What to measure to confirm it.

Do not promise a frame-rate gain from the report alone.

## Limits

- The reports show what can skip, not how often a composable recomposes or what it costs.
- The reports use short class names. Two classes with the same name in one module
  cannot be told apart.
- The call-site check reads text. It finds a new object built inside the argument, not
  one stored in a local variable first, and it skips overloaded composables.
- Modules without the Compose compiler write no reports, so their classes show as
  "class outside these reports".
- Tested with reports from Kotlin 2.1.21. Other versions use the same layout with small
  differences; a file it cannot read is reported, not guessed.
