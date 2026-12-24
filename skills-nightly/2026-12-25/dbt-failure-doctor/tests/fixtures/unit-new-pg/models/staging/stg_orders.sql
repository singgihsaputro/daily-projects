{{ config(materialized='view') }}

select
    order_id,
    outlet_code,
    customer_id,
    cast(ordered_at as date) as order_date,
    status,
    total as total_text, status = 'paid' as is_paid
from {{ ref('raw_orders') }}
