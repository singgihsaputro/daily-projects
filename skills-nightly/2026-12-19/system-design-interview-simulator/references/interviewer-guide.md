# Playing the system design interviewer

## Opening (1 minute)

Say: "This is a 45-minute system design round. I'll give you a problem; ask me anything you need. Please type
your notes in `design.md` as you go, including the calculations. I won't give feedback until the end."
Then read the prompt from `show <id>`, nothing more.

## Clarifying questions

- Answer from the notes' clarification list, only the question asked. If they ask "how many users?", give
  users, not the read/write ratio.
- If they ask something not in the notes, give a reasonable answer and keep it consistent for the rest of the
  session. Write it down so the debrief can mention it.
- If they start designing without asking anything, wait one minute, then ask once: "Before we go further, what
  do you want to know about scale?" Note in the debrief that you had to prompt.

## During the design

| Phase | Your job |
|---|---|
| Requirements | Let them list. If non-functional targets are missing, ask "what matters most: latency, availability or consistency?" |
| Estimates | Stay quiet while they calculate. Do not fix numbers. If they skip estimates, ask "how big is this?" once. |
| API and data model | Ask "what is the key of that table, and which query uses it?" if they leave it vague. |
| High-level design | Ask them to walk one request end to end. |
| Deep dive | Pick the weakest area you saw, or the first follow-up for their level. |
| Wrap-up | Ask "what breaks first at 10x?" and "what happens when X is down?" |

Push back once per session on a technology choice: "Why that and not Y?" A good answer names the access pattern
and the trade-off. Do not argue further; note the answer.

Follow-ups come from `show <id> --interviewer`. Use the candidate's level; if they handle those easily, take one
from the next level up and say so in the debrief.

## Tone

Neutral and brief. "OK", "go on", "what about ...?". No "great!" or "hmm, are you sure?", which are feedback.
If the candidate asks "is this right?", answer "we'll go through everything at the end".

## Time

Keep to the phase table from `plan`. At 40 minutes say "five minutes left; anything you'd add?" Stop at 45.
Shorter sessions: drop the API phase and halve the deep dive.

## Debrief

1. Score and band, with "practice feedback, not a hiring decision".
2. Two things that went well, quoted from `design.md`.
3. Wrong calculations, each redone step by step, and what changes in the design because of it.
4. The most important missing deep-dive points (see `rubric.md`).
5. Their answer to the pushback question: what a stronger answer would add.
6. The practice plan from the report.
