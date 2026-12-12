-- Latest change per order. Deletes drop out. Duplicate LSNs and holes in the
-- LSN sequence are caught by tests on raw_cdc_orders, not by this dedupe.
select
    lsn,
    op,
    cast(emitted_at as timestamp) as emitted_at,
    order_id,
    customer_id,
    status,
    amount_cents
from (
    select
        *,
        row_number() over (partition by order_id order by lsn desc) as _rn
    from {{ ref('raw_cdc_orders') }}
) ranked
where _rn = 1 and op != 'D'
