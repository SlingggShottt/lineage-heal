"""LH-138: only a scale-sized price move that holds the next trading day is recorded as a split."""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture(scope="module")
def script() -> ModuleType:
    """The script, loaded from `scripts/`, which is not a package."""
    path = Path(__file__).parents[2] / "scripts" / "observe_price_splits.py"
    spec = importlib.util.spec_from_file_location("observe_price_splits", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while it executes
    spec.loader.exec_module(module)
    return module


DAY = date(2024, 2, 2)


def move(script: ModuleType, prev: str, close: str, after: str | None) -> object:
    return script.Move(
        "HDFCSENSEX",
        "EQ",
        DAY,
        Decimal(prev),
        Decimal(close),
        None if after is None else Decimal(after),
    )


def test_a_tenfold_fall_that_holds_is_a_split_with_its_observed_ratio(script: ModuleType) -> None:
    splits, others = script.classify([move(script, "790.01", "78.90", "79.40")])

    assert splits == [script.Split("HDFCSENSEX", "EQ", DAY, Decimal("10.0128"))]
    assert others == []


def test_an_sme_split_need_not_be_a_power_of_ten(script: ModuleType) -> None:
    """JSLL fell from 2,250.95 to 429.90 on 12 June 2025, a split of about five."""
    splits, _ = script.classify([move(script, "2250.95", "429.90", "431.00")])

    assert [s.split_ratio for s in splits] == [Decimal("5.2360")]


@pytest.mark.parametrize(
    ("after", "why"),
    [
        ("789.00", "the next day is back at the old level: a fault"),
        (None, "it did not trade the next trading day, so the move cannot be confirmed"),
    ],
)
def test_a_move_that_does_not_hold_is_left_for_a_person(
    script: ModuleType, after: str | None, why: str
) -> None:
    splits, others = script.classify([move(script, "790.01", "78.90", after)])

    assert splits == [], why
    assert len(others) == 1


def test_merging_keeps_existing_rows_and_sorts(script: ModuleType) -> None:
    existing = [
        {
            "symbol": "ZETF",
            "series": "EQ",
            "price_date": "2025-01-02",
            "split_ratio": "10",
            "source": "observed",
            "recorded_on": "2026-12-01",
        }
    ]
    found = [
        script.Split("ZETF", "EQ", date(2025, 1, 2), Decimal(100)),
        script.Split("AETF", "EQ", DAY, Decimal("10.0128")),
    ]

    rows = script.merge(existing, found, date(2026, 12, 6))

    assert [(r["symbol"], r["price_date"], r["split_ratio"]) for r in rows] == [
        ("AETF", "2024-02-02", "10.0128"),
        ("ZETF", "2025-01-02", "10"),  # an existing row is never overwritten
    ]
    assert rows[0]["recorded_on"] == "2026-12-06"
