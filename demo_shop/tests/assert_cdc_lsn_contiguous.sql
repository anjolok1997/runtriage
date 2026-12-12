-- The change feed's LSNs run from min to max with no holes.
select
    lo,
    hi,
    n
from (
    select
        min(lsn) as lo,
        max(lsn) as hi,
        count(distinct lsn) as n
    from {{ ref('raw_cdc_orders') }}
) bounds
where hi - lo + 1 != n
