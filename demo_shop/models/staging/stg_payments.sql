select
    try_cast(src.id as integer) as payment_id,
    try_cast(src.order_id as integer) as order_id,
    src.payment_method,
    cast(src.amount_cents as integer) / 100.0 as amount
from {{ ref('raw_payments') }} as src
