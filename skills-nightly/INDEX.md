# Agent skills, night by night

Newest first. Each night's source is in its date folder; every skill is also
on Agensi at $1. Written by the nightly session at the end of each night; see
[PLAYBOOK.md](PLAYBOOK.md).

## 2026-12-27

| Skill | Catches | Agensi |
|---|---|---|
| [ffmpeg-error-doctor](2026-12-27/ffmpeg-error-doctor/) | Why an ffmpeg run failed, or exited 0 with a wrong file, from its log (plain, .gz, CI timestamps, PowerShell UTF-16) or from the command alone, with a corrected command: odd sizes, filters with `-c copy`, options on the wrong side of `-i` or behind the output, misspelled filters (reported by newer versions as "No option name near"), encoders, presets and movflags, options removed in new builds, concat/xfade/hstack inputs of different sizes, clips without sound, `-map` and label mistakes, codecs a container cannot hold, NVENC/VAAPI/QSV missing, drawtext and subtitle escaping, Windows paths, curly quotes, unsafe concat lists, moov atom, HTTP errors; silent problems: empty or shortened output, a missing file in a concat list, source pictures overwritten by an unquoted `*.png`, unused subtitle input, text cut at a colon, yuv444p, 10-bit and hev1 video that phones and browsers do not play, crossfade after the end of the clip; also what would fail next; exit code 1 for problems | FFmpeg Error Doctor: Fix Failed Commands and Broken Videos ($1, pending review) |

Rejected ideas: a LeakCanary or heap dump analyzer (still nothing on Agensi for either; kept for later), a RabbitMQ backlog doctor (three $1 dead-letter listings and more now) and the open TLA+ and zero-cost growth requests. The FFmpeg idea was kept from 2026-12-26: Agensi has command builders, presets and one slow-encode profiler, a general render-triage prompt, and nothing that reads a failed run; video skills lead this month's popular list. First media skill, after a small-business night. The fixtures are real output of FFmpeg 4.2, 6.1, 7.0 and a December 2026 build on generated clips. 134 commands were run on each version, and every corrected command was run again: 215 of 244 ended clean, and the other 29 need something that was not there (a missing file, a longer clip, a GPU, Windows, a filter the build lacks) or a second change that the script names on the next run (the crossfade offset, Opus in MP4 on 4.2). NVENC session and driver, packet queue and NaN messages are matched from their known wording.

## 2026-12-26

| Skill | Catches | Agensi |
|---|---|---|
| [excel-csv-damage-checker](2026-12-26/excel-csv-damage-checker/) | What Excel silently changed in a CSV (or .xlsx): leading zeros lost from phone numbers, postcodes, barcodes, ISBN-10, routing numbers, NISN/BPJS/NPWP and padded IDs (proven by check digit where there is one), long numbers saved as 8.99E+12 and how many IDs collapsed into one value, digits after the 15th replaced by 0 (told apart from chance), sizes, codes, gene names and decimals turned into dates, 12E5 codes, broken accents, characters lost as ?, ##### and #NAME? cells, .0 added by pandas, files cut at the row limit; with `--original` (export or workbook) it matches rows even when the IDs were damaged, restores only what Excel changed and keeps real edits; `--fix` writes a repaired copy and never a guess; exit code 1 for damage | Excel CSV Damage Checker: Lost Zeros, E+12 and Dates ($1, live) |

Rejected ideas: an FFmpeg error doctor (one $5 listing, on slow encodes only; kept for later), a cashier shift or petty cash check (one $12 listing covers it) and the open TLA+ and zero-cost growth requests. The idea was kept from 2026-12-25: Agensi has a dozen CSV cleaners and import validators (free to $24) that look for duplicates, blanks and row widths, and none recognises or undoes what Excel did. Small-business operations after a data and a DevOps night. Excel itself was not available: the damaged fixtures follow its documented behaviour, and the comparison was also tried on a real LibreOffice round trip.

## 2026-12-25

| Skill | Catches | Agensi |
|---|---|---|
| [dbt-failure-doctor](2026-12-25/dbt-failure-doctor/) | Why a dbt run, build, test, seed or source freshness check failed, from the target folder, logs/dbt.log or a CI log: errors, failed tests and skips grouped by cause, the line in the model instead of the compiled SQL, and the models and exposures that wait for each fix; missing columns with the closest name, parents not rebuilt or never built, a new column in an incremental filter behind "aggregate functions are not allowed in WHERE", duplicate merge keys, casts, contracts, unit tests, generic tests with what the count means, ref and source not found, YAML, Jinja, env vars, vars, packages, profiles, logins, grants, timeouts, and selections that match nothing but exit 0; notices a run_results.json left from an earlier run; gives the rerun command and says when `dbt retry` will fail again; exit code 1 for problems | dbt Failure Doctor: Fix Failed Runs, Tests and Skips ($1, pending review) |

Rejected ideas: a subtitle timing fixer (eight or more listings, two free), a stock count reconciliation (eight listings), a PostgreSQL restore error helper (three listings, $5-$19), a check for CSV files damaged by Excel (one search timed out and a narrower one found nothing; kept for later), a LeakCanary or heap dump analyzer (still nothing on Agensi; kept for later) and the open TLA+ and zero-cost growth requests. Agensi has about ten dbt listings, all for auditing, modelling or test design ($1-$19); none explains a failed run. Data after a DevOps night. The fixtures are real output of dbt 1.5 and 1.12 on Postgres 16 and DuckDB for a made-up bakery (rotimanis), with manifest.json cut down to the fields the script reads. The `dbt retry` and `on_schema_change` warnings were confirmed on real runs. Snowflake, BigQuery, Databricks and Redshift messages are matched from their known wording. dbt v2 could not be installed here (its download host is blocked), so its console log is refused with a clear message.

## 2026-12-24

| Skill | Catches | Agensi |
|---|---|---|
| [ansible-failure-doctor](2026-12-24/ansible-failure-doctor/) | Why an ansible-playbook run failed, from its saved output (terminal, CI log with timestamps and colours, ansible.log; JSON or YAML results; any -v level): hosts grouped by cause, the failure that stopped each host told apart from ignored and rescued ones by the recap counts, file and line; UNREACHABLE by reason (refused, timeout, DNS, host key, key or password refused), become and sudo errors, Python missing, too old or too new on the target, undefined variables and attributes, templates, vault, YAML, misspelled keywords, missing modules, roles and handlers, wrong options, apt locks, packages, services, git, TLS, HTTP and command return codes, and plays that match no hosts but exit 0; with `--project`, variables set only for another group, typos, and collections listed in requirements.yml but not installed; warns about handlers lost and later plays skipped before a rerun with --limit; masks passwords; exit code 1 for problems | Ansible Failure Doctor: Fix FAILED and UNREACHABLE Hosts ($1, pending review) |

