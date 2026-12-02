# Agent skills, night by night

Newest first. Each night's source is in its date folder; every skill is also
on Agensi at $1. Written by the nightly session at the end of each night; see
[PLAYBOOK.md](PLAYBOOK.md).

## 2026-12-03

| Skill | Catches | Agensi |
|---|---|---|
| [indonesian-terbilang](2026-12-03/indonesian-terbilang/) | Writes Rupiah amounts in Indonesian words for kwitansi and invoices (KBBI spelling, title case, # fences, English), reads them back, and checks CSV exports for words that don't match the figure | Indonesian Terbilang: Amount in Words for Kwitansi ($1, pending review) |
| [android-manifest-audit](2026-12-03/android-manifest-audit/) | AndroidManifest release blockers: missing android:exported, exported components and providers, debuggable builds, backups, cleartext and user CAs, Android 14 foreground-service permissions, POST_NOTIFICATIONS, Play-restricted permissions, target API | AndroidManifest Audit: Security, Android 14 and Play Policy ($1, pending review) |
| [kubernetes-pod-triage](2026-12-03/kubernetes-pod-triage/) | Why pods crash, stay Pending or never get Ready, from saved kubectl describe output and logs: OOMKilled, exit codes, image pulls, missing Secrets, scheduling, volumes, probes, evictions | Kubernetes Pod Triage: CrashLoopBackOff, OOMKilled, Pending ($1, pending review) |

Rejected ideas: inventory reorder point planner (5+ listings), MySQL slow query log
digest (exists), Linux OOM / server incident triage (exists), nginx access log
report (4), docker-compose doctor (5+), iOS privacy manifest checker (2), locale-safe
CSV import (exists), Flutter dependency conflicts (no evidence of demand), TLA+ helper
(the one open request; too broad for a deterministic script in one night).

## 2026-12-02

| Skill | Catches | Agensi |
|---|---|---|
| [qris-payload-tool](2026-12-02/qris-payload-tool/) | Decodes and validates QRIS payment-code text (fields, NMID, CRC-16, fee tags, length limits) and turns a static QRIS into a dynamic one with a fixed Rupiah amount | QRIS Decoder and Static-to-Dynamic Converter ($1, pending review) |
| [har-performance-analyzer](2026-12-02/har-performance-analyzer/) | Why a page loads slowly, from a HAR: slow TTFB, failed requests, redirects, missing compression and caching, large images and bundles, duplicate API calls, HTTP/1.1 queueing, third parties | HAR File Analyzer: Find Why Your Page Loads Slowly ($1, pending review) |
| [java-thread-dump-analyzer](2026-12-02/java-thread-dump-analyzer/) | Why a JVM service hangs, from jstack/jcmd dumps: deadlocks, exhausted HikariCP or HttpClient pools and who holds them, lock contention, slow SQL/HTTP calls, regex backtracking, threads stuck across dumps | Java Thread Dump Analyzer: Find Hangs, Deadlocks, Pools ($1, pending review) |

Rejected ideas: Postgres EXPLAIN plan analyzer (5+ listings), Postgres migration lock
checker (5+), nginx config checker (3), bank statement reconciliation (5+), GitHub
Actions security audit (5+), Terraform plan review (5), R8 stack trace decoder
(exists), iOS crash symbolication (exists), TLA+ model-checking helper (the one open
request; too broad for a deterministic script in one night).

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
