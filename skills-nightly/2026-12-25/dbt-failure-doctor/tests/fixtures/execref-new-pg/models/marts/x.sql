{% if execute %}{% set t = ref("stg_orders") %}{% endif %}
select * from {{ t }}