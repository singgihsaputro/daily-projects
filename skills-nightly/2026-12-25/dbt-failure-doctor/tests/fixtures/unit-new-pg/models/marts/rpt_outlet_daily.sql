select outlet_code, order_date, paid_total from {{ ref('fct_sales') }}
