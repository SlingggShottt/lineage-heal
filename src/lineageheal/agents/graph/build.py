"""Assembles the LangGraph graph and runs it (FR-ORC-04).

The graph is learn from decided incidents (when a learner is given), detect, investigate each
incident, then fix each concluded one (verify and publish a dbt patch, or file a suggestion)
when fixing is configured. It does not pause for review: a decision is recorded by the API and
learned at the start of the next run (D-106).
"""

from __future__ import annotations

from collections.abc import Hashable
from dataclasses import dataclass
from typing import Any

from langgraph.graph import END, START, StateGraph

from lineageheal.agents.graph.nodes import HealDependencies, HealNodes
from lineageheal.agents.graph.state import FixOutcome, HealState, IncidentOutcome
from lineageheal.agents.learning import LearningReport

# Each incident is one step of the loop, so the library's default of 25 would cap a run.
RECURSION_LIMIT = 1000


def build_heal_graph(deps: HealDependencies) -> Any:
    """Compile the healing graph over `deps`."""
    nodes = HealNodes(deps)
    graph = StateGraph(HealState)
    graph.add_node("detect", nodes.detect)
    graph.add_node("investigate", nodes.investigate)
    graph.add_node("fix", nodes.fix)
    if deps.learn is None:
        graph.add_edge(START, "detect")
    else:
        graph.add_node("learn", nodes.learn)
        graph.add_edge(START, "learn")
        graph.add_edge("learn", "detect")
    routes: dict[Hashable, str] = {"investigate": "investigate", "fix": "fix", "end": END}
    graph.add_conditional_edges("detect", nodes.more_to_do, routes)
    graph.add_conditional_edges("investigate", nodes.more_to_do, routes)
    graph.add_conditional_edges("fix", nodes.more_to_fix, routes)
    return graph.compile()


@dataclass(frozen=True)
class HealReport:
    """What a heal run did.

    `fixes` is empty unless fixing was configured, and `learned` is None unless a learner was.
    """

    outcomes: list[IncidentOutcome]
    fixes: list[FixOutcome]
    learned: LearningReport | None = None


def run_heal_report(
    deps: HealDependencies, run_id: str, *, only_incident: int | None = None
) -> HealReport:
    """Learn from decisions (if configured), then detect, investigate and fix a run's incidents.

    Args:
        deps: What the nodes call.
        run_id: The pipeline run to heal.
        only_incident: Handle just this incident, if the run has it.
    """
    initial: HealState = {
        "run_id": run_id,
        "only_incident": only_incident,
        "pending": [],
        "outcomes": [],
        "to_fix": [],
        "fixes": [],
        "learned": None,
    }
    final = build_heal_graph(deps).invoke(initial, {"recursion_limit": RECURSION_LIMIT})
    return HealReport(final["outcomes"], final["fixes"], final["learned"])


def run_heal(
    deps: HealDependencies, run_id: str, *, only_incident: int | None = None
) -> list[IncidentOutcome]:
    """Detect and investigate a run's incidents, returning one outcome per incident handled."""
    return run_heal_report(deps, run_id, only_incident=only_incident).outcomes
