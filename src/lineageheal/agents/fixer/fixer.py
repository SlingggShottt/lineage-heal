"""The Fixer: proposes a checked patch for an incident whose root cause is in dbt (FR-FIX-01).

It shows a model the dbt files nearest the root cause and asks for the complete new content of
those it changes. A model can only change a file it was shown, and every path and size is
checked by `build_patch` before the result is returned, so what comes out is something the
sandbox may safely apply. An answer the checks refuse is sent back once with the reason. Running
the patch is the sandbox's job (LH-053), and storing it is `FixRepository`.

A request must also fit the model's free tier (LH-126): Groq refuses any single request above
its tokens per minute. With a prompt budget set, files are dropped from the end of what is shown
(the models furthest downstream, then the schema files) and then the failure output is shortened,
until the prompt fits. The root cause's own model is always shown; if it alone does not fit, the
Fixer says so instead of sending a request that would be refused.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import structlog

from lineageheal.agents.fixer.models import PatchProposal
from lineageheal.agents.fixer.patch import (
    DEFAULT_LIMITS,
    MODELS_DIR,
    Patch,
    PatchError,
    PatchLimits,
    build_patch,
)
from lineageheal.agents.prompt_registry import PromptRegistry, untrusted
from lineageheal.lineage.service import LineageService, UnknownNodeError
from lineageheal.llm.client import LLMClient
from lineageheal.llm.types import LLMError, LLMRequest, ModelTier
from lineageheal.store.incidents import StoredIncident

log = structlog.get_logger(__name__)

AGENT = "fixer"
PURPOSE = "patch"
MAX_CONTEXT_FILES = 6
FILE_TAG = "file"
# Token counts are estimated, not measured: no tokenizer is shared by every provider. The refused
# Fixer request of 30 November was about 4.1 characters per token (dbt SQL and YAML), so 3.5 errs
# towards dropping a file too many rather than sending a request that is refused.
CHARACTERS_PER_TOKEN = 3.5
# The client adds the reply's JSON Schema and an instruction to the system prompt.
SCHEMA_OVERHEAD_CHARACTERS = len(json.dumps(PatchProposal.model_json_schema())) + 200
# How much sandbox output a revised attempt sees, and the shorter cut used to fit a budget.
FEEDBACK_CHARACTERS = 1500
SHORT_FEEDBACK_CHARACTERS = 400


class FixerStatus(StrEnum):
    """What the Fixer did for an incident."""

    PATCHED = "patched"
    NOT_APPLICABLE = "not_applicable"  # no dbt root cause to fix
    DECLINED = "declined"  # the model said the files shown cannot fix it
    REJECTED = "rejected"  # every answer failed the checks
    UNAVAILABLE = "unavailable"  # the model could not be reached
    TOO_LARGE = "too_large"  # the root cause's model alone exceeds the prompt budget


@dataclass(slots=True)
class FixerResult:
    """The outcome of one proposal, with what it cost."""

    status: FixerStatus
    reason: str = ""
    patch: Patch | None = None
    rationale: str = ""
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    prompt_hashes: dict[str, str] = field(default_factory=dict)
    model_ids: dict[str, str] = field(default_factory=dict)


class Fixer:
    """Proposes patches for incidents whose root cause the Investigator placed in dbt."""

    def __init__(
        self,
        client: LLMClient,
        lineage: LineageService,
        project_root: Path,
        *,
        limits: PatchLimits = DEFAULT_LIMITS,
        max_llm_calls: int = 2,
        max_prompt_tokens: int | None = None,
        prompts: PromptRegistry | None = None,
    ) -> None:
        """Create a fixer.

        Args:
            client: The LLM client.
            lineage: The lineage graph the incident was diagnosed against.
            project_root: The repository root; patch paths are relative to it.
            limits: The patch size limits.
            max_llm_calls: The first answer plus corrections for an answer the checks refuse.
            max_prompt_tokens: The largest prompt to send, in estimated tokens; None for no limit.
            prompts: The prompt registry; the project's own when omitted.
        """
        self._client = client
        self._lineage = lineage
        self._root = project_root
        self._limits = limits
        self._max_calls = max_llm_calls
        self._max_prompt_tokens = max_prompt_tokens
        self._prompts = prompts or PromptRegistry()

    def propose(self, incident: StoredIncident, feedback: str | None = None) -> FixerResult:
        """Propose a patch for an incident.

        Args:
            incident: An incident the Investigator has concluded on.
            feedback: Why an earlier patch failed in the sandbox, for a revised attempt.

        Returns:
            A result whose status says whether a checked patch came out.

        Raises:
            PromptError: The prompt is missing or malformed, which is a bug in the project.
        """
        cause = incident.root_cause or {}
        if cause.get("partial", True) or not cause.get("node"):
            return FixerResult(FixerStatus.NOT_APPLICABLE, "the incident has no concluded cause")
        if cause.get("fix_location") != "dbt":
            return FixerResult(
                FixerStatus.NOT_APPLICABLE, "the root cause is outside the dbt project"
            )
        shown = self._files_to_show(incident, cause["node"])
        if not shown:
            return FixerResult(FixerStatus.NOT_APPLICABLE, "no dbt file could be found to change")

        prompt = self._prompts.get(AGENT, PURPOSE)
        result = FixerResult(FixerStatus.REJECTED)
        problem = feedback

        def render(files: dict[str, str], problem: str | None, feedback_characters: int) -> str:
            return prompt.render(
                summary=incident.summary,
                root_node=cause["node"],
                explanation=cause.get("explanation") or "",
                fix_reason=cause.get("fix_reason") or "",
                files="\n".join(
                    f"{path}\n{untrusted(text, FILE_TAG, len(text))}"
                    for path, text in files.items()
                ),
                feedback=_feedback(problem, feedback_characters),
                max_files=self._limits.max_files,
                max_lines=self._limits.max_changed_lines,
            )

        for _ in range(self._max_calls):
            fitted = self._fit(render, shown, problem)
            if fitted is None:
                needed = _estimated_tokens(render(dict(list(shown.items())[:1]), problem, 0))
                result.status = FixerStatus.TOO_LARGE
                result.reason = (
                    f"the root cause's model alone needs about {needed} tokens, over the prompt "
                    f"budget of {self._max_prompt_tokens} (FIXER_MAX_PROMPT_TOKENS)"
                )
                return result
            text, visible = fitted
            request = LLMRequest(prompt=text, tier=ModelTier.STANDARD)
            try:
                answer = self._client.complete_structured(request, PatchProposal)
            except LLMError as error:
                log.warning("fixer_model_failed", error=type(error).__name__)
                result.status = FixerStatus.UNAVAILABLE
                result.reason = f"the model could not be reached: {error}"
                return result
            result.llm_calls += len(answer.completions)
            result.input_tokens += sum(c.input_tokens for c in answer.completions)
            result.output_tokens += sum(c.output_tokens for c in answer.completions)
            result.prompt_hashes[prompt.id] = prompt.sha256
            result.model_ids[prompt.id] = answer.completions[-1].model
            proposal = answer.parsed
            if proposal.declined_reason and not proposal.edits:
                result.status = FixerStatus.DECLINED
                result.reason = proposal.declined_reason
                return result
            try:
                result.patch = self._check(proposal, visible)
            except PatchError as error:
                problem = f"your previous answer was rejected: {error}"
                result.reason = str(error)
                continue
            result.status = FixerStatus.PATCHED
            result.rationale = proposal.rationale
            result.reason = ""
            return result
        return result

    def _fit(
        self,
        render: Callable[[dict[str, str], str | None, int], str],
        shown: dict[str, str],
        problem: str | None,
    ) -> tuple[str, dict[str, str]] | None:
        """The prompt to send and the files it shows, trimmed to the budget, or None.

        Files leave from the end of `shown`, which lists the root cause's model first, then its
        schema files, then the models downstream of it, so the least relevant go first. The
        failure output is shortened only once the root cause's model is all that is left.
        """
        files = dict(shown)
        for feedback_characters in (FEEDBACK_CHARACTERS, SHORT_FEEDBACK_CHARACTERS):
            while True:
                text = render(files, problem, feedback_characters)
                if self._fits(text):
                    if len(files) < len(shown) or feedback_characters != FEEDBACK_CHARACTERS:
                        log.info(
                            "fixer_prompt_trimmed",
                            dropped=[path for path in shown if path not in files],
                            feedback_characters=feedback_characters,
                            estimated_tokens=_estimated_tokens(text),
                        )
                    return text, files
                if len(files) == 1:
                    break
                files.pop(next(reversed(files)))
        return None

    def _fits(self, text: str) -> bool:
        return self._max_prompt_tokens is None or (
            _estimated_tokens(text) <= self._max_prompt_tokens
        )

    def _check(self, proposal: PatchProposal, shown: dict[str, str]) -> Patch:
        edits = [(edit.path, edit.new_content) for edit in proposal.edits]
        for path, _ in edits:
            if path not in shown:
                raise PatchError(f"{path!r} was not one of the files shown")
        return build_patch(self._root, edits, self._limits)

    def _files_to_show(self, incident: StoredIncident, root_node: str) -> dict[str, str]:
        """The dbt files nearest the root cause: its own model, then the ones it feeds.

        A file longer than the limit is left out rather than shown cut short, because the model
        returns whole files and would otherwise delete the part it never saw.
        """
        affected = set(incident.affected.get("models", ()))
        tables = [_table_of(root_node)]
        try:
            tables += [_table_of(r.node) for r in self._lineage.downstream(root_node).reached]
        except UnknownNodeError:  # show only what the root cause itself names
            log.warning("fixer_root_node_not_in_graph", node=root_node)
        wanted: list[str] = []
        for table in tables:
            if table not in wanted and (table == tables[0] or table in affected):
                wanted.append(table)

        models = self._root / MODELS_DIR
        sql_files = {p.stem: p for p in sorted(models.rglob("*.sql"))} if models.is_dir() else {}
        paths: list[Path] = []
        for table in wanted:
            sql = sql_files.get(table)
            if sql is not None:
                paths.append(sql)
                if len(paths) == 1:
                    paths += sorted(sql.parent.glob("*.yml"))
            if len(paths) >= MAX_CONTEXT_FILES:
                break
        shown: dict[str, str] = {}
        for path in paths[:MAX_CONTEXT_FILES]:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if len(text) <= self._limits.max_file_characters:
                shown[path.relative_to(self._root).as_posix()] = text
        return shown


def _table_of(node: str) -> str:
    return node.rsplit(".", 1)[0]


def _estimated_tokens(prompt: str) -> int:
    """Tokens a request with this prompt costs, including the schema the client adds."""
    return int((len(prompt) + SCHEMA_OVERHEAD_CHARACTERS) / CHARACTERS_PER_TOKEN) + 1


def _feedback(problem: str | None, characters: int = FEEDBACK_CHARACTERS) -> str:
    if not problem or characters <= 0:
        return ""
    return f"\nA previous attempt failed: {untrusted(problem, 'feedback', characters)}\nFix that.\n"