Rejected ideas: a RabbitMQ backlog doctor (one $1 listing on prefetch and unacked messages now; kept for later), an Airflow task failure triage (one $7 listing already ranks failures) and the open TLA+ (answered by four listings) and zero-cost growth (not deterministic) requests. The Ansible idea was kept from 2026-12-15: Agensi has four playbook audits or writers and one runner, and a search for failed-run diagnosis found nothing. DevOps after a mobile night. The fixtures are real output of ansible-core 2.16 and 2.21, run against a local SSH server and a made-up project (kopiloka); a few messages that need a special host (changed host key, sudoers, WinRM, disk full) are matched from their known wording, and only some of those have a test. The json callback is not read.

## 2026-12-23

| Skill | Catches | Agensi |
|---|---|---|
| [compose-stability-report-analyzer](2026-12-23/compose-stability-report-analyzer/) | Why Jetpack Compose composables cannot skip recomposition, from the Compose compiler's reports (composables.txt, classes.txt, module.json, one or many modules): each unstable parameter traced through nested classes and element types to its cause (List/Set/Map, var properties, mutable types, java.time and BigDecimal, classes from modules without the Compose compiler, ViewModels or Flows passed down), causes ranked by composables affected with the fix, stability config entries; objects changed in place that show stale UI under strong skipping, @Immutable/@Stable classes with mutable properties, call sites that build a new list or copy() on every recomposition (with the Kotlin sources), and a baseline comparison for CI (exit code 1) | Jetpack Compose Recomposition & Stability Report Analyzer ($1, pending review) |

Rejected ideas: an Android 16 KB page-size check (covered by a $3 target-SDK-36 listing), an iOS privacy manifest audit (three listings, $5-$7), a Kafka consumer lag doctor (four listings), an APK install failure triage (one $5 listing), an Ansible failure doctor (still only audit and writer listings; kept for later), a RabbitMQ backlog doctor (little competition; kept for later) and the open TLA+ request (four listings now answer it) and zero-cost growth request (not deterministic). Searches for Compose stability and for LeakCanary or heap dumps found nothing on Agensi; the second is kept for later. Mobile after a backend and a small-business night. The fixtures are real output of the Kotlin 2.1.21 Compose compiler for a made-up food app (warungrasa, kopihalaman), and the `fixed` fixture is the same app compiled again after following the report's advice. With strong skipping on, the fix for List is to keep the same instance, not to switch to ImmutableList, as Google's current guidance says.

## 2026-12-22

| Skill | Catches | Agensi |
|---|---|---|
| [upah-lembur-calculator](2026-12-22/upah-lembur-calculator/) | Indonesian overtime pay (upah lembur) under PP 35/2021 from an attendance export and a staff list: overtime minutes per day for 5-day and 6-day weeks (7 hours, 5 on the shortest day), 1.5x for the first workday hour and 2x after, the 2x/3x/4x tables for weekly rest days and public holidays (and the separate one for a holiday on the shortest day), 1/173 of the monthly wage with the 75% rule for large non-fixed allowances and the 25/21 factor for daily workers, overnight and split shifts; flags more than 4 hours of workday overtime a day, more than 18 hours a week, hours past the holiday table, overtime without a written order, missing clock-outs, duplicate rows, staff missing from the wage list, the 1,400 kcal meal duty, wages under UMK and overtime paid below what is due (exit code 1) | Upah Lembur Calculator: Indonesian Overtime Pay PP 35/2021 ($1, pending review) |

Rejected ideas: an Indonesian bank-statement (mutasi rekening) reconciliation (ten bank reconciliation listings, $5-$29), a zakat calculator (a free Zakat & Hawl Calculator exists), a MySQL slow-query log analyzer (two listings), an Expo/EAS build doctor (two listings plus ours for Gradle), an R8 stack-trace retrace tool (one $6.99 listing), marketplace payout reconciliation (TikTok Shop and generic payout listings exist) and the open TLA+ and zero-cost growth requests (too broad). A search for Indonesian overtime or upah lembur found nothing; the one generic overtime calculator uses US-style daily/weekly OT. Small-business HR in Indonesia after a backend night. Fixture people are made up; public holidays come from the user, since the SKB list for 2027 could not be checked offline.

## 2026-12-21

