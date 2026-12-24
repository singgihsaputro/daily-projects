select
    c.customer_id,
    c.customer_name,
    c.city_code,
    min(o.order_date) as first_order_date
from {{ ref('stg_customers') }} as c
left join {{ ref('stg_orders') }} as o on o.customer_id = c.customer_id
group by 1, 2, 3
