"""SQLAlchemy models for application state.

Alembic migrations in `migrations/versions` are written by hand to match these models; a
test fails if the two ever disagree.
"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from lineageheal.store.types import EmbeddingType, JSONType, UTCDateTime

# Fixed names for keys, indexes and checks keep migrations stable and readable.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "pk": "pk_%(table_name)s",
}

# Outcomes of one ingestion attempt. "failed" is an attempt that raised an error; the other
# three mirror `IngestionOutcome` in the ingestion package.
OUTCOMES = ("stored", "unchanged", "no_data", "failed")

# What a signal reports and how seriously; mirrors `SignalKind` and `Severity` in core.signals.
SIGNAL_KINDS = (
    "test_failed",
    "test_warning",
    "test_error",
    "model_error",
    "run_error",
    "ingestion_error",
    "version_conflict",
)
SIGNAL_SEVERITIES = ("error", "warn")
RUN_STATUSES = ("succeeded", "failed")

# The incident lifecycle of docs/design_architecture.md, section 9.
INCIDENT_STATUSES = (
    "detected",
    "investigating",
    "fix_proposed",
    "suggestion_filed",
    "fix_unverified",
    "unresolved",
    "approved",
    "rejected",
    "resolved",
)
INCIDENT_SEVERITIES = ("error", "warn")
FAULT_CLASSES = ("schema_drift", "nulls", "duplicates", "unit_change", "late_data", "unknown")
AGENT_RUN_STATUSES = ("running", "succeeded", "failed", "budget_exhausted")
FIX_KINDS = ("dbt_patch", "suggestion")
# unverified: drafted, not passed in the sandbox; verified: passed; published: a pull request or
# issue exists; merged and closed are what a human did with it on GitHub.
FIX_STATUSES = ("unverified", "verified", "published", "merged", "closed")
REVIEW_DECISIONS = ("approved", "rejected")
# Mirror `NodeKind` and `EdgeKind` in lineageheal.lineage.graph.
LINEAGE_NODE_KINDS = ("raw", "seed", "model")
LINEAGE_EDGE_KINDS = ("direct", "transform", "aggregate", "filter")
# What the knowledge index holds: runbooks, and incidents an approver has decided (D-106).
KNOWLEDGE_SOURCES = ("runbook", "incident")


def _one_of(column: str, values: tuple[str, ...]) -> str:
    """SQL for a check that a column holds one of a fixed set of values."""
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


# SQLite only auto-increments a plain INTEGER primary key.
BigId = BigInteger().with_variant(Integer(), "sqlite")


class Base(DeclarativeBase):
    """Base class for all models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class IngestionLog(Base):
    """One row per ingestion attempt, successful or not (FR-ING-06).

    It records what was asked for, what came back and when, so that late or missing data
    can be detected and so that the latest stored version of a republished file can be
    chosen by when it arrived.
    """

    __tablename__ = "ingestion_log"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('stored', 'unchanged', 'no_data', 'failed')", name="outcome_is_known"
        ),
        # A file that exists must be fully described.
        CheckConstraint(
            "outcome NOT IN ('stored', 'unchanged') OR "
            "(object_key IS NOT NULL AND sha256 IS NOT NULL AND size_bytes IS NOT NULL)",
            name="stored_files_are_described",
        ),
        CheckConstraint("outcome <> 'failed' OR error IS NOT NULL", name="failures_say_why"),
        Index("ix_ingestion_log_lookup", "source", "dataset", "trade_date"),
        Index("ix_ingestion_log_object_key", "object_key"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32))
    dataset: Mapped[str] = mapped_column(String(64))
    trade_date: Mapped[date] = mapped_column(Date)
    outcome: Mapped[str] = mapped_column(String(16))
    object_key: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    http_status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime] = mapped_column(UTCDateTime())


class PipelineRun(Base):
    """One dbt run, as summarised by the signals file the run wrote (FR-WH-07).

    The id is the orchestrator's run id, so a run keeps one identity from Dagster through
    the files under `runs/<run_id>/` to this table.
    """

    __tablename__ = "pipeline_run"
    __table_args__ = (CheckConstraint(_one_of("status", RUN_STATUSES), name="status_is_known"),)

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dbt_invocation_id: Mapped[str | None] = mapped_column(String(64))
    # "failed" when any signal is an error, which is what starts the healing workflow;
    # warnings alone leave a run "succeeded".
    status: Mapped[str] = mapped_column(String(16))
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime())
    counts: Mapped[dict[str, int]] = mapped_column(JSONType)
    skipped_models: Mapped[list[str]] = mapped_column(JSONType)
    # Where the run's manifest and results are kept in the raw zone's object store.
    artifacts_prefix: Mapped[str | None] = mapped_column(Text)
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime())


