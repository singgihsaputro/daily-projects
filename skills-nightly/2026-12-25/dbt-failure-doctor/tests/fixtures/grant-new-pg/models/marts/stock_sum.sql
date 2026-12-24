select a, sum(b) as b from {{ source("gudang","stok") }} group by a
