select order_id/0 as x, datediff_days(order_date, current_date) as d from {{ ref("stg_orders") }}
