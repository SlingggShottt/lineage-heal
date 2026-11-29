{#
    Fails for each recent exchange rate that moved by more than a threshold since the currency's
    previous published rate. A reference rate moves slowly: over the 701 days FBIL published
    from 1 January 2024 to 27 November 2026, one step moved USD, GBP or EUR by 2.1% at most, and
    only the yen went past 3%, twice (4.8% on 5 August 2024 was the largest). A change far beyond
    that is a fault of unit or column: the yen quoted per 1 instead of per 100 reads as a 99%
    fall. The same two uses as unexplained_price_move: wide limits that fail the build, and
    narrower ones that warn.

    For slv_fbil__reference_rates. It finds each previous rate itself instead of reading the
    change in gld_fx_reference_rates, because a failure on the silver table stops dbt from
    building gold on the bad rate.

    The previous rate is the currency's last published one, however old. Genuine movement stayed
    within 16% between any two dates up to three months apart, but reached 23% over a year, so a
    hole that long in the stored days could fail wide limits on good data. A currency's first
    date has nothing to be compared with. As in the other move checks, only the latest
    `detection_days` dates are judged and the clock is never read.

    Arguments: the largest normal rise and fall in percent (both positive numbers), and how
    many of the latest dates to judge (default 3).
#}
{% test implausible_fx_move(model, rise_pct, fall_pct, detection_days=3) %}

with history as (
    select
        rate_date,
        currency,
        rate_inr,
        lag(rate_date) over currency_history as prev_rate_date,
        lag(rate_inr) over currency_history as prev_rate_inr,
        dense_rank() over (order by rate_date desc) as recency
    from {{ model }}
    window currency_history as (partition by currency order by rate_date)
),

moves as (
    select
        *,
        (rate_inr / nullif(prev_rate_inr, 0) - 1) * 100 as change_pct
    from history
)

select
    rate_date,
    currency,
    prev_rate_date,
    prev_rate_inr,
    rate_inr,
    change_pct
from moves
where
    recency <= {{ detection_days }}
    and (change_pct > {{ rise_pct }} or change_pct < -{{ fall_pct }})

{% endtest %}
