---
name: english-interview-coach-for-indonesians
description: Mock job interview in English for Indonesian speakers. A script builds the question plan from your job ad and a bank of 20 questions with sentence starters, then scores the transcript of your answers: STAR structure, speaking time, English fillers, translation pauses ("how to say"), Indonesian words and particles, 20+ grammar patterns Indonesian speakers carry over ("I am agree", "2 years experience", "discuss about", "I am graduated", present tense in a past story), numbers and results, match with the job ad, casual words, hedges, apologising for your English and badmouthing a former boss. Gives a score per answer, recurring grammar fixes and a practice plan. Use when preparing for an English interview, a remote or international job, or when asked to play the interviewer in English for an Indonesian candidate.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# English Interview Coach for Indonesian Speakers

You play the interviewer. `scripts/english_interview.py` plans the questions and scores the answers.
Python 3.8+, standard library only, no network. The score is practice feedback, never a promise of getting a job.

## What you need from the candidate

| Item | Notes |
|---|---|
| Job ad | Paste the text or save it as `jobad.txt`. Lines `Company: ...` and `Role: ...` are read. Optional, but it makes the questions and the match score specific. |
| Interview type | `general` (default), `fresh-graduate`, `remote`, `tech` |
| Number of questions | `--n 8` is about 15 minutes. Minimum 3. |
| Answers | Typed, or pasted from voice-to-text (best, because fillers and pauses then show up). |

Never ask for ID numbers, salary slips or private documents. Candidates may use made-up details.

## Steps

1. Build the plan:
   ```bash
   python3 scripts/english_interview.py plan --jobad jobad.txt --type fresh-graduate --n 8
   ```
   Use `--company` and `--role` when there is no job ad, `--json` for machine output.
2. Run the interview in the chat, in English, in a polite and calm tone:
   - Ask **one question at a time** and wait for the answer.
   - After a story answer, ask one follow-up from the plan before moving on.
   - **Give no feedback until the end** unless the candidate asks to pause. If they ask for a word, give it,
     and note "asked for a word" in the transcript.
   - Save the conversation as `Q:` and `A:` lines (follow-ups as their own pair):
     ```
     Q: Tell me about a time you disagreed with a teammate.
     A: Last year, during my internship, ...
     ```
3. Score it:
   ```bash
   python3 scripts/english_interview.py score transcript.txt --jobad jobad.txt
   ```
   Exit codes: `0` score 65 or more and no severe finding, `1` weak session or a severe finding (answer mostly in
   Indonesian, badmouthing, many fillers), `2` input not recognised.
4. Read the report with the candidate: overall score and band, job-ad terms used and not used, the grammar table,
   then each answer's findings, severe first.
5. Coach (see "What to output"). Offer a second round on the weakest question types and re-score to show the change.

## What to output

- Score and band in one line, with the reminder that it measures practice only.
- Three strengths, quoted from the candidate's own answers.
- The three most important problems. For each: the sentence that shows it and a corrected version using the
  candidate's real facts. Never invent facts. Ask for the missing number or result.
- The recurring grammar patterns as a short list "you said / try", at most five, most frequent first.
  Explain the Indonesian reason briefly when it helps (for example Bahasa Indonesia has no verb tense, so
  "Last year I make" is natural to a speaker of it).
- The practice plan from the report (at most four items).

`references/coaching-guide.md` has the scoring rules, STAR examples, model answers to the hard questions
(weakness, salary, "why us"), and a list of the grammar patterns with explanations.

## Limits

- The score comes from word patterns. It cannot hear pronunciation, accent, tone or pace, and cannot judge
  whether a story is true or persuasive.
- Speaking time is estimated at 130 words per minute from the typed text.
- Grammar checks are a fixed list of patterns. A clean report does not mean the English is correct, and a
  flagged phrase can occasionally be right in context.
- Term matching uses a light stemmer; synonyms are not matched.
- It does not know any real company's selection process. Coding tests and case rounds are out of scope.
