select customer_id, full_name as customer_name, city
from {{ ref('raw_customers') }}
