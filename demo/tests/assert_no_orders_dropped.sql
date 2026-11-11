-- stg_orders must keep every order from raw_orders. Returns a row if any are missing.
select
    (select count(*) from {{ ref('raw_orders') }}) as raw_count,
    (select count(*) from {{ ref('stg_orders') }}) as staged_count
where (select count(*) from {{ ref('raw_orders') }})
   != (select count(*) from {{ ref('stg_orders') }})
