"""Domain error types and RFC 9457 ``application/problem+json`` rendering.

Rules:
* Every error that crosses the API boundary is a :class:`DomainError` subclass.
* Error ``detail`` strings must never contain PHI. They are written by developers, not
  interpolated from patient data. Use ``extensions`` only for non-PHI identifiers
  (release ids, check codes, dependency names).
"""

from __future__ import annotations

from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

PROBLEM_TYPE_BASE = "https://som.health/problems/"
PROBLEM_JSON = "application/problem+json"


class ProblemDetails(BaseModel):
    """RFC 9457 problem details object (extension members allowed)."""

    model_config = ConfigDict(extra="allow")

    def __init__(self, **data: Any) -> None:  # noqa: ANN401 (extension members are arbitrary)
        super().__init__(**data)

    type: str = Field(default="about:blank")
    title: str
    status: int = Field(ge=400, le=599)
    detail: str | None = None
    instance: str | None = None


_RESERVED = frozenset({"type", "title", "status", "detail", "instance"})


class DomainError(Exception):
    """Base class for all expected, typed failures.

    Subclasses set ``slug``, ``title`` and ``status``. ``extensions`` holds extra
    non-PHI members for the problem document.
    """

    slug: ClassVar[str] = "internal-error"
    title: ClassVar[str] = "Internal error"
    status: ClassVar[int] = 500

    def __init__(self, detail: str, **extensions: Any) -> None:  # noqa: ANN401
        super().__init__(detail)
        self.detail = detail
        self.extensions = extensions

    def to_problem(self, instance: str | None = None) -> ProblemDetails:
        """Render as RFC 9457 problem details.

        An extension named like a standard member (e.g. ``status``) is emitted as ``ext_<name>``,
        so it can never override the HTTP status or crash the error handler.
        """
        ext = {(f"ext_{k}" if k in _RESERVED else k): v for k, v in self.extensions.items()}
        return ProblemDetails(
            type=PROBLEM_TYPE_BASE + self.slug,
            title=self.title,
            status=self.status,
            detail=self.detail,
            instance=instance,
            **ext,
        )


class ConfigurationError(DomainError):
    """The service configuration is invalid or unsafe."""

    slug = "configuration-error"
    title = "Invalid configuration"
    status = 500


class ValidationFailedError(DomainError):
    """Input failed schema or semantic validation."""

    slug = "validation-failed"
    title = "Validation failed"
    status = 422


class NotFoundError(DomainError):
    """A referenced resource does not exist (or is not visible to the caller)."""

    slug = "not-found"
    title = "Not found"
    status = 404


class AuthenticationError(DomainError):
    """Missing or invalid credentials."""

    slug = "unauthenticated"
    title = "Authentication required"
    status = 401


class AuthorizationError(DomainError):
    """The caller is authenticated but not permitted."""

    slug = "forbidden"
    title = "Forbidden"
    status = 403


class ConflictError(DomainError):
    """Request conflicts with current state (e.g. idempotency-key reuse with new body)."""

    slug = "conflict"
    title = "Conflict"
    status = 409


class DependencyUnavailableError(DomainError):
    """A downstream dependency (KB, FHIR, terminology, LLM, DB) is unavailable.

    Callers must surface this explicitly; it must never be converted into an empty
    "no problems found" result (design principle 3).
    """

    slug = "dependency-unavailable"
    title = "Dependency unavailable"
    status = 503

    def __init__(self, dependency: str, detail: str) -> None:
        super().__init__(detail, dependency=dependency)
        self.dependency = dependency


class KBNotLoadedError(DependencyUnavailableError):
    """No knowledge-base release is loaded in memory; checks cannot run."""

    slug = "kb-not-loaded"
    title = "Medication safety check unavailable"

    def __init__(self, detail: str = "No active knowledge-base release is loaded.") -> None:
        super().__init__("knowledge_base", detail)


class KBIntegrityError(DomainError):
    """A KB bundle or release failed integrity checks (schema, references, checksum)."""

    slug = "kb-integrity"
    title = "Knowledge-base integrity failure"
    status = 422

    def __init__(self, detail: str, problems: list[str] | None = None) -> None:
        super().__init__(detail, problems=problems or [])
        self.problems = problems or []


class ActivationGatesFailedError(KBIntegrityError):
    """A KB release failed one or more activation gates; ``gate_results`` must still be recorded."""

    slug = "kb-activation-gates-failed"
    title = "Knowledge-base release failed activation gates"

    def __init__(self, detail: str, problems: list[str], gate_results: dict[str, object]) -> None:
        super().__init__(detail, problems)
        self.gate_results = gate_results


class KBReleaseStateError(ConflictError):
    """An illegal KB release lifecycle transition was attempted."""

    slug = "kb-release-state"
    title = "Illegal knowledge-base release transition"


class ApprovalRequiredError(AuthorizationError):
    """Activation of a KB release requires a qualified, independent approver."""

    slug = "approval-required"
    title = "Pharmacist approval required"
