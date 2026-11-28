-- Every order status is kept, including returned. A filter here drops rows the
-- singular test assert_no_orders_dropped is there to catch.
select
    try_cast(src.id as integer) as order_id,
    try_cast(src.customer_id as integer) as customer_id,
    cast(src.order_date as date) as order_date,
    src.status,
    cast(src.amount_cents as integer) as amount_cents
from {{ ref('raw_orders') }} as src
