{{ config(materialized="incremental", unique_key="order_id") }}
select order_id, status, outlet_code {% if var("extra", false) %}, order_date{% endif %}
from {{ ref("stg_orders") }}
{% if is_incremental() %} where {% if var("extra", false) %}order_date >= (select max(order_date) from {{ this }}){% else %}1=1{% endif %}{% endif %}
