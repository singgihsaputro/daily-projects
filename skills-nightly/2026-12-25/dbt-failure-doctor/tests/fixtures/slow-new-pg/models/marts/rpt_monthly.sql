select date_trunc('month', order_date) as month, sum(paid_total) as paid
from {{ ref('rpt_outlet_daily') }} group by 1
