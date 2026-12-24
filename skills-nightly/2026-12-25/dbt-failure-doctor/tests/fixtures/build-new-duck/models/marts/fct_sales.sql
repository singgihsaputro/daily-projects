{% set statuses = ['paid', 'refunded'] %}

with orders as (

    select * from {{ ref('stg_orders') }}

)

select
    order_date,
    outlet_code,
    {% for s in statuses %}
    sum(case when status = '{{ s }}' then cast(total_text as numeric) end) as {{ s }}_total,
    {% endfor %}
    count(*) as order_count
from orders
group by 1, 2
