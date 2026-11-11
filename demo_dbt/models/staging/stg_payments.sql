select
    id as payment_id,
    order_id,
    payment_method,
    cast(amount as integer) / 100.0 as amount
from {{ ref('raw_payments') }}
