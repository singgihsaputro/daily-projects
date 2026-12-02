# Agent skills, night by night

Newest first. Each night's source is in its date folder; every skill is also
on Agensi at $1. Written by the nightly session at the end of each night; see
[PLAYBOOK.md](PLAYBOOK.md).

## 2026-12-01

| Skill | Catches | Agensi |
|---|---|---|
| [android-anr-trace-analyzer](2026-12-01/android-anr-trace-analyzer/) | What froze the main thread in an ANR trace: lock holder and what it was doing, deadlock cycles, SharedPreferences commit, database, network, binder, runBlocking | Android ANR Analyzer: Find What Froze the Main Thread ($1, live) |
| [gradle-duplicate-class-fixer](2026-12-01/gradle-duplicate-class-fixer/) | "Duplicate class" / "defined multiple times" build failures, grouped by cause, with the dependency path and the build.gradle.kts fix | Gradle Duplicate Class Fixer for Android Builds ($1, live) |
| [android-strings-xml-qa](2026-12-01/android-strings-xml-qa/) | Translation bugs in values-*/strings.xml: format arguments, apostrophes, plural quantities per language, arrays, keys only in one locale, coverage | Android strings.xml Translation QA Checker ($1, live) |

Rejected ideas: CI failure triage, merge-conflict resolver, flaky-test finder, cron
expression helper, dependency upgrade planner, secret scanner (all saturated on
Agensi); generic localization checker (exists for CSV/JSON, so narrowed to Android
strings.xml).