class Incident(Base):
    """A group of signals with one diagnosis, from detection to a human decision (FR-DET)."""

    __tablename__ = "incident"
    __table_args__ = (
        CheckConstraint(_one_of("status", INCIDENT_STATUSES), name="status_is_known"),
        CheckConstraint(
            "fault_class IS NULL OR " + _one_of("fault_class", FAULT_CLASSES),
            name="fault_class_is_known",
        ),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="confidence_is_a_probability",
        ),
        # An incident is resolved exactly when it says when.
        CheckConstraint(
            "(status = 'resolved' AND resolved_at IS NOT NULL) OR "
            "(status <> 'resolved' AND resolved_at IS NULL)",
            name="resolved_means_dated",
        ),
        CheckConstraint(_one_of("severity", INCIDENT_SEVERITIES), name="severity_is_known"),
        Index("ix_incident_status", "status"),
        Index("ix_incident_fingerprint", "fingerprint"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    status: Mapped[str] = mapped_column(String(32))
    fault_class: Mapped[str | None] = mapped_column(String(32))
    summary: Mapped[str] = mapped_column(Text)
    # The Investigator's conclusion: the node, whether the fix is inside dbt, and why.
    root_cause: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    confidence: Mapped[float | None] = mapped_column(Float)
    # What the Detector knew when it opened the incident (FR-DET-03). `error` when any of the
    # signals is an error; an incident made only of warnings is `warn`.
    severity: Mapped[str] = mapped_column(String(8), server_default="error")
    # The nearest upstream node the signals share, or empty when none could be mapped.
    root_node: Mapped[str | None] = mapped_column(String(512))
    # Identifies "the same unresolved cause" across runs: the root node and the rule-based fault
    # class, which unlike the model's answer never changes for the same signals (FR-DET-05).
    fingerprint: Mapped[str] = mapped_column(String(64), server_default="")
    # {"models": [...], "columns": ["model.column", ...], "gold_tables": [...]}
    affected: Mapped[dict[str, Any]] = mapped_column(JSONType, server_default=text("'{}'"))
    # The graph version the incident was diagnosed against. The foreign key restricts deletion,
    # so storing a newer graph can never remove it (LH-092).
    lineage_version: Mapped[str | None] = mapped_column(
        ForeignKey(
            "lineage_version.version", ondelete="RESTRICT", name="fk_incident_lineage_version"
        )
    )
    # Who chose the fault class: "rules", or the prompt and model that did.
    classified_by: Mapped[str | None] = mapped_column(String(128))
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class Signal(Base):
    """One failure observation from a pipeline run (FR-DET-01).

    It names the model and column involved and says nothing about the cause. `incident_id`
    stays empty until the Detector groups the signal into an incident.
    """

    __tablename__ = "signal"
    __table_args__ = (
        CheckConstraint(_one_of("kind", SIGNAL_KINDS), name="kind_is_known"),
        CheckConstraint(_one_of("severity", SIGNAL_SEVERITIES), name="severity_is_known"),
        # Importing a run twice must not duplicate its signals.
        UniqueConstraint("run_id", "kind", "name", name="uq_signal_run_kind_name"),
        Index("ix_signal_incident_id", "incident_id"),
        Index("ix_signal_model", "model"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("pipeline_run.run_id", ondelete="CASCADE", name="fk_signal_run_id")
    )
    incident_id: Mapped[int | None] = mapped_column(
        ForeignKey("incident.id", ondelete="SET NULL", name="fk_signal_incident_id")
    )
    kind: Mapped[str] = mapped_column(String(16))
    severity: Mapped[str] = mapped_column(String(8))
    detected_at: Mapped[datetime] = mapped_column(UTCDateTime())
    name: Mapped[str] = mapped_column(Text)  # the test or model that reported it
    unique_id: Mapped[str | None] = mapped_column(Text)
    check_type: Mapped[str] = mapped_column(String(64))
    models: Mapped[list[str]] = mapped_column(JSONType)
    model: Mapped[str | None] = mapped_column(String(128))
    column_name: Mapped[str | None] = mapped_column(String(128))
    failures: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str] = mapped_column(Text)


class AgentRun(Base):
    """One healing execution for an incident, with the settings that make it reproducible."""

    __tablename__ = "agent_run"
    __table_args__ = (
        CheckConstraint(_one_of("status", AGENT_RUN_STATUSES), name="status_is_known"),
        CheckConstraint(
            "status = 'running' OR finished_at IS NOT NULL", name="finished_runs_say_when"
        ),
        CheckConstraint("status <> 'failed' OR error IS NOT NULL", name="failures_say_why"),
        Index("ix_agent_run_incident_id", "incident_id"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(
        ForeignKey("incident.id", ondelete="CASCADE", name="fk_agent_run_incident_id")
    )
    status: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    # NFR-REPRO-01: which models and prompt versions produced this run.
    model_ids: Mapped[dict[str, str]] = mapped_column(JSONType)
    prompt_versions: Mapped[dict[str, str]] = mapped_column(JSONType)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    trace_url: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)


class Evidence(Base):
    """One tool output the agent collected while investigating (FR-INV-02)."""

    __tablename__ = "evidence"
    __table_args__ = (Index("ix_evidence_agent_run_id", "agent_run_id"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    agent_run_id: Mapped[int] = mapped_column(
        ForeignKey("agent_run.id", ondelete="CASCADE", name="fk_evidence_agent_run_id")
    )
    tool: Mapped[str] = mapped_column(String(64))
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONType)
    output: Mapped[Any] = mapped_column(JSONType)  # bounded by the tool, never a whole table
    hypothesis: Mapped[str | None] = mapped_column(Text)  # what it supports or refutes
    collected_at: Mapped[datetime] = mapped_column(UTCDateTime())


class Fix(Base):
    """A proposed change: a dbt patch, or a suggestion for a root cause outside dbt (FR-FIX)."""

    __tablename__ = "fix"
    __table_args__ = (
        CheckConstraint(_one_of("kind", FIX_KINDS), name="kind_is_known"),
        CheckConstraint(_one_of("status", FIX_STATUSES), name="status_is_known"),
        CheckConstraint("kind <> 'dbt_patch' OR patch IS NOT NULL", name="patches_have_a_diff"),
        CheckConstraint(
            "kind <> 'suggestion' OR suggestion IS NOT NULL", name="suggestions_have_content"
        ),
        # No patch is verified, published or merged without a sandbox result on record.
        CheckConstraint(
            "kind <> 'dbt_patch' OR status NOT IN ('verified', 'published', 'merged') "
            "OR sandbox_result IS NOT NULL",
            name="patches_are_sandboxed_first",
        ),
        CheckConstraint(
            "status NOT IN ('published', 'merged') OR github_url IS NOT NULL",
            name="published_fixes_link_to_github",
        ),
        Index("ix_fix_incident_id", "incident_id"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(
        ForeignKey("incident.id", ondelete="CASCADE", name="fk_fix_incident_id")
    )
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    patch: Mapped[str | None] = mapped_column(Text)  # a unified diff, for a dbt patch
    files: Mapped[list[str]] = mapped_column(JSONType)
    sandbox_result: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    # The drafted change for a root cause outside dbt: title, target, change, sketch, how to
    # verify and risks. Only a `suggestion` fix has one.
    suggestion: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    branch: Mapped[str | None] = mapped_column(String(255))
    github_url: Mapped[str | None] = mapped_column(Text)
    github_number: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())


class Review(Base):
    """An approver's decision on a fix (FR-REV-01, FR-REV-02)."""

    __tablename__ = "review"
    __table_args__ = (
        CheckConstraint(_one_of("decision", REVIEW_DECISIONS), name="decision_is_known"),
        CheckConstraint(
            "decision <> 'rejected' OR (reason IS NOT NULL AND length(trim(reason)) > 0)",
            name="rejections_say_why",
        ),
        # One decision per fix: a rejected fix is closed for good and a new attempt is a new fix,
        # so a second decision can only be a double click or two approvers racing.
        UniqueConstraint("fix_id", name="uq_review_fix_id"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    fix_id: Mapped[int] = mapped_column(
        ForeignKey("fix.id", ondelete="CASCADE", name="fk_review_fix_id")
    )
    reviewer_login: Mapped[str] = mapped_column(String(64))  # a GitHub login
    decision: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(UTCDateTime())


class LineageVersion(Base):
    """One build of the lineage graph, identified by the hash of the dbt manifest (FR-LIN-04).

    There is no "current" flag, which two rows could both claim: the current version is the one
    activated most recently and the previous is the one before it. Saving a version that already
    exists activates it again, so reverting a model change brings the old graph back as current.
    """

    __tablename__ = "lineage_version"
    __table_args__ = (
        CheckConstraint("node_count >= 0 AND edge_count >= 0", name="counts_are_not_negative"),
    )

    version: Mapped[str] = mapped_column(String(64), primary_key=True)
    activated_at: Mapped[datetime] = mapped_column(UTCDateTime())
    node_count: Mapped[int] = mapped_column(Integer)
    edge_count: Mapped[int] = mapped_column(Integer)


class LineageNode(Base):
    """A column of a table, or a table's row-set (`<table>.*`), within one graph version."""

    __tablename__ = "lineage_node"
    __table_args__ = (CheckConstraint(_one_of("kind", LINEAGE_NODE_KINDS), name="kind_is_known"),)

    version: Mapped[str] = mapped_column(
        ForeignKey("lineage_version.version", ondelete="CASCADE", name="fk_lineage_node_version"),
        primary_key=True,
    )
    # `<table>.<column>`, the name edges refer to; the two parts are kept apart for queries.
    node_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    table_name: Mapped[str] = mapped_column(String(256))
    column_name: Mapped[str] = mapped_column(String(256))
    kind: Mapped[str] = mapped_column(String(16))


class LineageEdge(Base):
    """An upstream node feeding a downstream one, within one graph version."""

    __tablename__ = "lineage_edge"
    __table_args__ = (
        ForeignKeyConstraint(
            ["version", "source"],
            ["lineage_node.version", "lineage_node.node_id"],
            ondelete="CASCADE",
            name="fk_lineage_edge_source",
        ),
        ForeignKeyConstraint(
            ["version", "target"],
            ["lineage_node.version", "lineage_node.node_id"],
            ondelete="CASCADE",
            name="fk_lineage_edge_target",
        ),
        CheckConstraint(_one_of("kind", LINEAGE_EDGE_KINDS), name="kind_is_known"),
        # A guessed edge exists only because a model's SQL could not be traced, so it can only
        # join row-sets (FR-LIN-05); a guess between columns would look like a traced fact.
        CheckConstraint(
            "NOT inferred OR (source LIKE '%.*' AND target LIKE '%.*')",
            name="inferred_joins_row_sets",
        ),
    )

    version: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(512), primary_key=True)
    target: Mapped[str] = mapped_column(String(512), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    inferred: Mapped[bool] = mapped_column(Boolean, default=False)
    # Edges into one target with the same label are interchangeable inputs (LH-128); null when
    # the source is needed on its own.
    alternatives: Mapped[str | None] = mapped_column(Text)


class KnowledgeDocument(Base):
    """A runbook or past incident that the agents can retrieve from (FR-KB-01).

    The namespace keeps the benchmark's knowledge (runbooks plus seed-split incidents) apart
    from the live index, so a benchmark run can never see an incident it is being tested on
    (FR-KB-03). The hash lets re-indexing skip a document that has not changed.
    """

    __tablename__ = "knowledge_document"
    __table_args__ = (
        UniqueConstraint("namespace", "source", "slug", name="uq_knowledge_document_identity"),
        CheckConstraint(_one_of("source", KNOWLEDGE_SOURCES), name="source_is_known"),
        CheckConstraint(_one_of("fault_class", FAULT_CLASSES), name="fault_class_is_known"),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    namespace: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16))
    # The runbook's file name without its extension, or an incident's id: stable across edits.
    slug: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(256))
    fault_class: Mapped[str] = mapped_column(String(32))
    feeds: Mapped[str] = mapped_column(String(256), default="")
    content_hash: Mapped[str] = mapped_column(String(64))
    indexed_at: Mapped[datetime] = mapped_column(UTCDateTime())


class KnowledgeChunk(Base):
    """One piece of a document, small enough to retrieve on its own, with its embedding.

    A full-text index over `text` exists on Postgres only (migration 0006): it is an expression
    index, which the models cannot describe portably.
    """

    __tablename__ = "knowledge_chunk"
    __table_args__ = (
        UniqueConstraint("document_id", "position", name="uq_knowledge_chunk_position"),
        Index(
            "ix_knowledge_chunk_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_document.id", ondelete="CASCADE", name="fk_knowledge_chunk_document")
    )
    position: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str] = mapped_column(String(128))
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(EmbeddingType)
    embedding_model: Mapped[str] = mapped_column(String(128))


class WebSession(Base):
    """A signed-in dashboard session (FR-API-02).

    The browser holds a random session id; only its hash is stored, so a copy of this table
    cannot be turned into working cookies. The GitHub token is kept encrypted (the application
    key is not in the database) because approving and merging act as the approver (FR-REV-01).
    """

    __tablename__ = "web_session"
    __table_args__ = (
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        Index("ix_web_session_expires_at", "expires_at"),
    )

    id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 hex
    github_id: Mapped[int] = mapped_column(BigInteger)  # survives a login rename
    login: Mapped[str] = mapped_column(String(64))
    token_encrypted: Mapped[str] = mapped_column(Text)
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())


class BenchmarkRun(Base):
    """A scored benchmark run, published for the dashboard (FR-API-01, FR-UI-07).

    The whole report is one JSON value: the dashboard shows it as a unit, and the per-fault results
    it was made from stay in the run's files. Publishing the same run again replaces its report.
    """

    __tablename__ = "benchmark_run"
    __table_args__ = (Index("ix_benchmark_run_generated_at", "generated_at"),)

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime())  # when the report was scored
    published_at: Mapped[datetime] = mapped_column(UTCDateTime())
    test_cases: Mapped[int] = mapped_column(Integer)
    report: Mapped[dict[str, Any]] = mapped_column(JSONType)
