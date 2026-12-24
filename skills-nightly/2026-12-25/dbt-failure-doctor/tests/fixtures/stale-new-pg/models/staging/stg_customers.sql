select customer_id, full_name as customer_name, city, upper(city) as city_code
from {{ ref('raw_customers') }}
