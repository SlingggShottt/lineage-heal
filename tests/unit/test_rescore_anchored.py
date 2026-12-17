"""LH-150: re-scoring moves a bronze first answer to raw and keeps it second."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from lineageheal.lineage.graph import EdgeKind, LineageEdge, LineageGraph, LineageNode, NodeKind
from lineageheal.lineage.service import LineageService


@pytest.fixture(scope="module")
def script() -> ModuleType:
    """The script, loaded from `scripts/`, which is not a package."""
    path = Path(__file__).parents[2] / "scripts" / "rescore_anchored.py"
    spec = importlib.util.spec_from_file_location("rescore_anchored", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def lineage() -> LineageService:
    nodes = (
        LineageNode("raw.amfi.navall", "nav", NodeKind.RAW),
        LineageNode("brz_amfi__navall", "nav_inr", NodeKind.MODEL),
        LineageNode("slv_amfi__nav", "nav_inr", NodeKind.MODEL),
    )
    edges = (
        LineageEdge("raw.amfi.navall.nav", "brz_amfi__navall.nav_inr", EdgeKind.DIRECT),
        LineageEdge("brz_amfi__navall.nav_inr", "slv_amfi__nav.nav_inr", EdgeKind.DIRECT),
    )
    return LineageService(LineageGraph("v1", tuple(sorted(nodes)), tuple(sorted(edges))))


def test_a_bronze_first_answer_moves_to_raw_and_stays_second(
    script: ModuleType, lineage: LineageService
) -> None:
    ranked = ["brz_amfi__navall.nav_inr", "slv_amfi__nav.nav_inr"]
    assert script.rescored(lineage, ranked) == [
        "raw.amfi.navall.nav",
        "brz_amfi__navall.nav_inr",
        "slv_amfi__nav.nav_inr",
    ]


def test_other_answers_are_left_alone(script: ModuleType, lineage: LineageService) -> None:
    assert script.rescored(lineage, ["slv_amfi__nav.nav_inr"]) == ["slv_amfi__nav.nav_inr"]
    assert script.rescored(lineage, ["not.a.node"]) == ["not.a.node"]
    assert script.rescored(lineage, []) == []
