---
name: dbt-failure-doctor
description: Explains why a dbt run, build, test, seed or source freshness check failed, from the target folder (run_results.json, manifest.json) or a CI log. Finds the few real causes behind a long list of ERROR, FAIL and SKIP lines, the line in your model instead of the compiled SQL, and the models and dashboards that wait for the fix. Covers "column does not exist", misleading errors after a new column in an incremental model, parents that were not rebuilt, duplicate merge keys, bad casts, failed unique, not_null, accepted_values and relationships tests, contracts, unit tests, ref() and source() not found, YAML and Jinja errors, missing env vars, vars, packages and profiles, login and permission errors, and selections that match nothing but exit 0. Gives the right rerun command and says when dbt retry will not help. Use when dbt prints "Completed with 1 error", "Encountered an error", "Database Error in model" or "FAIL", or a dbt job in CI or Airflow is red.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# dbt Failure Doctor

`scripts/dbt_doctor.py` reads the files dbt leaves behind and reports each cause with its place, fix and rerun command.
Python 3.8+, standard library only. It does not run dbt, does not connect to the warehouse and changes nothing.

## What to collect

| Item | How to get it |
|---|---|
| The dbt project folder after the failed run (best) | it holds `target/run_results.json`, `target/manifest.json` and `logs/dbt.log` |
| Or the CI log | the whole log of the dbt step, from "Running with dbt=" to "Done." |

Do this before any other dbt command. The next one overwrites `run_results.json`. In dbt Cloud, download both JSON files from
the Artifacts tab of the run and put them in one folder.

## Steps

1. Run the script on the project folder:
   ```bash
   python3 scripts/dbt_doctor.py PROJECT_DIR
   python3 scripts/dbt_doctor.py ci.log --project PROJECT_DIR   # when there is only a log
   ```
   A `target` folder, `run_results.json`, `logs/dbt.log`, a `.gz` log and `-` for stdin work too. `--json` prints JSON.
   Exit codes: `0` nothing failed, `1` problems found or nothing ran, `2` input not recognised.
2. Read the **Verdict** and any note under it. A note says when `run_results.json` belongs to an earlier run.
3. Work through **What to fix** from the top. The first cause blocks the most models. Skipped models need no work of their own.
4. Open the file and line under **Where**. Read the whole model and its parents before you edit. `references/fixes.md` has the
   code for incremental models, tests, Jinja, casts, grants and CI.
5. For a failed test, look at the rows first (`dbt show -s TEST_NAME --limit 20`, dbt 1.5+; ask the user when you may not query
   the warehouse). Then decide whether the data, the model or the test is wrong. Tell the user which one and why.
6. Follow **After the fix**. Ask the user before a command that writes to production, and always before `--full-refresh`.
7. Verify: `dbt parse` for a parse error, otherwise the printed `dbt run` or `dbt build` command. Run the script again.

## What to output

The verdict in one sentence, then per cause: file and line, dbt's message, and the exact edit. Then the dashboards that show
old data, and the rerun command. Say when a cause is a guess: a closest name is only a similar name.

Do not make a build green by setting `severity: warn`, deleting a test, or adding `distinct` or `coalesce` without knowing why
the rows are there.

## Limits

- Tested on real output of dbt Core 1.5 and 1.12 with Postgres and DuckDB. Messages of Snowflake, BigQuery, Databricks and
  Redshift are matched by their known wording. An unknown message is shown as it is.
- It does not read the console log of dbt v2 (Fusion). The JSON artifacts of v2 are not tested.
- Column lists come from reading the SQL text. Macros that write columns and `select *` from sources stay unknown, and then the
  report gives no closest name.
- Line numbers are given only when the compiled line can be traced to one place in the file.
- It cannot see the data. The number in a failed test comes from dbt.
- Without `manifest.json` or `--project` the report has no closest names and no list of blocked models.
- Error messages can contain values from your data. Passwords in URLs and `password=` are masked by pattern; read the report before
  you share it.
