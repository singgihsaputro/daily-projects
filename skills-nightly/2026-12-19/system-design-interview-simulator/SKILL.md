---
name: system-design-interview-simulator
description: Mock system design interview with the capacity-estimate arithmetic actually checked. The agent plays the interviewer on a bank of 10 problems (URL shortener, rate limiter, chat, news feed, notifications, file sync, ride-hailing dispatch, web crawler, payments ledger, autocomplete), picked by level and job ad, with fixed answers to clarifying questions. A script recomputes every "expression = result" in the candidate's notes (per-day vs per-second slips, K/M/B and KB/GB suffix slips, bits vs bytes, lost zeros), compares the key figures (QPS, peak, storage, servers) with the interviewer's numbers, and scores the write-up on requirements, estimates, API, data model, design, problem-specific deep-dive points, bottlenecks, trade-offs and failures, flagging technologies named without a reason and design before requirements. Gives a score out of 100 and a practice plan. Use when practising a system design interview, checking back-of-the-envelope estimates, or when asked to play a system design interviewer.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# System Design Interview Simulator

You play the interviewer. `scripts/sd_interview.py` picks the problem, checks the candidate's arithmetic and
scores the write-up. Python 3.8+, standard library only, no network. The score is practice feedback, never a
promise of passing a real interview.

## What you need from the candidate

| Item | Notes |
|---|---|
| Level | `mid`, `senior` (default) or `staff`. Staff expects more deep-dive points, failures and trade-offs. |
| Job ad | Optional. Save it as `jobad.txt`; words such as payments, chat, location, search steer the problem. |
| Write-up | The candidate types their notes during the interview into `design.md` (plain text or Markdown): requirements, estimates, API, data model, design, deep dive. A diagram can be described in words or as an arrow list (`client -> LB -> service`). |

Estimates must be written as `expression = result` to be checked, for example
`Write QPS = 100M / (30 × 86,400) = 38.6/s`. Suffixes K, M, B (billion), T, and sizes bytes, KB, MB, GB, TB, PB
(decimal; KiB, MiB for binary) are understood; `20% of 50M` works; `requests/day` is read as a unit, not a division.

## Steps

1. Plan the session:
   ```bash
   python3 scripts/sd_interview.py plan --level senior --job-ad jobad.txt
   ```
   `list` shows the bank; `--problem payment-ledger` forces one; `--count 2` for two rounds.
2. Read your notes first, never show them to the candidate:
   ```bash
   python3 scripts/sd_interview.py show payment-ledger --interviewer
   ```
   Then give the candidate only the prompt (`show payment-ledger`).
3. Run the interview as a real interviewer would. See `references/interviewer-guide.md`.
   - Answer clarifying questions only from the notes, and only what was asked. If they never ask for the
     numbers, let them assume their own and note it.
   - Keep time with the phase table from `plan` (45 minutes). Nudge once if they skip requirements or estimates.
   - **No feedback while they design.** Do not correct their arithmetic; the report does that.
   - Ask two or three follow-ups from the notes for their level, one at a time, and push back once on a choice
     they made ("why Cassandra and not Postgres here?"). Ask them to add the answers to `design.md`.
4. Score it:
   ```bash
   python3 scripts/sd_interview.py score payment-ledger design.md --level senior
   ```
   `math design.md` checks only the arithmetic, for any problem. Add `--json` for machine output.
   Exit codes: `0` score 60+ and no arithmetic error, `1` score under 60 or a wrong calculation, `2` input not
   recognised.
5. Read the report and give the debrief (below).

## Reading the report

- **Estimate arithmetic**: every calculation recomputed. `wrong` comes with the likely slip: about 86,400x is a
  per-day figure used as per-second, 1,000x is a K/M/B or KB/GB suffix, 8x is bits vs bytes, 10x a lost zero.
  `rounded` (16-60% apart) is fine if the candidate said they rounded.
- **Key figures**: the candidate's QPS, peak, storage or server count against the figures that follow from the
  interviewer's numbers. `missing` means no line with that figure; `Nx off` usually traces back to a wrong row in
  the arithmetic table or a number they assumed instead of asking.
- **Areas (100 points)**: requirements 12, estimates 15, API 8, data model 10, high-level design 10, deep dive 20,
  bottlenecks 10, trade-offs 8, failures 7. Evidence shows the words that earned the points.
- **Deep-dive coverage**: the problem-specific points a strong answer covers. The target is 50% at mid, 63% at
  senior, 75% at staff.
- **Notes**: technologies named with no reason in the same sentence, design before requirements, a short
  write-up, staff-level gaps.

## What to output

- Score and band in one line, with "practice feedback, not a hiring decision".
- What went well, quoting their write-up.
- Each wrong calculation: the line, the correct working step by step, and how it changes the design (for
  example 23K messages/s instead of 23 means a partitioned store, not one database).
- The two or three missing deep-dive points that matter most for this problem, each with one sentence on what
  a strong answer says. Use `references/rubric.md`.
- The practice plan from the report (at most five items) and one follow-up question to answer next time.

Never hand over a full model answer unless they ask after the debrief.

## Limits

- The checks are keyword and pattern based. They show what the write-up contains, not whether the design is
  good; your debrief judges the design.
- Only calculations written as `expression = result` are checked. Ranges ("3-5 TB"), words ("about a
  thousand") and drawings are skipped. A lone `B` means billion, not bytes.
- Key figures are matched from lines with the right words (QPS, peak, storage...). Unusual wording can show as
  `missing`; check the line yourself.
- Ten problems in English. No diagram tool; the candidate describes the diagram in text.
