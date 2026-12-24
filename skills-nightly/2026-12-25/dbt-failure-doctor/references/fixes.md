# Fixes for common dbt failures

Replace names in capitals. The SQL is written for Postgres; the notes name the other warehouses.

## Incremental models

### A new column that the filter uses

```sql
{{ config(materialized='incremental', unique_key='order_id', on_schema_change='append_new_columns') }}

select order_id, status, updated_at        -- updated_at is new
from {{ ref('stg_orders') }}
{% if is_incremental() %}
where updated_at > (select max(updated_at) from {{ this }})
{% endif %}
```

`{{ this }}` has no `updated_at` yet, so the filter fails. dbt adds columns only after the new rows are selected, so
`on_schema_change` does not help. There are two ways out:

- `dbt run -s MODEL --full-refresh`, when the source still holds the whole history.
- Add the column by hand, then fill it from the source, then run normally:
  ```sql
  alter table SCHEMA.MODEL add column updated_at timestamp;
  update SCHEMA.MODEL m set updated_at = s.updated_at from SCHEMA.STG_ORDERS s where s.order_id = m.order_id;
  ```

Always write an alias: `select max(t.updated_at) from {{ this }} as t`. Without it, databases look for the column in the
outer query and complain about "aggregate functions in WHERE".

A new column that no filter uses does not fail. With the default `on_schema_change='ignore'` it is left out without an
error, so the column never appears.

### Duplicate keys in a merge

```sql
with ranked as (
    select *, row_number() over (partition by order_id order by updated_at desc) as rn
    from {{ ref('stg_orders') }}
)
select order_id, status, updated_at from ranked where rn = 1
```

BigQuery, Snowflake, Databricks and DuckDB also take `qualify row_number() over (...) = 1`.
NULL keys never match, so they are inserted again on each run. Add `not_null` next to `unique`.

## Tests

| Goal | YAML |
|---|---|
| Report, but do not stop the build | `config: {severity: warn}` |
| Allow a few, stop on many | `config: {severity: error, warn_if: ">0", error_if: ">50"}` |
| Test only recent rows | `config: {where: "order_date >= current_date - 7"}` |
| Keep the failing rows in a table | `config: {store_failures: true}` |

From dbt 1.10.5 on, arguments such as `values:`, `to:` and `field:` belong under `arguments:`. The old place still works, with a warning.

What the number in "Got N results" counts:

| Test | One result is |
|---|---|
| `unique` | one value that repeats, however often |
| `not_null` | one row |
| `accepted_values` | one distinct value, not one row |
| `relationships` | one child row without a parent |
| singular test | one row of its query |

`dbt build` tests a model after it replaced the table. The bad rows are already in that model; only the models after it are
protected.

## Jinja

Query results during parsing:

```sql
{% set codes = [] %}
{% if execute %}
  {% set codes = run_query("select distinct code from " ~ ref('outlets')).columns[0].values() %}
{% endif %}
```

A list of columns without a trailing comma:

```sql
select
    order_date,
    {% for s in ['paid', 'refunded'] %}
    sum(case when status = '{{ s }}' then total end) as {{ s }}_total{% if not loop.last %},{% endif %}
    {% endfor %}
from {{ ref('stg_orders') }}
group by 1
```

## Casts

| Warehouse | A cast that gives NULL instead of an error |
|---|---|
| BigQuery | `safe_cast(x as numeric)` |
| Snowflake, Databricks, DuckDB | `try_cast(x as decimal(18, 2))` |
| Redshift, Postgres | `case when x ~ '^-?[0-9]+([.][0-9]+)?$' then x::numeric end` |

Count what is lost: `select count(*) from T where x is not null and SAFE_CAST_OF_X is null`.

## Grants (Postgres and Redshift)

```sql
grant usage on schema RAW to DBT_ROLE;
grant select on all tables in schema RAW to DBT_ROLE;
alter default privileges for role LOADER_ROLE in schema RAW grant select on tables to DBT_ROLE;
```

The last line covers tables that the loader creates later. A database owner has to run these.

## CI jobs

- `dbt deps` comes first in each job.
- One schema per pull request, so parallel jobs do not replace each other's tables:
  `schema: "{{ env_var('DBT_SCHEMA', 'dbt_ci') }}"`.
- Save `target/` and `logs/` as job artifacts also when the job fails. Every later dbt command overwrites
  `target/run_results.json`.
- `dbt build -s state:modified+ --defer --state PROD_ARTIFACTS` builds only what changed and reads the rest from production.
- A selection without matches exits with 0. Check it: `test -n "$(dbt ls -q -s SELECTION)"`.
