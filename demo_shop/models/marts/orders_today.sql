select
    order_id,
    customer_id,
    order_date,
    status,
    amount
from {{ ref('orders') }}
where order_date = cast('{{ var("as_of_date") }}' as date)
