{{ config(materialized="table") }} select order_id, 100/(order_id-1001) as x from {{ ref("stg_orders") }}
