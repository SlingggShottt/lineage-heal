{#
    Fails for each recent price whose daily move is larger than a threshold although no
    corporate action explains it. For gld_equity_daily_prices, whose ex-date prices are put on
    the new share count by `action_factor`, so only unexplained moves remain.

    Two uses, because the certainty differs. A fall of more than 80% or a rise of more than
    400% with no corporate action is a change of scale (prices a hundred times too large or
    small): fail the build. A move beyond 25% in the main EQ series is beyond the widest
    price band the exchange allows, so it is probably real but deserves a look (a new listing,
    a stock back from suspension, an event the data does not model): warn.

    A move is measured against the instrument's own close in the same series on the previous
    trading date in the data, not NSE's previous close: NSE's is the last close it knows,
    which for a block deal, a relisting or a resumed stock can be years old or a placeholder
    (LH-138). An instrument that did not trade on the previous date is not judged.

    The rows are judged only for the latest `detection_days` dates in the data, so an old
    odd day cannot block the build for ever, and the clock is never read. Any corporate
    action on the date explains a move, because rights issues, demergers and buy-backs also
    move prices and are not adjusted for. `splits`, if given, is a relation of observed splits
    that NSE's corporate actions do not list (symbol, series, price_date, split_ratio): a
    listed instrument and date is excused while its previous close divided by its close is
    within 20% of split_ratio.

    Arguments: the largest normal rise and fall in percent (both positive numbers), how many
    of the latest dates to judge (default 3), optionally the one series to look at, and
    optionally the splits relation.
#}
{% test unexplained_price_move(model, rise_pct, fall_pct, detection_days=3, series=none, splits=none) %}

with dated as (
    select
        *,
        dense_rank() over (order by price_date desc) as recency
    from {{ model }}
    {% if series is not none %}
    where series = '{{ series }}'
    {% endif %}
),

measured as (
    select
        *,
        lag(close_price_inr) over instrument as own_prev_close_inr,
        lag(recency) over instrument as prev_recency
    from dated
    window instrument as (partition by symbol, series order by price_date)
),

recent as (
    select
        *,
        ((close_price_inr * action_factor / own_prev_close_inr - 1) * 100)::decimal(18, 4)
            as own_return_pct
    from measured
    where
        recency <= {{ detection_days }}
        and prev_recency = recency + 1
        and own_prev_close_inr > 0
)

select
    price_date,
    symbol,
    series,
    own_prev_close_inr,
    close_price_inr,
    action_factor,
    own_return_pct
from recent
where
    not has_corporate_action
    and (own_return_pct > {{ rise_pct }} or own_return_pct < -{{ fall_pct }})
    {%- if splits is not none %}
    and not exists (
        select 1
        from {{ splits }} as splits
        where splits.symbol = recent.symbol
            and splits.series = recent.series
            and splits.price_date = recent.price_date
            and recent.own_prev_close_inr / nullif(recent.close_price_inr, 0)
                between splits.split_ratio * 0.8 and splits.split_ratio * 1.2
    )
    {%- endif %}

{% endtest %}
