{#
    Dates whose value of a metric is far from what recent dates had.

    The base of the volume and distribution monitors (FR-WH-05). It is built for data that
    follows a publishing calendar, which is why it is not a plain z-score over the last N days:

    - Only dates that exist are compared. A holiday has no row, so it is a gap, not a zero that
      would stretch the spread and blind the monitor.
    - There are two patterns, each with its own baseline. By default they are weekdays and
      weekends: AMFI publishes about 8,700 schemes on a weekday and about 700 on a weekend,
      and both are normal.
    - A date is judged only if its own pattern has enough history, and is then compared with
      every pattern that has enough, being anomalous only if it is far from all of them. The
      other pattern can excuse a date but never condemn one. This matters on a market holiday
      that falls on a weekday: AMFI then publishes a weekend-sized report (714 schemes on
      Dussehra 2026, 92% below a weekday), which looks like a weekend rather than like a
      weekday. Matching either pattern accepts it, while a half-empty file matches neither and
      is still caught. The cost is that a weekday report truncated to weekend size is accepted
      too.
    - With a calendar seed (calendar_seed, the NSE calendar) the patterns are regular business
      days and everything else: weekends, holidays and special sessions. A date is then judged
      only against its own pattern, so nothing excuses a date any more. A holiday report is
      compared with weekend-sized ones, and a weekday report truncated to weekend size is
      compared with business days and caught (D-34 closed). A special session has too few
      predecessors to be judged, which is right for a session of an hour.
    - With a bank calendar seed as well (bank_seed, FBIL's, for AMFI) some dates are left out
      altogether, neither judged nor used as history, because AMFI's report has more than two
      sizes (LH-143). A bank holiday on a trading day gives about 60% of a full report (4,246
      to 5,761 schemes from 2024 to 2026), and a Diwali Muhurat day, which the NSE seed does not
      mark because a file is published, a weekend-sized one. A weekend or holiday that ends a
      month gives 1,650 to 2,200 against about 700, and 31 March
      a full report whatever the day, because schemes declare an NAV for the end of a month and
      of the financial year. So a weekday that only one calendar marks, and a non-business day
      that ends a month, are left out. The cost is that a fault on such a day is not seen by
      the monitors, about 10 days a year.
    - Each baseline is the median of the `lookback` previous dates of that pattern, so one bad
      day in the history barely moves it.
    - Only the latest `detection_days` dates in the data are judged, not the dates around a
      wall-clock "now". The same data gives the same answer today, in CI and in a benchmark
      replay of a past date.
    - Until `min_history` earlier dates of a pattern exist, that pattern is not used: a monitor
      with too little history says nothing rather than guess.

    Arguments: a query returning metric_date and metric_value; how many earlier dates form a
    baseline; how many are needed before one is used; the largest relative distance from a
    baseline that is normal (0.25 means plus or minus 25%); and how many of the latest dates
    to judge; and optionally the calendar seed relation and, with it, the bank calendar seed. Returns one row per date judged to be
    anomalous, with the nearest baseline.
#}
{% macro metric_anomalies(
    metrics, lookback, min_history, tolerance, detection_days, calendar_seed=none, bank_seed=none
) -%}
with metrics as (
    select
        metrics.metric_date,
        metrics.metric_value::double as metric_value,
        {% if calendar_seed is none -%}
        isodow(metrics.metric_date) >= 6
        {%- else -%}
        -- Any row in the seed is an exception to a plain business day: a holiday or a session
        -- on a day that is usually closed.
        isodow(metrics.metric_date) >= 6 or exceptions.calendar_date is not null
        {%- endif %} as is_other
    from ({{ metrics }}) as metrics
    {% if calendar_seed is not none -%}
    left join {{ calendar_seed }} as exceptions on exceptions.calendar_date = metrics.metric_date
    {%- endif %}
    {%- if bank_seed is not none %}
    left join {{ bank_seed }} as bank_closures on bank_closures.calendar_date = metrics.metric_date
    where not (
        (
            isodow(metrics.metric_date) < 6
            and (exceptions.calendar_date is null) <> (bank_closures.calendar_date is null)
        )
        or (
            metrics.metric_date = last_day(metrics.metric_date)
            and (isodow(metrics.metric_date) >= 6 or exceptions.calendar_date is not null)
        )
    )
    {%- endif %}
),

-- How many dates of each pattern came before each date, and how recent the date is.
positions as (
    select
        metric_date,
        metric_value,
        is_other,
        row_number() over (order by metric_date desc) as recency,
        count(*) filter (where not is_other) over earlier as regular_before,
        count(*) filter (where is_other) over earlier as other_before
    from metrics
    window earlier as (order by metric_date rows between unbounded preceding and 1 preceding)
),

-- Each date's place among the dates of its own pattern.
numbered as (
    select
        metric_value,
        is_other,
        row_number() over (partition by is_other order by metric_date) as place
    from metrics
),

-- For every date and pattern: the median of that pattern's `lookback` dates just before it.
baselines as (
    select
        positions.metric_date,
        numbered.is_other as baseline_is_other,
        median(numbered.metric_value) as expected_value,
        count(*) as history_size
    from positions
    inner join numbered
        on (
            not numbered.is_other
            and numbered.place between positions.regular_before - {{ lookback }} + 1
                and positions.regular_before
        )
        or (
            numbered.is_other
            and numbered.place between positions.other_before - {{ lookback }} + 1
                and positions.other_before
        )
    group by positions.metric_date, numbered.is_other
    having count(*) >= {{ min_history }}
),

-- A date is as close to normal as its closest baseline says. It is only judged at all if the
-- baseline of its own pattern exists (has_own); the other pattern may then excuse it.
nearest as (
    select
        positions.metric_date,
        positions.metric_value,
        positions.recency,
        baselines.expected_value,
        baselines.history_size,
        bool_or(baselines.baseline_is_other = positions.is_other) over (
            partition by positions.metric_date
        ) as has_own,
        positions.metric_value / nullif(baselines.expected_value, 0) - 1 as relative_deviation,
        row_number() over (
            partition by positions.metric_date
            order by abs(positions.metric_value / nullif(baselines.expected_value, 0) - 1) nulls last
        ) as closeness
    from positions
    inner join baselines
        on baselines.metric_date = positions.metric_date
        {% if calendar_seed is not none -%}
        and baselines.baseline_is_other = positions.is_other
        {%- endif %}
)

select
    metric_date,
    metric_value,
    expected_value,
    history_size,
    relative_deviation
from nearest
where
    closeness = 1
    and has_own
    and recency <= {{ detection_days }}
    and abs(relative_deviation) > {{ tolerance }}
{%- endmacro %}
