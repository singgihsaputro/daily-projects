---
name: coding-interview-simulator
description: Mock technical coding interview where your code is actually run. The agent plays the interviewer with a bank of 12 classic problems (two sum, intervals, sliding window, anagrams, islands, rotated binary search, meeting rooms, course schedule, coin change, rain water and more), picked by level and the job ad. A script runs your Python solution in a separate process against the examples and hidden edge-case tests (empty input, duplicates, zeros, touching intervals, greedy traps, 3,000-deep recursion), catches infinite loops and crashes, times it on inputs up to 128,000 to measure how it really scales (n^1 vs n^2, O(log n) vs a linear scan), checks the complexity you claimed, and reads the transcript for clarifying questions, approach before code, edge cases, testing and hints used. Gives a score out of 100 and a practice plan. Use when practising a coding or LeetCode-style interview, or when asked to play a technical interviewer.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Coding Interview Simulator

You play the interviewer. `scripts/coding_interview.py` picks the problems, runs the candidate's code and
scores it. Python 3.8+, standard library only, no network. Solutions are written in Python. The score is
practice feedback, never a promise of passing a real interview.

## What you need from the candidate

| Item | Notes |
|---|---|
| Level | `junior`, `mid` (default) or `senior` |
| Job ad | Optional. Save it as `jobad.txt`; topic words (routing, scheduling, caching, payments...) steer the problems. |
| Solution file | The candidate writes the code in a `.py` file, one per problem. Keep the function name from the starter. A LeetCode-style `class Solution` with a camelCase method also works. |

## Steps

1. Plan the session:
   ```bash
   python3 scripts/coding_interview.py plan --level mid --job-ad jobad.txt
   ```
   `list` shows the whole bank. Use `--count 1` for a short session.
2. For each problem, read your notes first (never show them to the candidate):
   ```bash
   python3 scripts/coding_interview.py show merge-intervals --interviewer
   ```
   Then show the candidate only `show merge-intervals` (statement, signature, examples) and create the file:
   ```bash
   python3 scripts/coding_interview.py starter merge-intervals > solution_merge.py
   ```
3. Run the interview as a real interviewer would. See `references/interviewer-guide.md`.
   - Let the candidate restate the problem and ask questions. Answer from the notes' clarifications only.
   - Ask for the approach and its complexity before any code. Push back once on a brute force.
   - **No feedback on correctness while they code.** Do not run the tests for them; do not reveal hidden tests.
   - Give a hint only when they are stuck for a while or ask, one at a time, from the notes, and say "hint" so the
     transcript counts it.
   - Ask them to trace an example and name edge cases before they say "done".
   - Keep the conversation as `Interviewer:` and `Candidate:` lines in `transcript.txt`.
4. Score it:
   ```bash
   python3 scripts/coding_interview.py run merge-intervals solution_merge.py --transcript transcript.txt
   ```
   Without a transcript, pass what they said with `--claimed "O(n log n)"`. Add `--json` for machine output.
   Exit codes: `0` every test passes at the expected efficiency, `1` something failed, `2` input not recognised.
5. Read the report and give the debrief (below). Ask a follow-up question from the notes if time is left.

## Reading the report

- **Correctness (60)**: examples, hidden edge-case tests and the generated inputs. Each failure shows the input,
  the expected and actual result or the error with the line number. Infinite loops show as `timeout`.
- **Efficiency (25)**: time per call at growing sizes, and the fitted exponent. `too slow` means one call took
  over a second before the largest size; `slower than expected` means it finished but grows faster than the
  target (for example a linear scan where O(log n) is required); `crashes at scale` is usually a
  `RecursionError`.
- **Process (15)**, only with a transcript: clarifying questions, approach before code, complexity stated and
  whether it matches the measurement, edge cases named, code traced. Hints are counted, not subtracted.
- Without a transcript the score is out of 85 and scaled to 100.

## What to output

- Score and band in one line, with "practice feedback, not a hiring decision".
- What went well, quoting the candidate.
- Each failed test: why the code fails that case, pointing at the line, and the smallest fix. Let them fix it
  and re-run; show the new score.
- Efficiency: the measured growth against the target and, if slow, the bottleneck in their code and the data
  structure that removes it.
- The practice plan from the report (at most five items) and one follow-up problem from `plan`.

Never write the full solution for them unless they ask after the debrief.

## Limits

- Python solutions only. The code runs on this machine in a separate process with time limits; it is not a
  security sandbox, so run only code the candidate wrote for the exercise.
- The tests are a fixed set and the timing is measured on this machine. Passing does not prove the code is
  correct for every input, and the growth exponent can move a little between runs.
- Space complexity is not measured.
- Transcript checks are keyword-based. They cannot judge how clear the explanation was.
- Twelve problems; this does not cover system design, SQL or language-specific trivia.
