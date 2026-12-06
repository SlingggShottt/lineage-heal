"""Exception hierarchy for LineageHeal.

Every project exception inherits from `LineageHealError`, so callers such as the CLI
can catch one type to report a clean failure while letting genuine bugs surface.
Subclasses are grouped by concern and added as the packages that raise them are built.
"""


class LineageHealError(Exception):
    """Base class for all errors raised deliberately by LineageHeal."""


class ConfigurationError(LineageHealError):
    """A required setting is missing or invalid."""


class IngestionError(LineageHealError):
    """A feed could not be loaded into the raw zone."""


class SourceUnavailableError(IngestionError):
    """A source file could not be downloaded after retries."""


class SourceBlockedError(SourceUnavailableError):
    """A source refused our requests outright, so asking again would only add to the block.

    A timeout or a server error may clear by the next attempt; a refusal can last, and repeated
    requests make it worse. A run over many days stops when it meets one.
    """


class StorageError(LineageHealError):
    """The raw-zone object store rejected or failed an operation."""


class ArtifactError(LineageHealError):
    """A dbt artifact file was missing, unreadable or not what dbt writes."""


class LineageError(LineageHealError):
    """The lineage graph could not be built or queried."""


class AgentError(LineageHealError):
    """An agent step failed in a way the workflow cannot recover from."""


class BenchmarkError(LineageHealError):
    """A fault could not be injected or a benchmark step could not run."""


class ProviderOutageError(BenchmarkError):
    """No model provider answered a call while a system worked on a fault (LH-144).

    A quota or an outage is the benchmark's problem, not the system's, so the runner stores no
    result for the fault and stops; the same run id resumes with that fault once a provider
    answers again.
    """


class KnowledgeError(LineageHealError):
    """A runbook could not be read, or the knowledge index could not be built or searched."""


class VCSError(LineageHealError):
    """GitHub refused a request or could not be reached; the message never contains a token.

    Attributes:
        status: The HTTP status GitHub answered with, or None when it could not be reached.
        reason: GitHub's own short explanation, if it gave one (never the request or a token).
    """

    def __init__(
        self, message: str, *, status: int | None = None, reason: str | None = None
    ) -> None:
        """Create the error."""
        super().__init__(message)
        self.status = status
        self.reason = reason
