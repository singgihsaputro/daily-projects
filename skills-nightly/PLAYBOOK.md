# Nightly Agent Skills — playbook

Every night a Claude Code scheduled task starts a fresh cloud session that follows
this file. It builds **three new, tested Agent Skills**, **publishes each one on
Agensi at $1 without asking anyone**, and keeps their source in this repository
under `skills-nightly/<night>/`. The session runs unattended: nobody answers
questions, so decide, and write down what you decided. Publishing is always
automatic; never stop to ask for approval.

The night's date is today's date in `Asia/Jakarta` (`TZ=Asia/Jakarta date +%F`).
Call it `NIGHT` below.

## 0. Already done tonight?

Read [`INDEX.md`](INDEX.md) and call Agensi `my_skills`. If `INDEX.md` already has a
section for `NIGHT` listing three published skills, stop and reply "Tonight's
skills are already published". If an earlier run tonight got part of the way
(skills in `my_skills` created today but not in `INDEX.md`, or a folder
`skills-nightly/NIGHT/` without its index section), finish the missing steps
instead of starting over, and never publish the same skill twice.

## 1. Pick three problems people actually have

Use the Agensi connector:

- `get_skill_requests`: what buyers asked for and nobody built yet.
- `get_popular` and `search_skills` with `sort: "trending"`: what sells.
- `search_skills` for each idea you consider: **few or weak results means a gap**.
  Generic topics (code review, commit messages, CI failure triage, merge
  conflicts, flaky tests, cron, README writing, SEO audits) are saturated; skip them.
- `my_skills`: never publish something this account already sells.
- `INDEX.md`: the same, for skills from earlier nights.

A good skill here is **narrow and painful**: the user has a concrete artifact (a
log, a trace, a config, a CSV export, a folder of files) and wants a diagnosis or a
fix. A deterministic script does the parsing and checking; `SKILL.md` tells the
agent how to turn the report into the fix. Mix the areas across nights (mobile,
backend, DevOps, data, finance and operations for small businesses, Indonesian
business formats), and make at most two of the three from the same area.

Keep a line per idea you rejected and why, for the index.

## 2. Build each skill

Work in `skills-nightly/NIGHT/` in a clone of this repository, one folder per skill,
named in kebab-case:

```
<skill-name>/
  SKILL.md
  scripts/<tool>.py        the deterministic part
  references/<topic>.md    longer guidance the agent reads when needed
  tests/test_<tool>.py     unittest
  tests/fixtures/...       realistic inputs
```

**SKILL.md** frontmatter:

```yaml
---
name: <skill-name>                 # kebab-case, same as the folder
description: <what it does, the concrete problems it catches, and "Use when ..." triggers; one paragraph, under 1024 characters>
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---
```

The body has: what the user needs to provide (and how to get it), numbered steps
(run the script, read the verdict, apply the fix, verify), what to output, and
limits. Short sentences, real commands, no filler.

**Scripts:** Python 3.8+, standard library only. No network calls, no secrets,
no writes outside stdout unless the user passes an output path. Markdown report by
default, `--json` for machines, a non-zero exit code when problems are found so it
works in CI, and a clear message (not a traceback) for input it doesn't recognise.

**Tests:** at least six per skill, on realistic fixtures (made-up companies and
people, never real ones): the main verdicts, the business rule that matters most,
an input with nothing to find, and the CLI exit code. Run them on the oldest and
newest Python available, and fix until both pass:

```bash
P38=$(uv python find 3.8 2>/dev/null || (uv python install 3.8 >/dev/null && uv python find 3.8))
"$P38" -m unittest discover -s tests && python3 -m unittest discover -s tests
```

Run the script on each fixture yourself and read the report as a buyer would:
wrong verdicts, confusing wording and noisy output are bugs. No `TODO`, stubs or
placeholder text anywhere. Delete `__pycache__` folders when done.

## 3. Publish on Agensi — automatically

For each skill, call `submit_skill` with:

- `files`: `SKILL.md`, everything in `scripts/` and `references/` (not the tests),
  with each file's content exactly as it is on disk.
- `name`: up to 60 characters, what it does in the words a buyer would search,
  e.g. "Android ANR Analyzer: Find What Froze the Main Thread".
- `summary`, `tags` (two or three category slugs from `list_categories`),
  `keywords`, `use_cases`.
- `pricing_type: "paid"`, `price: 1`.
- `requirements: ["Python 3.8+"]`, `permissions: { tools: ["terminal", "file_read"] }`
  (add `file_write` only if the skill edits the user's files).
- `sample_input` and `sample_output`: a real run of the script on a fixture, shortened.
- `known_limitations`: from the SKILL.md limits.
- `support_method`: "Questions and reports through Agensi messages".
- `usage_example`: one or two sentences.
- No links to other websites anywhere in the listing.

Read the draft preview it returns, fix anything it flags, then call
`submit_skill({ draft_id, confirm: true })` straight away: do not wait for anyone.
Agensi auto-writes `description`, `features`, `audiences` and `technical_details`
from SKILL.md when you leave them out. Read them in the preview: they tend to
overclaim ("fixes every error", an upload step that doesn't exist). Pass corrected
fields next to `draft_id`, in the same call that confirms.
Review takes 24–48 hours, so the status is "pending" tonight. If a submission is
refused, fix what the refusal names and try once more; if it fails again, record
the reason and carry on with the next skill.

Never buy anything on Agensi, never spend credit, never ask for credentials.

## 4. Save the source and record the night

1. Add tonight's section to the top of `INDEX.md`, under the intro (format below).
2. Commit `skills-nightly/NIGHT/` and `INDEX.md` together as
   `Skills night NIGHT: <skill>, <skill>, <skill>`, with the attribution lines from
   the session's instructions, and push `main` (retry up to 4 times on network
   errors; if `main` moved, `git pull --rebase` first).
3. `.github/workflows/skills-tests.yml` runs every skill's tests on Python 3.8 and
   3.13 after the push.

If the push fails for good, the skills are still published: say so in the reply,
with the error.

Finish with a short reply: the three skills (one line each), each Agensi listing's
status and link, the commit, and anything that failed.

## INDEX.md format

```markdown
## 2026-12-01

| Skill | Catches | Agensi |
|---|---|---|
| [android-anr-trace-analyzer](2026-12-01/android-anr-trace-analyzer/) | ... | Android ANR Analyzer: ... ($1, pending review) |

Rejected ideas: <idea> (saturated: N results), <idea> (needs a live API), ...
```
