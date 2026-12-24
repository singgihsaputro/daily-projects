{{ config(materialized="incremental", unique_key="order_id", on_schema_change="append_new_columns") }}

select order_id, status, outlet_code{% if var("extra", false) %}, order_date{% endif %}

from {{ ref("stg_orders") }}
{% if is_incremental() and var("extra", false) %}
where order_date > (select max(t.order_date) from {{ this }} as t)
{% endif %}
