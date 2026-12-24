select order_id
     , status
from {{ ref("stg_orders") }}
where status = 'paid'
group by order_id,
