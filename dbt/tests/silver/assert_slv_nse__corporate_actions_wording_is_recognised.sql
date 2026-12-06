{{ config(severity='warn') }}

-- Actions the parser does not recognise, among the latest three ex-dates. Only a warning: a new
-- kind of action may be legitimately "other" until someone names it, as meetings, capital
-- reductions, redemptions, schemes of arrangement and rights issues of other securities were
-- named after the backfill from January 2024 (LH-143). Judging every date would warn on every
-- build for ever over such an action; a change in NSE's wording shows up in new actions, and so
-- in the latest dates, instead.
with recent as (
    select
        *,
        dense_rank() over (order by ex_date desc) as recency
    from {{ ref('slv_nse__corporate_actions') }}
)

select
    ex_date,
    symbol,
    series,
    subject
from recent
where action_type = 'other' and recency <= 3
