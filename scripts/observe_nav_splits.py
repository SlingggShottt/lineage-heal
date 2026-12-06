"""Find mutual fund unit splits in AMFI's history and add them to the splits seed (LH-134).

Run `uv run python scripts/observe_nav_splits.py` after a backfill and a `dbt build` on the dev
target. It reads `gold.gld_mf_nav_daily` from the warehouse (`WAREHOUSE_PATH`, read-only) and writes
`dbt/seeds/seed_amfi_nav_splits.csv`, keeping every row already there.

A move counts as a split when the NAV before divided by the NAV after is within 5% of a power of ten
(10, 100, 1000 or their inverses), the NAV before is at most a week older, and the next published
NAV stays within 25% of the new level. A move across a longer hole in the stored history mixes in
months of returns, so it is reported and not judged. A fault in one file does not persist into the
next day's file, while a split does, and an injected unit change is an exact power of ten on one day
only. Large moves that are not a power of ten are printed for a person to look at and never written.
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

SEED = Path(__file__).resolve().parents[1] / "dbt" / "seeds" / "seed_amfi_nav_splits.csv"
FIELDS = ("scheme_code", "nav_date", "split_ratio", "source", "recorded_on")
POWERS = (
    Decimal(1000),
    Decimal(100),
    Decimal(10),
    Decimal("0.1"),
    Decimal("0.01"),
    Decimal("0.001"),
)
RATIO_TOLERANCE = Decimal("0.05")
STAY_TOLERANCE = Decimal("0.25")
# Long enough for a weekend and the longest run of holidays, short of a hole in the backfill.
MAX_GAP_DAYS = 7
# The failing limits of gld_mf_nav_daily_no_change_of_scale: anything smaller is not a scale move.
FALL_PCT, RISE_PCT = Decimal(80), Decimal(400)

QUERY = """
select
    scheme_code,
    nav_date,
    prev_nav_inr,
    nav_inr,
    days_since_prev_nav,
    lead(nav_inr) over (partition by scheme_code order by nav_date) as next_nav_inr
from gold.gld_mf_nav_daily
qualify prev_nav_inr > 0 and nav_inr > 0
    and (nav_change_pct < -{fall} or nav_change_pct > {rise})
order by nav_date, scheme_code
"""


@dataclass(frozen=True)
class Move:
    """One scale-sized NAV move and the NAV published after it."""

    scheme_code: int
    nav_date: date
    prev_nav: Decimal
    nav: Decimal
    days_since_prev: int
    next_nav: Decimal | None


@dataclass(frozen=True)
class Split:
    """An observed unit split."""

    scheme_code: int
    nav_date: date
    split_ratio: Decimal


def matching_power(ratio: Decimal) -> Decimal | None:
    """The power of ten `ratio` is within 5% of, or None."""
    for power in POWERS:
        if abs(ratio / power - 1) <= RATIO_TOLERANCE:
            return power
    return None


def classify(moves: Iterable[Move]) -> tuple[list[Split], list[Move]]:
    """Split the moves into confirmed splits and the rest, which a person should look at."""
    splits: list[Split] = []
    others: list[Move] = []
    for move in moves:
        power = matching_power(move.prev_nav / move.nav)
        stayed = (
            move.next_nav is not None
            and move.next_nav > 0
            and abs(move.next_nav / move.nav - 1) <= STAY_TOLERANCE
        )
        if power is not None and stayed and move.days_since_prev <= MAX_GAP_DAYS:
            splits.append(Split(move.scheme_code, move.nav_date, power))
        else:
            others.append(move)
    return splits, others


def merge(
    existing: Sequence[dict[str, str]], found: Iterable[Split], today: date
) -> list[dict[str, str]]:
    """The seed's rows with the new splits added, sorted by date and scheme."""
    rows = {(row["scheme_code"], row["nav_date"]): row for row in existing}
    for split in found:
        key = (str(split.scheme_code), split.nav_date.isoformat())
        rows.setdefault(
            key,
            {
                "scheme_code": key[0],
                "nav_date": key[1],
                "split_ratio": format(split.split_ratio.normalize(), "f"),
                "source": "observed",
                "recorded_on": today.isoformat(),
            },
        )
    return sorted(rows.values(), key=lambda row: (row["nav_date"], int(row["scheme_code"])))


def main() -> None:
    """Read the warehouse, report what was found and rewrite the seed."""
    warehouse = get_settings().warehouse_path
    with duckdb.connect(str(warehouse), read_only=True) as connection:
        rows = connection.execute(QUERY.format(fall=FALL_PCT, rise=RISE_PCT)).fetchall()
    moves = [
        Move(
            int(r[0]),
            r[1],
            Decimal(r[2]),
            Decimal(r[3]),
            int(r[4]),
            None if r[5] is None else Decimal(r[5]),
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
            f"not a split: scheme {move.scheme_code} on {move.nav_date}: "
            f"{move.prev_nav} -> {move.nav} over {move.days_since_prev} days, "
            f"next {move.next_nav}\n"
        )


if __name__ == "__main__":
    main()
