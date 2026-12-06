"""LH-134: only a persistent power-of-ten move is recorded as a unit split."""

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
    path = Path(__file__).parents[2] / "scripts" / "observe_nav_splits.py"
    spec = importlib.util.spec_from_file_location("observe_nav_splits", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while it executes
    spec.loader.exec_module(module)
    return module


DAY = date(2024, 5, 13)


def move(
    script: ModuleType, prev: str, nav: str, after: str | None, *, gap: int = 3, code: int = 1
) -> object:
    return script.Move(
        code, DAY, Decimal(prev), Decimal(nav), gap, None if after is None else Decimal(after)
    )


def test_a_tenfold_fall_that_stays_is_a_split(script: ModuleType) -> None:
    splits, others = script.classify([move(script, "251.7080", "25.2216", "25.3010")])

    assert splits == [script.Split(1, DAY, Decimal(10))]
    assert others == []


@pytest.mark.parametrize(
    ("prev", "nav", "after", "why"),
    [
        ("251.7080", "25.2216", "251.9000", "the next day is back at the old level: a fault"),
        ("251.7080", "25.2216", None, "nothing after it yet, so it cannot be confirmed"),
        ("100.0000", "30.0000", "30.1000", "a 70% fall is not a power of ten"),
    ],
)
def test_anything_else_is_left_for_a_person(
    script: ModuleType, prev: str, nav: str, after: str | None, why: str
) -> None:
    splits, others = script.classify([move(script, prev, nav, after)])

    assert splits == [], why
    assert len(others) == 1


def test_a_move_across_a_hole_in_the_history_is_not_judged(script: ModuleType) -> None:
    """A year without stored files turns a 9.4-fold fall into a near miss or a false split."""
    splits, others = script.classify([move(script, "251.7080", "25.2216", "25.3010", gap=370)])

    assert splits == []
    assert len(others) == 1


def test_a_consolidation_is_a_ratio_below_one(script: ModuleType) -> None:
    splits, _ = script.classify([move(script, "10.0000", "1001.0000", "1002.0000")])

    assert [s.split_ratio for s in splits] == [Decimal("0.01")]


def test_merging_keeps_existing_rows_and_sorts(script: ModuleType) -> None:
    existing = [
        {
            "scheme_code": "9",
            "nav_date": "2025-01-02",
            "split_ratio": "10",
            "source": "observed",
            "recorded_on": "2026-12-01",
        }
    ]
    found = [script.Split(9, date(2025, 1, 2), Decimal(100)), script.Split(3, DAY, Decimal(10))]

    rows = script.merge(existing, found, date(2026, 12, 6))

    assert [(r["scheme_code"], r["nav_date"], r["split_ratio"]) for r in rows] == [
        ("3", "2024-05-13", "10"),
        ("9", "2025-01-02", "10"),  # an existing row is never overwritten
    ]
    assert rows[0]["recorded_on"] == "2026-12-06"
