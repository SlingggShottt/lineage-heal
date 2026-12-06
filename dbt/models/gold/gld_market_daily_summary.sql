with

-- Totals cover every series the exchange publishes. Breadth and the median return use the EQ
-- series only (the ordinary rolling-settlement equities), because the other series are
-- thinly traded or restricted and would swamp the picture of how the market moved.
-- Returns come from the adjusted prices, so a split day is not counted as a crash. An
-- instrument with no previous close has no return and falls in none of the three buckets.
equity as (
    select
        price_date as summary_date,
        count(*) as equity_instruments,
        sum(volume)::bigint as equity_volume,
        sum(turnover_inr)::decimal(24, 2) as equity_turnover_inr,
        count(*) filter (where series = 'EQ' and daily_return_pct > 0) as eq_advancers,
        count(*) filter (where series = 'EQ' and daily_return_pct < 0) as eq_decliners,
        count(*) filter (where series = 'EQ' and daily_return_pct = 0) as eq_unchanged,
        (median(daily_return_pct) filter (where series = 'EQ'))::decimal(18, 4)
            as eq_median_return_pct
    from {{ ref('gld_equity_daily_prices') }}
    group by price_date
),

funds as (
    select
        nav_date as summary_date,
        count(*) as nav_schemes_published,
        median(nav_change_pct)::decimal(18, 4) as nav_median_change_pct
    from {{ ref('gld_mf_nav_daily') }}
    group by nav_date
),

usd as (
    select rate_date as summary_date, rate_inr as usd_inr_rate
    from {{ ref('gld_fx_reference_rates') }}
    where currency = 'USD'
),

-- What each feed's calendar expects on a date. A feed the calendar does not judge on that date
-- (before its first stored file) has no row, so the filtered aggregate is null: unknown, which
-- is not the same as "not expected".
expected as (
    select
        calendar_date as summary_date,
        bool_or(file_expected) filter (where source = 'nse' and dataset = 'cm_bhavcopy')
            as equity_expected,
        bool_or(file_expected) filter (where source = 'amfi' and dataset = 'navall')
            as nav_expected,
        bool_or(file_expected) filter (where source = 'fbil' and dataset = 'reference_rates')
            as fx_expected
    from {{ ref('slv_meta__calendar') }}
    group by calendar_date
),

-- Every date a feed was expected or delivered, so a day on which every expected file is missing
-- still has a row that says so, instead of silently not existing (D-108).
dates as (
    select summary_date from expected where equity_expected or nav_expected or fx_expected
    union
    select summary_date from equity
    union
    select summary_date from funds
    union
    select summary_date from usd
)

-- A date without a feed keeps its row, with that feed's figures null rather than zero: zero
-- would claim that nothing traded. The presence flags say which feeds arrived, and the expected
-- and missing flags say whether an absence is a weekend or holiday or a missing file.
select
    dates.summary_date,
    equity.summary_date is not null as has_equity_data,
    funds.summary_date is not null as has_nav_data,
    equity.equity_instruments,
    equity.equity_volume,
    equity.equity_turnover_inr,
    equity.eq_advancers,
    equity.eq_decliners,
    equity.eq_unchanged,
    equity.eq_median_return_pct,
    funds.nav_schemes_published,
    funds.nav_median_change_pct,
    usd.summary_date is not null as has_fx_data,
    usd.usd_inr_rate,
    expected.equity_expected,
    expected.nav_expected,
    expected.fx_expected,
    expected.equity_expected and equity.summary_date is null as equity_missing,
    expected.nav_expected and funds.summary_date is null as nav_missing,
    expected.fx_expected and usd.summary_date is null as fx_missing
from dates
left join equity on dates.summary_date = equity.summary_date
left join funds on dates.summary_date = funds.summary_date
left join usd on dates.summary_date = usd.summary_date
left join expected on dates.summary_date = expected.summary_date
