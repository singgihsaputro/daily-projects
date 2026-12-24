select customer_id, customer_name from {{ ref('dim_customers') }} where first_order_date < current_date
