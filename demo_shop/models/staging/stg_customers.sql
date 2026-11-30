select
    try_cast(src.id as integer) as customer_id,
    src.first_name,
    src.last_name,
    src.email,
    cast(src.created_at as date) as created_at
from {{ ref('raw_customers') }} as src