| Skill | Catches | Agensi |
|---|---|---|
| [gunicorn-worker-timeout-doctor](2026-12-21/gunicorn-worker-timeout-doctor/) | Why a Django, Flask or FastAPI app on Gunicorn or uWSGI returns 502/504 or its workers keep restarting, from the Gunicorn error log (plain, .gz, journalctl, docker compose, kubectl), uWSGI log, dmesg OOM lines, nginx error log and the settings (gunicorn.conf.py, Dockerfile CMD, Procfile, --cmd, nginx proxy_read_timeout): timed-out requests grouped by URL and by what the worker waited on (outbound HTTP without a timeout, database query, Redis, cloud SDK, SMTP, subprocess, lock, time.sleep, CPU in app code) with the app file, line and code from the 20.1+ abort traceback, SIGKILL after a timeout (stuck in C code) told apart from OOM kills (confirmed by kernel lines with the worker's RSS), the import error behind "Worker failed to boot", port in use, "no URI read" idle connections, uWSGI HARAKIRI, full listen queue and SIGPIPE, nginx 502/504 per endpoint, and settings: Gunicorn timeout longer than nginx's, too few sync workers, gevent/eventlet timeouts, timeout 0 or 300+, max_requests without jitter, workers above 2 x CPUs + 1 | Gunicorn Worker Timeout Doctor: Fix 502s, OOM, HARAKIRI ($1, pending review) |

Rejected ideas: a Coretax e-Faktur XML validator (no listing exists, but the import schema still could not be verified offline), a pip ResolutionImpossible doctor (Python dependency doctors already listed, one free), a systemd failure doctor (systemd listings exist, though for hardening), an Ansible failure doctor (four Ansible listings, all audits; kept for later) and the TLA+ and zero-cost growth requests (too broad, not deterministic). The Gunicorn idea was kept from 2026-12-15; a search for Gunicorn, uWSGI and worker timeouts found nothing on Agensi. First night after the interview-simulator week, so a backend skill. Fixture apps (kopiloka, sawitku) are made up.

## 2026-12-20

| Skill | Catches | Agensi |
|---|---|---|
| [salary-negotiation-simulator-indonesia](2026-12-20/salary-negotiation-simulator-indonesia/) | Salary negotiation practice for Indonesian job offers (interview-simulator week, night 5: salary negotiation): compares offers from a CSV on real take-home pay (BPJS employee share with the Kesehatan and JP caps, PPh 21 by the annual Pasal 17 method with PTKP, biaya jabatan and employee JHT/JP, THR and bonus after the marginal tax they add, employer-paid tax, commute), shows the raise against current pay in take-home and gross, turns a wanted take-home into the gross to ask for, and flags gaji pokok under 75% of upah, tunjangan tidak tetap of 20% or more, probation on a PKWT or over 3 months, no BPJS, upah below UMK, THR under one month and non-guaranteed bonuses; then gives the agent hidden HRD notes (ceiling, step size, five pushbacks, levers) and scores the candidate's side of the transcript in Indonesian or English: instant acceptance, no gross/nett question, no counter or an anchor below target, no value reason, personal-need reasons, revealing current salary, "terserah", hedges, base-only talk, concessions without conditions, no written offer, ultimatums and accepting below walk-away, with the outcome in take-home rupiah, a practice plan and exit code 1 for a weak round | Salary Negotiation Simulator for Indonesia: Take-Home & HRD ($1, pending review) |

Rejected ideas: case interviews (a $5 consulting case coach and a market-sizing checker exist), the small-business interviewer kit (six listings) and a CV-against-job-ad check (outside the simulator kinds while one was still open). Salary negotiation has eight or more listings ($2-$50), but all are generic or US-style total-comp plans; none works out Indonesian take-home pay (BPJS, PPh 21, THR, tunjangan tetap vs tidak tetap) or checks offers against Indonesian labour rules, so the skill is aimed there. The theme week ends with five interview simulators out of five nights. Tax is the annual method spread evenly (TER months differ, the year total is the same); BPJS caps are flags; scoring is word-pattern based and says so.

## 2026-12-19

| Skill | Catches | Agensi |
|---|---|---|
| [system-design-interview-simulator](2026-12-19/system-design-interview-simulator/) | A mock system design interview whose capacity estimates are actually checked (interview-simulator week, night 4: system design): plans one of 10 problems (URL shortener, rate limiter, chat, news feed, notifications, file sync, ride-hailing dispatch, web crawler, payments ledger, autocomplete) by level and job-ad words, gives the agent interviewer notes (fixed answers to clarifying questions, the figures they imply, deep-dive points, follow-ups per level), then recomputes every `expression = result` in the candidate's notes with K/M/B, bytes-to-PB, KiB and "20% of" handled and `requests/day` read as a unit, names the likely slip (86,400x per-day vs per-second, 1,000x suffix, 8x bits vs bytes, 10x lost zero, days/months applied twice), compares the candidate's QPS, peak, storage and server counts with the interviewer's numbers, and scores requirements, estimates, API, data model, design, problem-specific deep-dive points, bottlenecks, trade-offs and failures, flagging technologies named without a reason and design before requirements; score out of 100, a practice plan and exit code 1 for a weak write-up or a wrong calculation | System Design Interview Simulator with Estimate Checker ($1, pending review) |

Rejected ideas: none needed beyond the theme. Agensi has system design mock interviews ($5 and $9, plus two free ones), but they are prompt-only and none recomputes the candidate's estimates; that check is the reason for this one. Case interviews (a $5 case coach and a market-sizing checker), salary negotiation (seven listings, $3-$50) and the small-business interviewer kit (six listings) stay covered. Kinds left for the last theme night: case interviews, salary negotiation, the interviewer's kit, or a CV-against-job-ad check. Scoring is keyword-based and says so; key figures are matched from lines with words like QPS, peak or storage, so unusual wording shows as missing.

## 2026-12-18

| Skill | Catches | Agensi |
|---|---|---|
| [coding-interview-simulator](2026-12-18/coding-interview-simulator/) | A mock technical coding interview where the candidate's code is actually run (interview-simulator week, night 3: technical coding): plans 1-3 problems from a 12-problem bank by level and job-ad topics, gives the agent interviewer notes (clarification answers, three-step hints, follow-ups), then runs the Python solution in a separate process against the examples and hidden edge-case tests (empty input, duplicates, zeros, index reuse, touching intervals, greedy coin traps, a sliding-window left edge that moves back, 3,000-deep recursion) with infinite loops caught as timeouts, times it on generated inputs up to 128,000 (1,048,576 for binary search) to fit the growth exponent and flag brute forces, linear scans where O(log n) is required and RecursionError at scale, checks answers on the generated inputs against a reference, compares the claimed complexity with the measurement, and reads the transcript for clarifying questions, approach before code, edge cases, tracing and hints; score out of 100, a practice plan and exit code 1 when anything fails | Coding Interview Simulator: Mock Interview That Runs Your Code ($1, pending review) |

Rejected ideas: system design (two listings at $5 and $9 already run mock rounds with scorecards), case interviews (a $5 consulting case coach and two market-sizing checkers exist), behavioral STAR from a job ad (at least four listings), salary negotiation (six listings, $2-$50) and the small-business interviewer kit (six listings, $5-$10). Coding interview listings exist ($3-$10), but none runs the candidate's code against hidden tests or measures how it scales. Kinds left for the last two nights: system design, case interviews, salary negotiation, the interviewer's kit. The timing exponent is measured on the buyer's machine and can move a little between runs; thresholds were set so the reference solutions sit well inside the linear class.

## 2026-12-17

| Skill | Catches | Agensi |
|---|---|---|
| [english-interview-coach-for-indonesians](2026-12-17/english-interview-coach-for-indonesians/) | A mock job interview in English for Indonesian speakers (interview-simulator week, night 2: English practice for Indonesian speakers): builds the question plan from the job ad and a 20-question bank (general, fresh-graduate, remote, tech) with sentence starters and follow-ups, then scores the transcript per answer: STAR structure, speaking time, English fillers, translation pauses ("how to say"), Indonesian words and particles, 20+ grammar patterns carried over from Bahasa Indonesia ("I am agree", "2 years experience", "discuss about", "I am graduated", present tense in a past story), numbers and results, job-ad term match, casual words, hedges, apologising for English, badmouthing, "anything is fine" on salary, clichéd weaknesses and no closing question, with a recurring-grammar table, a practice plan and exit code 1 for weak sessions | English Interview Coach for Indonesian Speakers: Mock Interview ($1, pending review) |

Rejected ideas: none needed beyond the theme. A search found generic English mock interview skills ($3-$20) and a filler-word counter ($5.90), but none aimed at Indonesian speakers' grammar transfer. Kinds left for the rest of the week: behavioral STAR from a job ad, technical coding, system design, case interviews, salary negotiation, and the interviewer's kit for small businesses. The grammar check is a fixed pattern list and the score is a word-pattern heuristic; the report says so.

## 2026-12-16

| Skill | Catches | Agensi |
|---|---|---|
| [wawancara-kerja-simulator](2026-12-16/wawancara-kerja-simulator/) | A mock job interview in Bahasa Indonesia (interview-simulator week, night 1: Indonesian wawancara kerja) for umum, fresh-graduate, BUMN (AKHLAK) and CPNS (BerAKHLAK) rounds: builds the question plan from the job ad and a 25-question bank with follow-ups, then scores the transcript of the answers per question: STAR structure, speaking time, filler words, numbers and results, job-ad term match, informal words, badmouthing a former boss, "terserah" on salary, clichéd weaknesses and no closing question, with a practice plan and exit code 1 for weak sessions | Wawancara Kerja Simulator: Indonesian Job Interview Practice ($1, pending review) |

Rejected ideas: none needed beyond the theme. A search for Indonesian-language
interview skills found no results (the English ones, such as Interview Simulator and
Get Hired, are $5-$9). Kinds left for the rest of the week: English interview practice
for Indonesian speakers, behavioral STAR from a job ad, technical coding, system
design, case interviews, salary negotiation, and the interviewer's kit for small
businesses. The score is a word-pattern heuristic and says so in the report.

## 2026-12-15

| Skill | Catches | Agensi |
|---|---|---|
| [push-notification-doctor](2026-12-15/push-notification-doctor/) | Why push notifications fail or never show up, from send logs and error responses of Firebase Cloud Messaging (HTTP v1, Admin SDK codes, the retired legacy API) and APNs, the FCM v1 message, APNs payload and headers or curl command, and the app's AndroidManifest.xml, google-services.json, iOS entitlements and Info.plist: errors grouped by cause with counts, masked tokens and the action (delete token, retry later, fix credentials, fix environment, fix request), UNREGISTERED and 410 tokens sent to again, APNs device tokens stored as FCM tokens, sending with another Firebase project than the app's, THIRD_PARTY_AUTH_ERROR, BadDeviceToken from sandbox vs production hosts, apns-topic and provider JWT mistakes, non-string data values, reserved keys, bad ttl, oversize payloads, data-only messages without high priority, silent pushes with priority 10 or no remote-notification background mode, images without mutable-content and missing POST_NOTIFICATIONS on Android 13+ | Push Notification Doctor: Fix FCM and APNs Errors ($1, live) |
| [postgres-connection-doctor](2026-12-15/postgres-connection-doctor/) | Why an app or psql cannot connect to PostgreSQL or runs out of connections, from client errors (psql, libpq, JDBC/HikariCP, psycopg, SQLAlchemy, node-postgres, Prisma, Django, Rails), the server log, pg_hba.conf, postgresql.conf or SHOW ALL, a pg_stat_activity export and PgBouncer's log and ini: pg_hba.conf evaluated first-match-wins for every refused connection with the line that decided it, missing lines for Docker networks, localhost resolving to ::1, reject lines hiding the lines below, md5 passwords under scram-sha-256 and password_encryption = md5, drivers too old for SCRAM, listen_addresses = localhost and wrong ports, peer and ident failures, missing roles and databases, idle pools and sessions idle in transaction filling max_connections, app pool timeouts, PgBouncer max_client_conn, query_wait_timeout, prepared statements in transaction pooling and pool sizes above the server's slots, and password guessing from internet addresses | PostgreSQL Connection Doctor: Fix Refused Connections ($1, pending review) |
| [isak35-masjid-yayasan-report](2026-12-15/isak35-masjid-yayasan-report/) | Draft ISAK 35 statements for a masjid, musala or yayasan from its cash book CSV (Laporan Posisi Keuangan, Laporan Penghasilan Komprehensif with aset neto yang dibebaskan dari pembatasan, Laporan Perubahan Aset Neto), the laporan kas per dana, cash per account and a weekly report for the Friday announcement, with funds classified as tanpa or dengan pembatasan from their names or a funds file; checks funds that went below zero because another fund paid for them, zakat spent without naming an asnaf, amil share over 12.5%, wakaf uang principal spent, zakat fitrah and qurban money left over, restricted money moved to other funds, spending outside a fund's purpose, duplicate kotak infak rows, unmatched setor and tarik tunai, Saldo column mismatches, unsplit opening balances and unreadable dates or amounts | ISAK 35 Financial Report for Masjid and Yayasan ($1, pending review) |

Rejected ideas: a Gunicorn/uWSGI worker timeout doctor, an App Store Connect ITMS
upload error decoder and an Ansible failure doctor (kept for later nights), a pinjol and
paylater cost checker (the current OJK interest and fee caps could not be verified), a
TLA+ helper (too broad) and a zero-cost growth review request (not deterministic). The
ISAK 35 skill drafts statements from the cash book and says it is not an audit; its
zakat, wakaf and purpose checks are keyword-based and flagged for the amil or pengurus
to review.

## 2026-12-14

| Skill | Catches | Agensi |
|---|---|---|
| [deep-link-verification-doctor](2026-12-14/deep-link-verification-doctor/) | Why Android App Links or iOS Universal Links open the browser instead of the app, per URL and per platform, from assetlinks.json and apple-app-site-association (saved with curl, and Apple's CDN copy), AndroidManifest.xml, signingReport or keytool fingerprints, adb shell pm get-app-links output and the iOS entitlements: the Play App Signing key missing from assetlinks.json, SHA-1 instead of SHA-256, wrong package or team ID, redirects, HTML served by a single-page-app rewrite, wrong Content-Type, missing autoVerify, BROWSABLE or DEFAULT, custom schemes mixed into web intent filters, wildcard hosts, malformed Associated Domains entries, components or paths that exclude the URL, a stale file on Apple's CDN, and device verification states such as legacy_failure or 1024 | Deep Link Doctor: Android App Links & iOS Universal Links ($1, live) |
| [ssh-connection-doctor](2026-12-14/ssh-connection-doctor/) | Why ssh, scp, sftp, rsync or git over SSH fails, from ssh -v/-vvv output, the server's auth.log, secure or journalctl lines, sshd_config or sshd -T, ~/.ssh/config, authorized_keys and .pub files and namei -l or ls -la listings: the stage that failed (name lookup, TCP, handshake, host key, login, session), key fingerprints matched across client, authorized_keys and server log, Permission denied (publickey) from StrictModes ownership and modes, a key missing or wrapped in authorized_keys, AllowUsers, locked accounts and root refusals, Too many authentication failures, RSA SHA-1 and old-algorithm mismatches, changed or unknown host keys in CI, unreadable private keys (CRLF, libcrypto, permissions), refused, timed-out and reset connections, MaxStartups, Received message too long in sftp, nologin shells and refused port forwards | SSH Connection Doctor: Fix Permission Denied & Login Errors ($1, live) |
| [pph-badan-fiscal-reconciliation](2026-12-14/pph-badan-fiscal-reconciliation/) | The rekonsiliasi fiskal PPh Badan for one tax year from a laba rugi or neraca saldo CSV: koreksi fiskal positif and negatif per account with the legal basis (sumbangan and the PP 93/2010 limit, entertainment and promosi without a daftar nominatif, PPh and tax penalties, cadangan and PSAK 24 provisions, natura before 2022, gaji sekutu in a CV, the KEP-220 50% rule for phones and sedans, income already taxed as final, dividends, commercial vs fiscal depreciation), five-year loss compensation with expiring losses flagged, PKP, PPh terutang at the Pasal 17 rate with the Pasal 31E facility, kredit PPh 22/23/24/25, PPh 29 or 28A, next year's PPh 25, the PP 55/2022 period and estimate, accounts that need a second look (rent or interest income that may be final, contract penalties, write-offs, CSR, gifts) and totals in the file that do not match the accounts | PPh Badan Calculator: Rekonsiliasi & Koreksi Fiskal ($1, live) |

Rejected ideas: a Composer dependency conflict doctor (a Drupal Composer skill exists
and resolver skills for npm, Flutter and CocoaPods were built on earlier nights),
trending video, script and design skills (the market is saturated), a TLA+ helper (too
broad) and a zero-cost growth review request (not deterministic). The PPh Badan skill
drafts the reconciliation from the company's own statement and says it is a
calculation aid, not tax advice, to be checked against current regulations.

## 2026-12-13

| Skill | Catches | Agensi |
|---|---|---|
| [certbot-failure-doctor](2026-12-13/certbot-failure-doctor/) | Why certbot renew or certonly failed, from letsencrypt.log, the command output, journalctl or a renewal .conf, per domain with the days left before the certificate expires: ACME 403 unauthorized and 404 on the HTTP-01 challenge (wrong webroot, redirects, a CDN or Cloudflare proxy in front, IPv6 AAAA records pointing elsewhere), connection and timeout errors (port 80 closed, firewall), DNS NXDOMAIN, SERVFAIL and CAA records that forbid Let's Encrypt, DNS-01 TXT records not found or not yet propagated, rate limits with the time they lift, port 80 already in use for standalone, nginx -t or apache configtest failing on reload, a missing DNS plugin or credentials file, and broken renewal configuration files | Certbot Let's Encrypt Renewal Failure Doctor ($1, live) |
| [android-gradle-build-doctor](2026-12-13/android-gradle-build-doctor/) | The real cause of a failed Android Gradle build, from the console output of native Android, Flutter and React Native projects: JDK, Gradle, Android Gradle Plugin and Kotlin versions that do not fit together (with the versions that do), AAR metadata asking for a newer compileSdk or AGP, missing namespace after AGP 8, manifest merger conflicts and android:exported, dependencies that cannot be resolved (jcenter, removed repositories, offline mode), duplicate classes, Java heap and Metaspace out of memory, R8 missing classes, signing configs and keystores, Kotlin metadata from a newer compiler, Flutter and React Native plugins that need a newer compileSdk, minSdk or NDK; the first error is separated from the lines that only repeat it | Android Gradle Build Failure Doctor (Flutter, React Native) ($1, live) |
| [sak-emkm-financial-statements](2026-12-13/sak-emkm-financial-statements/) | SAK EMKM financial statements for an Indonesian micro or small business (Laporan Laba Rugi, Laporan Posisi Keuangan with the balance check, draft CALK) from a journal or cash book CSV with optional opening balances, and the bookkeeping mistakes that make them wrong, each with its adjusting entry: unbalanced entries, cash or bank going negative, household spending that should be prive, equipment booked as expense, missing depreciation, KUR instalments booked as expense, loans or the owner's money booked as revenue, periodic HPP without a stock count, Saldo column errors, missing opening balances and accounts it cannot classify; reads Indonesian amounts and dates and shows the statements after the adjustments with --adjust | SAK EMKM Laporan Keuangan UMKM from Journal or Cash Book ($1, pending review) |

Rejected ideas: a PostgreSQL slow query log analyzer (six or more already exist), a
DMARC aggregate report analyzer (four or more exist), an Excel formula audit (six or
more exist), a reorder point and safety stock calculator (six or more exist), an
Indonesian tax penalty calculator (the monthly interest rate changes by KMK and the
2025 Coretax deadlines could not be verified), a zakat calculator and a stock opname
variance checker (both already exist), a TLA+ helper (too broad) and a zero-cost
growth review request (not deterministic). The SAK EMKM skill drafts statements from
the owner's records and says it is not an audit.

## 2026-12-12

| Skill | Catches | Agensi |
|---|---|---|
| [faraid-inheritance-calculator](2026-12-12/faraid-inheritance-calculator/) | Islamic inheritance (faraid) in exact fractions and Rupiah, by the majority view (Syafi'i school) or Indonesia's KHI: the estate first (half of the harta bersama to the surviving spouse, funeral costs, debts, wasiat capped at one third), then fixed shares, residuaries in order and who is excluded by whom (hajb), 'aul and radd, gharrawain, musytarakah, the grandfather with siblings (with mu'addah) and akdariyah; in KHI mode grandchildren replace a child who died first (ahli waris pengganti, Pasal 185); flags bequests above one third, debts larger than the estate, a remainder nobody can take, adopted children and the points where courts differ | Islamic Inheritance Calculator: Faraid, KHI and Rupiah ($1, live) |
| [haproxy-log-analyzer](2026-12-12/haproxy-log-analyzer/) | HAProxy 502, 503 and 504 errors from httplog/tcplog (syslog, journalctl, docker or kubectl, plain or .gz), with haproxy.cfg and the show stat CSV when given: every termination state decoded (SC, sC, sH, SH, sQ, PH, PR, cR, CD), errors grouped by backend, server and cause with time span, timers against the configured timeout and top requests, tied to health-check DOWN/UP events, "no server available" and reloads; queueing at server maxconn, lost SYNs in the connect time, the keep-alive race behind scattered 502s, retries without option redispatch, servers without health checks, connection limits, TLS handshake failures, and the default log format that has no timers | HAProxy Log Analyzer: 503 NOSRV, 504 sH, Termination Codes ($1, live) |
| [xcode-build-failure-doctor](2026-12-12/xcode-build-failure-doctor/) | The error that broke an Xcode build, separated from the lines that only repeat it (PhaseScriptExecution failed, linker command failed, exit code 65), with target, file, line and the failing script's own output, from raw xcodebuild, xcpretty, xcbeautify, fastlane gym, Flutter, React Native, Expo and GitHub Actions logs: CocoaPods out of sync, User Script Sandboxing, node not found, missing Flutter config, undefined and duplicate symbols (Objective-C, Swift module, C++), missing modules and -lPods, simulator architecture, libarclite and deployment targets, frameworks from another Swift compiler, signing and keychains, destinations, unshared schemes, Swift package resolution, build cycles, Multiple commands produce, Swift 6 concurrency, compiler crashes and test failures; says when the log hides the cause and how to get the raw one | Xcode Build Failure Doctor: Find the Real Error and Fix ($1, live) |

Rejected ideas: a Laravel log analyzer (one already exists), a Kafka consumer lag and
rebalance analyzer (a rebalance skill already exists), an Indonesian import duty
calculator for barang kiriman (rates and the weekly KMK exchange rates change by PMK),
a TLA+ helper (too broad) and a zero-cost growth review request (not deterministic).
The faraid calculator shows the points where scholars and courts differ instead of
picking one silently.

## 2026-12-11

| Skill | Catches | Agensi |
|---|---|---|
| [android-room-migration-doctor](2026-12-11/android-room-migration-doctor/) | Android Room "Migration didn't properly handle" crashes: the Expected/Found TableInfo dump (old one-line and Room 2.6+ multi-line formats) diffed the way Room compares it - missing or extra columns, NOT NULL vs nullable, type affinity, primary key, defaults, foreign keys and indices - with the ALTER TABLE or recreate-table SQL (using the exported createSql when given); two exported schema JSON files turned into a Migration object with renamed columns and tables spotted and AutoMigration suggested when it can do it; migrations never passed to addMigrations, versions with no path, "migration from X to Y was required but not found" and identity hash errors | Android Room Migration Fixer: Expected vs Found Explained ($1, live) |
| [postfix-mail-log-analyzer](2026-12-11/postfix-mail-log-analyzer/) | Why mail from a Postfix server bounces, is deferred or queues: mail.log (plain, .gz, journalctl or docker) and mailq followed per queue ID and recipient, grouped by cause and destination - port 25 blocked by the hosting provider, missing PTR, SPF/DKIM/DMARC rejections (including web forms sending as the visitor's Gmail address), Spamhaus and Microsoft S3150 block lists, Gmail and Yahoo rate limits, unknown users and typo domains, DNS failures in the chroot, smarthost login errors, mail loops; a compromised mailbox sending spam, SMTP password guessing that later succeeded, and configuration errors (Dovecot auth socket, tables not rebuilt with postmap, Spamhaus open-resolver errors), each with the fix | Postfix Mail Log Analyzer: Why Emails Bounce or Queue ($1, live) |
| [indonesian-property-transfer-tax](2026-12-11/indonesian-property-transfer-tax/) | Taxes on selling, gifting or inheriting land and houses in Indonesia, per transaction from a CSV or one sale: BPHTB for the buyer (NPOP vs NJOP PBB, NPOPTKP for the first acquisition and for inheritance, regional rate and reductions), PPh final for the seller (2.5%, 1% for a developer's rumah sederhana, 0% for public-use land, the SKB cases, market value for related parties) and PPN from a PKP developer with the 2026 PPN DTP (PMK 90/2025), exempt rumah sederhana and luxury homes; flags prices below NJOP, payments that differ from the calculation, taxes paid after the AJB date, PPAT fees above 1%, a 1% rate used by a non-developer and a buyer using the PPN DTP twice | Pajak Jual Beli Rumah: BPHTB, PPh & PPN DTP Calculator ($1, live) |

Rejected ideas: a PHP-FPM log and slowlog analyzer (a PHP log analyzer already
exists), a Spark event log analyzer (too broad for one night), an Indonesian overtime
(lembur) calculator (the October 2026 labour law may change it and its implementing
rules are pending), a Coretax e-Faktur XML validator (the import schema could not be
verified), marketplace settlement reconciliation (report columns change too often), a
TLA+ helper (too broad) and a zero-cost growth review request (not deterministic).
The property tax calculator keeps the PPN DTP period and limits as options because
they change by PMK; it says so.

## 2026-12-10

| Skill | Catches | Agensi |
|---|---|---|
| [nginx-error-log-doctor](2026-12-10/nginx-error-log-doctor/) | nginx 502, 504, 499, 413, 403 and 500 errors from the error log (plain, .gz or docker compose), with the access log and nginx -T as backup: a slow backend (the read timeout confirmed from request times) told apart from one that is down, restarting during a deploy (a burst that stops), crashing mid-request or resetting reused keep-alive connections, IPv4 backends behind [::1], PHP-FPM sockets missing, not permitted or out of workers, too-big headers, no live upstreams, SELinux, client_max_body_size, limit_req, worker_connections, try_files loops and startup or nginx -t failures; each with when it happened and the directive to change | nginx 502/504 Error Log Doctor: Upstream Timeouts Explained ($1, live) |
| [android-tombstone-analyzer](2026-12-10/android-tombstone-analyzer/) | Android native crashes (SIGSEGV, SIGABRT, SIGBUS, SIGTRAP) from tombstones, logcat or Play Console backtraces: null pointer, use-after-free, Scudo double free, FORTIFY overflow, stack overflow with the recursing function, CheckJNI misuse, uncaught C++ exceptions, fdsan, seccomp and MTE, with the first frame owned by the app, a bundled engine (Flutter, Unity, React Native, Hermes) or the system (WebView, GPU driver, libart); groups many crashes by signature with device and Android version counts, and gives the ndk-stack, llvm-addr2line or flutter symbolize command with the BuildId to check | Android Native Crash (Tombstone) Analyzer ($1, live) |
| [linux-oom-kill-analyzer](2026-12-10/linux-oom-kill-analyzer/) | Linux OOM kills from dmesg, journalctl -k, syslog, systemd-oomd, earlyoom and kubectl describe pod: a Kubernetes container, Docker container or systemd service at its own limit (pod UID, QoS class and container ID decoded from the cgroup path) told apart from the whole machine running out, and who held the memory (processes, a PHP-FPM or Apache worker pool, slab, tmpfs and shared memory, unused huge pages); flags restart loops, databases and sshd killed instead of the culprit, oom_score_adj, fragmentation and a JVM -Xmx equal to the container limit | Linux OOM Kill Analyzer (dmesg, Docker, Kubernetes) ($1, live) |

Rejected ideas: an Indonesian severance (pesangon) calculator (the new labour law
passed in October 2026 changes the multipliers and its implementing rules are still
pending), a Node.js heap snapshot leak finder (exists), an APK/AAB size analyzer
(2 listings), an iOS privacy manifest audit (3), R8 mapping retrace (exists), an
Android Gradle/Kotlin/JDK compatibility checker (its version table would go stale
within weeks), a PostgreSQL log analyzer (2), Terraform plan review (5), bank
reconciliation (5+), a zakat calculator (2), a TLA+ helper (too broad) and a
zero-cost growth review request (not deterministic).

## 2026-12-09

| Skill | Catches | Agensi |
|---|---|---|
| [mongodb-slow-query-analyzer](2026-12-09/mongodb-slow-query-analyzer/) | Slow MongoDB operations from the mongod log (4.4+ JSON lines, plain or .gz) or a system.profile export, grouped by query shape: COLLSCAN and missing or weak indexes (with a createIndex in equality-sort-range order), in-memory sorts and disk spills, unanchored or case-insensitive regex, skip pagination, unindexed $lookup, expiry deletes that should be a TTL index, lock, disk, ticket, write-concern and write-conflict waits, and redundant indexes from getIndexes() | MongoDB Slow Query Analyzer: Missing Indexes, COLLSCAN ($1, live) |
| [cocoapods-pod-install-doctor](2026-12-09/cocoapods-pod-install-doctor/) | A failed pod install or pod update explained: version conflicts between two libraries told apart from a stale Podfile.lock (which pod pins what, and the one command that fixes it), Flutter and React Native specifics, deployment target too low, misspelled pods, CDN and trunk errors, ffi / Ruby / activesupport crashes on Apple Silicon, libarclite and DT_TOOLCHAIN_DIR errors on new Xcode, script sandboxing; also reads pod env and crash reports and audits a Podfile and Podfile.lock | CocoaPods pod install Doctor: Fix Version Conflicts ($1, live) |
| [indonesian-umkm-final-tax](2026-12-09/indonesian-umkm-final-tax/) | PPh Final UMKM 0,5% (PP 55/2022) per masa from an omzet CSV (monthly or per transaction): the Rp500 juta exemption for individuals, the 7/4/3-year limits, the Rp4,8 miliar threshold and PKP registration, amounts withheld by customers, due dates; flags kurang setor with the billing code, late payments with an interest estimate, excess withholding, 2% PPh 23 withheld instead of 0,5%, income outside PP 55 (rent, construction, professions) and the last or a past eligible year | Indonesian UMKM Tax 0.5% Calculator: PPh Final PP 55 ($1, live) |

Rejected ideas: a DMARC report analyzer (3+ listings already), recipe and menu
costing (4 listings), MySQL replication repair (a bulk creator already covers it),
Postgres vacuum and bloat (exists), a Docker container doctor (many listings),
certbot renewal (covered by the TLS guard skill), systemd failures (3 broad
listings), an Android 16 KB page-size check (covered by a target-SDK-36 listing), a
zero-cost business growth review request (not deterministic) and a TLA+ helper (too
broad). The tax calculator follows PP 55/2022 as written and offers --batas-tahun for
later extensions; it says so.

## 2026-12-08

| Skill | Catches | Agensi |
|---|---|---|
| [redis-info-doctor](2026-12-08/redis-info-doctor/) | Redis trouble from saved INFO, SLOWLOG GET (redis-cli or JSON), --bigkeys / --memkeys and CLIENT LIST output: OOM with noeviction or a volatile policy and no TTLs, evictions, fragmentation (and when activedefrag helps), fork and persistence failures, replicas down or lagging, blocked and runaway clients, buffer limits, slow commands grouped by pattern (KEYS, big MGET/HGETALL, Lua), big keys and the commands that delete them without blocking | Redis Doctor: Diagnose OOM, Slow Commands, Big Keys ($1, live) |
| [flutter-pub-get-doctor](2026-12-08/flutter-pub-get-doctor/) | A failed flutter/dart pub get explained as who needs which version of what: versions pinned by the Flutter SDK (intl, collection, web), two packages on different majors, packages needing a newer Dart or Flutter (mapped to the Flutter release), Dart 2 projects on Dart 3, misspelled or missing packages, path and git dependencies, network and YAML errors; with the pubspec.yaml line to change and dependency_overrides only as a last resort. Also audits pubspec.yaml on its own | Flutter pub get Fix: Version Solving Failed Explained ($1, live) |
| [indonesian-fiscal-depreciation](2026-12-08/indonesian-fiscal-depreciation/) | Penyusutan and amortisasi fiskal for one tax year from an asset register CSV (UU PPh Pasal 11 and 11A): Kelompok 1-4 with garis lurus or saldo menurun, permanent and non-permanent buildings, intangibles, land, assets under construction, the remaining book value in the last year, disposals with laba/rugi pengalihan, and the koreksi fiskal against commercial depreciation; flags buildings on saldo menurun, unknown groups, bad dates or amounts, duplicate codes and Jumlah-row mismatches | Penyusutan Fiskal Calculator (Indonesia, UU PPh Pasal 11) ($1, live) |

Rejected ideas: CocoaPods pod install doctor (kept for a later night; one mobile
skill tonight), a request for a zero-cost AI-agent business growth review (not a
deterministic skill), a TLA+ helper (too broad for one night), and generic popular
topics (writing, video, LinkedIn scraping) that already have many listings. The
depreciation calculator uses the asset groups it is given and does not classify
assets itself; it says so.

## 2026-12-07

| Skill | Catches | Agensi |
|---|---|---|
| [go-goroutine-dump-analyzer](2026-12-07/go-goroutine-dump-analyzer/) | Go SIGQUIT dumps, pprof goroutine profiles (debug=1 and 2), panics and race reports: identical goroutines grouped, leaks (sends nobody receives, selects without ctx.Done), database/sql pools held by unclosed rows or open transactions, sql.Open per request, HTTP client connections held by unread bodies, mutex contention with the likely holder, deadlocks, nil map and nil pointer panics, races, unbounded recursion, and growth between two dumps | Go Goroutine Dump Analyzer: Leaks, Deadlocks, Panics ($1, live) |
| [ios-code-signing-doctor](2026-12-07/ios-code-signing-doctor/) | iOS signing and provisioning failures from the build log, .mobileprovision files, security find-identity output, entitlements, ExportOptions.plist and project.pbxproj: the certificate a profile is missing after a renewal (by SHA-1), expired profiles and certificates, devices not in the profile, capabilities missing from the profile, extensions missing from ExportOptions, automatic/manual signing conflicts, missing teams, errSecInternalComponent on CI | iOS Code Signing Doctor: Provisioning Profile Fixer ($1, live) |
| [indonesian-koperasi-shu-calculator](2026-12-07/indonesian-koperasi-shu-calculator/) | SHU distribution for a koperasi's RAT from an INI file and the member CSV: allocation by AD/ART percentages, jasa modal by simpanan and jasa usaha by transactions (or jasa pinjaman), indeks per Rp1.000, prorata for new members, members who left or died, rounding with the remainder shown; flags percentages not totalling 100, SHU not matching pendapatan minus biaya, neraca and Jumlah-row mismatches, duplicate members and unreadable amounts | Koperasi SHU Calculator: Pembagian Sisa Hasil Usaha ($1, live) |

Rejected ideas: iOS privacy manifest checker (2 listings), Postgres EXPLAIN
analyzer (8), Kafka consumer lag (4, including a Kafka log analyzer), a TLA+
request (too broad for one night). Redis doctor, Flutter pub version solving and
CocoaPods errors were kept for later nights. Tax on SHU is left out of the
koperasi calculator; it says so.

## 2026-12-06

| Skill | Catches | Agensi |
|---|---|---|
| [elasticsearch-shard-allocation-doctor](2026-12-06/elasticsearch-shard-allocation-doctor/) | Red or yellow Elasticsearch and OpenSearch clusters from saved API output: disk watermarks and the read-only block, more replicas than nodes, allocation left disabled, filters pointing at a removed node, shard limits, failed allocation retries, a primary with no valid copy, missing data tiers, version mismatches, each with the API call that fixes it | Elasticsearch Unassigned Shards Fixer: Red/Yellow Cluster ($1, live) |
| [android-r8-missing-class-fixer](2026-12-06/android-r8-missing-class-fixer/) | Release builds failing in minifyReleaseWithR8: each missing class sorted into safe to ignore, desktop Java, old Support Library, your own code or a real missing dependency, with the exact -dontwarn and -keep rules; R8 full-mode runtime crashes (Gson, Retrofit, classes loaded by name, kotlinx.serialization) and dangerous blanket rules | Android R8 Missing Classes Fixer for Release Builds ($1, live) |
| [indonesian-invoice-tax-checker](2026-12-06/indonesian-invoice-tax-checker/) | PPN and withholding on Indonesian invoices from a CSV recap: 12% charged on the full price in 2025, PPN added on top of an inclusive price, a non-PKP charging PPN, PPh 23 on the total with PPN or not doubled without NPWP, 2% withheld on rent or construction instead of final PPh 4(2), PP 55 vendors, line arithmetic and payments | Indonesian Invoice Tax Checker: PPN 12%, PPh 23, PPh 4(2) ($1, live) |

Rejected ideas: nginx error log analyzer (2 web-server log analyzers exist),
Postgres migration safety linter (8+ listings), Terraform plan review (8), bank
reconciliation (8), MySQL slow query log (2), inventory count variance and Linux
OOM killer (exist), a TLA+ request (too broad for one night). Special DPP nilai
lain rates and PPnBM amounts were left out of the invoice checker; it says so.

## 2026-12-05

| Skill | Catches | Agensi |
|---|---|---|
| [database-deadlock-analyzer](2026-12-05/database-deadlock-analyzer/) | MySQL/InnoDB and PostgreSQL deadlock reports: the two transactions, their statements and locks, the pattern (row order, gap locks on insert, duplicate-key checks, foreign keys, S-to-X upgrades, DDL, advisory locks), repeats grouped, and the fix with a retry | Database Deadlock Analyzer for MySQL and PostgreSQL ($1, live) |
| [indonesian-payroll-thr-bpjs](2026-12-05/indonesian-payroll-thr-bpjs/) | THR full or prorated (daily and piece-rate workers, PKWT/PKWTT leavers, H-7 deadline, 5% late fine), BPJS Kesehatan and Ketenagakerjaan shares with wage caps and the UMK floor, and the December PPh 21 settlement after TER | Indonesian Payroll Calculator: THR, BPJS, PPh 21 ($1, live) |
| [jvm-gc-log-analyzer](2026-12-05/jvm-gc-log-analyzer/) | GC pauses and memory growth from JDK 8 and unified GC logs: leaks, Full GCs and their causes, evacuation failures, humongous allocations, metaspace, System.gc(), ZGC stalls, GC threads starved of CPU | JVM GC Log Analyzer: Pauses, Leaks, Full GCs ($1, live) |

Rejected ideas: Flutter Android build doctor (exists at $12), Laravel log
analyzer (exists), OpenAPI breaking-change diff (5 listings), Docker build
explainer and Expo build doctors (exist), a TLA+ request (too broad for one
night). Monthly PPh 21 TER tables were left out of the payroll skill: the
official tables couldn't be fetched, and they aren't typed from memory.

## 2026-12-04

| Skill | Catches | Agensi |
|---|---|---|
| [npm-peer-conflict-fixer](2026-12-04/npm-peer-conflict-fixer/) | npm ERESOLVE, pnpm unmet-peer and yarn YN0060 peer conflicts, grouped per package, with known replacements, upgrade checks, scoped overrides and the cost of --legacy-peer-deps | npm ERESOLVE Peer Dependency Conflict Fixer ($1, live) |
| [ios-crash-report-analyzer](2026-12-04/ios-crash-report-analyzer/) | iOS .ips and .crash reports: Swift traps, uncaught Objective-C exceptions, EXC_BAD_ACCESS nil vs freed object, watchdog 0x8badf00d, 0xdead10cc, jetsam, and whether symbolication is needed | iOS Crash Report Analyzer: .ips and .crash Explained ($1, live) |
| [indonesian-kpr-loan-simulator](2026-12-04/indonesian-kpr-loan-simulator/) | KPR installment jump after the fixed rate, stress case, fees in the effective cost, prepayment penalties, flat vs effective rates, offers ranked by how long the loan is kept | Indonesian KPR Simulator: Fixed-to-Floating, Flat vs Effective ($1, live) |

Rejected ideas: webhook signature debugger (5+ listings), JWT decoder (5), pip
resolver conflicts (overlaps a dependency-hygiene skill, and tonight already has a
resolver skill), Lighthouse report fixer (2+), TLS certificate checks (5), generic
mortgage calculators (exist; KPR-specific angle taken instead), TLA+ helper (the one
open request; too broad for a deterministic script in one night).

## 2026-12-03

| Skill | Catches | Agensi |
|---|---|---|
| [indonesian-terbilang](2026-12-03/indonesian-terbilang/) | Writes Rupiah amounts in Indonesian words for kwitansi and invoices (KBBI spelling, title case, # fences, English), reads them back, and checks CSV exports for words that don't match the figure | Indonesian Terbilang: Amount in Words for Kwitansi ($1, live) |
| [android-manifest-audit](2026-12-03/android-manifest-audit/) | AndroidManifest release blockers: missing android:exported, exported components and providers, debuggable builds, backups, cleartext and user CAs, Android 14 foreground-service permissions, POST_NOTIFICATIONS, Play-restricted permissions, target API | AndroidManifest Audit: Security, Android 14 and Play Policy ($1, live) |
| [kubernetes-pod-triage](2026-12-03/kubernetes-pod-triage/) | Why pods crash, stay Pending or never get Ready, from saved kubectl describe output and logs: OOMKilled, exit codes, image pulls, missing Secrets, scheduling, volumes, probes, evictions | Kubernetes Pod Triage: CrashLoopBackOff, OOMKilled, Pending ($1, live) |

Rejected ideas: inventory reorder point planner (5+ listings), MySQL slow query log
digest (exists), Linux OOM / server incident triage (exists), nginx access log
report (4), docker-compose doctor (5+), iOS privacy manifest checker (2), locale-safe
CSV import (exists), Flutter dependency conflicts (no evidence of demand), TLA+ helper
(the one open request; too broad for a deterministic script in one night).

## 2026-12-02

| Skill | Catches | Agensi |
|---|---|---|
| [qris-payload-tool](2026-12-02/qris-payload-tool/) | Decodes and validates QRIS payment-code text (fields, NMID, CRC-16, fee tags, length limits) and turns a static QRIS into a dynamic one with a fixed Rupiah amount | QRIS Decoder and Static-to-Dynamic Converter ($1, live) |
| [har-performance-analyzer](2026-12-02/har-performance-analyzer/) | Why a page loads slowly, from a HAR: slow TTFB, failed requests, redirects, missing compression and caching, large images and bundles, duplicate API calls, HTTP/1.1 queueing, third parties | HAR File Analyzer: Find Why Your Page Loads Slowly ($1, live) |
| [java-thread-dump-analyzer](2026-12-02/java-thread-dump-analyzer/) | Why a JVM service hangs, from jstack/jcmd dumps: deadlocks, exhausted HikariCP or HttpClient pools and who holds them, lock contention, slow SQL/HTTP calls, regex backtracking, threads stuck across dumps | Java Thread Dump Analyzer: Find Hangs, Deadlocks, Pools ($1, live) |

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
