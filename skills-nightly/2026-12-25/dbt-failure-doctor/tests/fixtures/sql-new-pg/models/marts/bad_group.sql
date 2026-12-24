select outlet_code, count(*) as n from {{ ref("stg_orders") }}
