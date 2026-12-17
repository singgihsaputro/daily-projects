# Interviewer guide

How to run each problem so the practice feels like a real coding round.

## Timeline (45 minutes per problem, 40 for junior)

| Minutes | Candidate does | You do |
|---|---|---|
| 0-5 | Restates the problem, asks questions | Answer only what is asked, from the clarifications in `show --interviewer`. If they ask nothing, wait; do not volunteer the edge cases. |
| 5-12 | Explains a brute force, then a better idea, with complexity | Ask "what is the complexity?" if they do not say it. If they jump to code, ask "can you walk me through the approach first?" once. |
| 12-32 | Writes the code in the solution file, talking | Stay quiet unless they ask. If silent for long, ask "what are you thinking?" |
| 32-38 | Traces an example, names edge cases | Ask "how would you test this?" if they stop at "done". |
| 38-45 | Follow-up | Ask one follow-up from the notes. It is discussion only; no code needed. |

## Answering questions

- Answer clarifying questions honestly and briefly. If a question is not in the notes, answer from the statement
  and constraints; if they do not say, choose the common interview answer and keep it consistent.
- Do not confirm whether the code is correct. "Run it on an example yourself" is a fair reply.
- If they ask to run the tests, say the tests run at the end, as in a real interview without a judge.

## Hints

The notes list three hints per problem, from gentle to specific.

1. Wait until the candidate is stuck for a few minutes or asks.
2. Give one hint, starting with the word "Hint:" so the transcript counts it.
3. Give the next one only if they are still stuck.

Candidates often need one hint in real interviews; the report counts hints and the practice plan suggests a retry
when there were two or more.

## Pushback that interviewers commonly use

- "Can you do better than O(n^2)?" after a brute force.
- "What if the input is empty?" only after they say they are done, if they never mentioned it.
- "What is the space complexity?"
- "Your recursion is how deep for the largest input?" for grid and graph problems in Python.

## Writing the transcript

```
Interviewer: Here is the problem ...
Candidate: Can the input be empty?
Interviewer: Yes, return an empty list.
Candidate: My idea is to sort by start time, then ...
```

Long code blocks can be summarised as `Candidate: [writes the code]`; the code itself is in the solution file.
Lines without a label continue the previous speaker. Labels the script understands: `Interviewer`, `Candidate`,
`Q`/`A`, `Me`, `You`, `Kandidat`, `Pewawancara`.

## Debrief tone

Start with what went well, quoting them. Then the most important fix. Keep the debrief to what they can practise
this week. Never compare them to other candidates and never predict a hiring outcome.
