# daily-projects

A scheduled cloud agent that builds software every night.

**Now: one Agent Skill a night** (three a night until 2026-12-15). A Claude Code
scheduled task starts a cloud session at 02:23 WIB that researches what people
need on Agensi, builds one tested Agent Skill (a `SKILL.md` plus a
standard-library Python script and its tests), publishes it on Agensi at $1
automatically, and saves the source here under `skills-nightly/<date>/`. Some
weeks have a theme, listed in the playbook; 16 to 20 December 2026 is interview
simulators.

- **What the session follows:** [`skills-nightly/PLAYBOOK.md`](skills-nightly/PLAYBOOK.md)
- **Every night's skills, and the ideas it rejected:** [`skills-nightly/INDEX.md`](skills-nightly/INDEX.md)
- **Tests:** [`.github/workflows/skills-tests.yml`](.github/workflows/skills-tests.yml)
  runs every skill's tests on Python 3.8 and 3.13.

To use a skill, copy its folder into `~/.claude/skills/` (every project) or
`.claude/skills/` (one project).

**Paused: one ERP, one feature a night** (stopped at F029 Cashier shifts on
2026-11-29). The rest of this README describes that workflow; uncomment its
schedule in `erp-nightly.yml` to resume it.

**The ERP (paused).** The agent was building an ERP for
Indonesian retail and distribution SMEs in its own repository,
[`singgihsaputro/erp`](https://github.com/singgihsaputro/erp). Each night it
takes the next line of that repository's `ROADMAP.md` and works it the way a
team would:

1. the workflow opens an **issue** for the feature and a branch `night/<date>-<id>`;
2. the agent builds it there, with tests, a screen, seed data and a screenshot;
3. the workflow checks a clean `npm ci && npm run verify`, then opens a **pull
   request** that closes the issue;
4. the ERP's own CI runs on the pull request, and only when it passes is the pull
   request squash-merged as `Night <date>: <feature> (#<pr>)`.

A night whose CI fails leaves its pull request open, and the next fire that night
retries on the same issue and pull request.

- **The workflow:** [`.github/workflows/erp-nightly.yml`](.github/workflows/erp-nightly.yml)
- **What the agent is told each night:** [`.github/erp-prompt.md`](.github/erp-prompt.md)
- **The roadmap and conventions it starts from:** [`erp-seed/`](erp-seed/) — copied
  into the ERP repository on the first night. After that, edit `ROADMAP.md` and
  `CLAUDE.md` in the ERP repository itself; the agent reads them fresh every night.

**Before: a different mini project every night** (Android, iOS, web, backend and
more, in rotation). That workflow, [`nightly.yml`](.github/workflows/nightly.yml),
is paused; its schedule is commented out, and the 50 projects it built stay in
[`projects/`](projects/), each also in its own repository. Its rules are in
[PLAYBOOK.md](PLAYBOOK.md).

## Schedule

`0 16 * * *` UTC (23:00 WIB), with backups at 01:05 and 04:05 WIB because
GitHub's scheduler starts runs late or drops them. A night runs from 19:00 to
19:00 WIB; every fire inside it works out the same night and does nothing if
that night's feature has already shipped, so the backups only matter when the
first attempt was dropped or failed. A night whose every attempt fails shows up
as a failed run, and GitHub emails you about it.

To get an extra feature on a given day, run it by hand: **Actions** → *Nightly
ERP feature* → *Run workflow*, and tick *Deliver another feature*.

## Setup

Secrets (Settings → Secrets and variables → Actions):

| Secret | Required | What it does |
|---|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | one of these two | Subscription token from `claude setup-token`. No per-run billing. |
| `ANTHROPIC_API_KEY` | one of these two | API key instead. Bills per run. |
| `PUBLISH_TOKEN` | **yes** | PAT with `repo` scope. Opens the issue and pull request, pushes the branch and merges, all as you. It is never given to the agent. |
