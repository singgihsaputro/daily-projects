---
name: wawancara-kerja-simulator
description: Mock job interview in Bahasa Indonesia (simulasi wawancara kerja) for fresh graduates, private-sector roles, BUMN (AKHLAK values) and CPNS/ASN (BerAKHLAK) rounds. A script builds the question plan from the job ad (company, role, key terms) and a bank of 25 Indonesian interview questions with follow-ups, then scores the transcript of your answers: STAR structure (situasi, tugas, aksi, hasil), speaking time, filler words (eee, anu, gitu, kayak), numbers and results, match with the job ad, informal words, badmouthing a former boss, "terserah" on salary, clichéd weaknesses, and not asking any closing question. Gives a score per answer, a practice plan, and a non-zero exit code for weak sessions. Use when preparing for wawancara kerja, HRD or user interview, BUMN or CPNS interview, or when asked to play the interviewer in Indonesian.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Wawancara Kerja Simulator

You play the interviewer, `scripts/wawancara.py` plans the questions and scores the answers. Python 3.8+,
standard library only, no network. The score is practice feedback, never a promise of passing or getting a job.

## What you need from the candidate

| Item | Notes |
|---|---|
| Job ad (iklan lowongan) | Paste the text or save it as `jobad.txt`. Lines like `Perusahaan: ...` and `Posisi: ...` are read. Optional but it makes the questions and the match score specific. |
| Interview type | `umum` (default), `fresh-graduate`, `bumn`, `cpns` |
| Number of questions | `--n 8` is about 15 minutes. Minimum 3. |
| Language of answers | Bahasa Indonesia. Candidates can type or paste a voice-to-text transcript. |

Never ask for ID numbers, a real salary slip or private documents. Use made-up details if the candidate prefers.

## Steps

1. Build the plan:
   ```bash
   python3 scripts/wawancara.py plan --jobad jobad.txt --type fresh-graduate --n 8
   ```
   Use `--company` and `--role` if there is no job ad text, `--json` for machine output.
2. Run the interview in the chat, in Bahasa Indonesia and in a polite, formal tone:
   - Ask **one question at a time** and wait for the answer.
   - After a behavioral answer, ask one follow-up from the plan (or a probe such as "Apa peran Anda sendiri?") before moving on.
   - **Give no feedback until the end** unless the candidate asks to pause. Stay in character.
   - Keep each question and answer in a transcript file with `P:` (interviewer) and `K:` (candidate) lines:
     ```
     P: Ceritakan pengalaman ketika Anda berbeda pendapat dengan rekan satu tim.
     K: Saat magang, ...
     ```
   Follow-up questions go in the transcript as their own `P:` / `K:` pair.
3. Score it:
   ```bash
   python3 scripts/wawancara.py score transcript.txt --jobad jobad.txt
   ```
   Exit codes: `0` score 65 or more with no severe finding, `1` weak session or a severe finding (for example
   speaking badly about a former employer), `2` input not recognised.
4. Read the report with the candidate: overall score and band, job-ad terms they did and did not use, then each
   answer's findings, severe first.
5. Turn the report into coaching (see "What to output"). Offer a second round on the weakest question types, and
   re-score to show the change.

## What to output

- The score and band in one line, with the reminder that it measures practice only.
- Three strengths quoted from the candidate's own answers.
- The three most important problems, each with the sentence from the answer that shows it and a rewritten
  version using the candidate's real facts. Never invent facts for them: ask for the missing number or result.
- The practice plan from the report (at most four items) and what to repeat next time.

For BUMN and CPNS rounds, tie answers to the values in the plan (AKHLAK, BerAKHLAK) with a concrete behavior,
not a recited acronym. `references/panduan-wawancara.md` has the scoring rules, STAR examples in Indonesian,
sample answers to the hard questions (kelemahan, gaji, kegagalan, kenapa keluar), and notes for each type.

## Limits

- The score is built from word patterns: STAR markers, filler lists, numbers, key terms. It cannot judge whether
  a story is true, persuasive or well delivered, and it cannot hear tone or pronunciation.
- Speaking time is estimated at 140 words per minute from the typed text.
- Term matching uses a light Indonesian stemmer; synonyms are not matched, so a candidate who says "persediaan"
  for "stok" gets no credit for that term.
- It does not know the real selection process of any company, BUMN or ministry, and psychological tests,
  SKD/CAT and group discussions are out of scope.
