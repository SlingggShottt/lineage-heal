-- depends_on: {{ ref('seed_calendar_nse') }}
-- depends_on: {{ ref('seed_calendar_fbil') }}
-- The volume and distribution monitors on this model classify dates by the NSE calendar and
-- leave out the bank holidays FBIL's calendar lists on trading days (LH-143). dbt
-- makes a test hold back the models downstream of it only when they descend from every parent
-- of the test, so the seeds must be parents of this model too, or a failed monitor would stop
-- nothing.

with

-- One version of each day's report: the latest to arrive.
latest as (
    select * from {{ latest_version_rows(ref('brz_amfi__navall'), 'amfi', 'navall') }}
),

-- Plan and option are published as free text in many spellings. Only the unambiguous ones are
-- mapped; anything else stays null rather than being guessed from the scheme name.
conformed as (
    select
        scheme_code,
        nav_date,
        nav_inr,
        scheme_name,
        case
            when lower(plan_name) like 'direct%' then 'direct'
            when lower(plan_name) like 'regular%' then 'regular'
        end as plan,
        case
            when lower(option_name) like '%growth%' or lower(option_name) like '%cumulative%'
                then 'growth'
            when lower(option_name) like '%idcw%'
                or lower(option_name) like '%dividend%'
                or lower(option_name) like '%income distribution%'
                or lower(option_name) like '%payout%'
                or lower(option_name) like '%reinvestment%'
                then 'idcw'
            when lower(option_name) like '%bonus%' then 'bonus'
        end as option_type,
        isin_div_payout_or_growth,
        isin_div_reinvestment,
        _file_version,
        _source_file,
    from latest
    -- A scheme AMFI says has no NAV that day gets no row, as if it were absent from the report.
    where not nav_not_available
)

select * from conformed
