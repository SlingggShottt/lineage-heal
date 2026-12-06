"""Find unit splits in NSE's price history and add them to the price splits seed (LH-138).

Run `uv run python scripts/observe_price_splits.py` after a backfill and a `dbt build` on the dev
target. It reads `gold.gld_equity_daily_prices` from the warehouse (`WAREHOUSE_PATH`, read-only)
and writes `dbt/seeds/seed_nse_price_splits.csv`, keeping every row already there.

A move counts as a split when it is as large as the scale check's limits (a fall beyond 80% or a
rise beyond 400%), no corporate action is listed for the instrument that day, the instrument
traded on the previous trading date (the move is measured against its own close, as the check
does), and its close on the next trading date stays within 25% of the new level. NSE lists no
corporate actions for ETFs or SME stocks, whose splits are what this finds; SME splits are not
always a power of ten, so the ratio is recorded as observed. A move that did not hold, or whose
instrument did not trade the next day, is printed for a person to look at and never written.
"""

from __future__ import annotations

import csv
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import duckdb

from lineageheal.core.settings import get_settings

SEED = Path(__file__).resolve().parents[1] / "dbt" / "seeds" / "seed_nse_price_splits.csv"
FIELDS = ("symbol", "series", "price_date", "split_ratio", "source", "recorded_on")
STAY_TOLERANCE = Decimal("0.25")
# The failing limits of gld_equity_daily_prices_no_change_of_scale.
FALL_PCT, RISE_PCT = Decimal(80), Decimal(400)

QUERY = """
with dated as (
    select *, dense_rank() over (order by price_date) as day_number
    from gold.gld_equity_daily_prices
),
measured as (
    select
        symbol,
        series,
        price_date,
        has_corporate_action,
        close_price_inr,
        day_number,
        lag(close_price_inr) over instrument as prev_close,
        lag(day_number) over instrument as prev_day_number,
        lead(close_price_inr) over instrument as next_close,
        lead(day_number) over instrument as next_day_number
    from dated
    window instrument as (partition by symbol, series order by price_date)
)
select symbol, series, price_date, prev_close, close_price_inr,
    case when next_day_number = day_number + 1 then next_close end as next_close
from measured
where prev_day_number = day_number - 1
    and prev_close > 0
    and close_price_inr > 0
    and not has_corporate_action
    and (
        close_price_inr / prev_close < 1 - {fall} / 100
        or close_price_inr / prev_close > 1 + {rise} / 100
    )
order by price_date, symbol, series
"""


@dataclass(frozen=True)
class Move:
    """One scale-sized price move and the instrument's close on the next trading date."""

    symbol: str
    series: str
    price_date: date
    prev_close: Decimal
    close: Decimal
    next_close: Decimal | None


@dataclass(frozen=True)
class Split:
    """An observed unit split."""

    symbol: str
    series: str
    price_date: date
    split_ratio: Decimal


def classify(moves: Iterable[Move]) -> tuple[list[Split], list[Move]]:
    """Split the moves into confirmed splits and the rest, which a person should look at."""
    splits: list[Split] = []
    others: list[Move] = []
    for move in moves:
        held = (
            move.next_close is not None and abs(move.next_close / move.close - 1) <= STAY_TOLERANCE
        )
        if held:
            ratio = (move.prev_close / move.close).quantize(Decimal("0.0001"))
            splits.append(Split(move.symbol, move.series, move.price_date, ratio))
        else:
            others.append(move)
    return splits, others


def merge(
    existing: Sequence[dict[str, str]], found: Iterable[Split], today: date
) -> list[dict[str, str]]:
    """The seed's rows with the new splits added, sorted by date, symbol and series."""
    rows = {(row["symbol"], row["series"], row["price_date"]): row for row in existing}
    for split in found:
        key = (split.symbol, split.series, split.price_date.isoformat())
        rows.setdefault(
            key,
            {
                "symbol": split.symbol,
                "series": split.series,
                "price_date": key[2],
                "split_ratio": format(split.split_ratio.normalize(), "f"),
                "source": "observed",
                "recorded_on": today.isoformat(),
            },
        )
    return sorted(rows.values(), key=lambda row: (row["price_date"], row["symbol"], row["series"]))


def main() -> None:
    """Read the warehouse, report what was found and rewrite the seed."""
    warehouse = get_settings().warehouse_path
    with duckdb.connect(str(warehouse), read_only=True) as connection:
        rows = connection.execute(QUERY.format(fall=FALL_PCT, rise=RISE_PCT)).fetchall()
    moves = [
        Move(
            r[0], r[1], r[2], Decimal(r[3]), Decimal(r[4]), None if r[5] is None else Decimal(r[5])
        )
        for r in rows
    ]
    splits, others = classify(moves)
    with SEED.open(newline="", encoding="utf-8") as handle:
        existing = list(csv.DictReader(handle))
    merged = merge(existing, splits, datetime.now(UTC).date())
    with SEED.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(merged)
    sys.stdout.write(f"{len(splits)} splits found, {len(merged)} rows in {SEED.name}\n")
    for move in others:
        sys.stdout.write(
            f"not a split: {move.symbol} {move.series} on {move.price_date}: "
            f"{move.prev_close} -> {move.close}, next {move.next_close}\n"
        )


if __name__ == "__main__":
    main()
