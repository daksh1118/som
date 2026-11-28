"""Rule-engine entry point (workflow step S6).

:func:`evaluate` is a pure function of (input, KB release, check policy). It runs every
check in the catalogue, in catalogue order, and always returns one result per catalogue
check:

* implemented checks run; an exception inside a check is contained and reported as that
  check's ``NOT_PERFORMED`` (it never takes down the other checks, never vanishes);
* not-yet-implemented checks report ``NOT_PERFORMED`` with the planned phase.

The result is stamped with the input hash, engine version, policy checksum and KB release
identity.
"""

from __future__ import annotations

from knowledge_base.memory import InMemoryKB
from services.common.hashing import content_hash
from services.common.logs import get_logger
from services.rule_engine.checks import IMPLEMENTED, PLANNED_PHASE
from services.rule_engine.checks.base import CheckContext, result
from services.rule_engine.inputs import EngineInput
from services.rule_engine.policy import LoadedPolicy
from services.rule_engine.results import CheckCode, CheckResult, EngineResult
from services.rule_engine.version import ENGINE_VERSION

log = get_logger(__name__)


def input_hash(inp: EngineInput) -> str:
    """SHA-256 of the canonical form of the engine input (the reproducibility key)."""
    return content_hash(inp.model_dump(mode="python"))


def _run(code: CheckCode, ctx: CheckContext) -> CheckResult:
    check = IMPLEMENTED.get(code)
    if check is None:
        return result(code, [], [f"Not implemented in rule engine {ENGINE_VERSION} "
                                 f"(planned for phase {PLANNED_PHASE[code]})."], not_performed=True)
    try:
        return check(ctx)
    except Exception as exc:  # noqa: BLE001 (contain any defect to the one check, visibly)
        log.error("rule_engine.check_failed", check=code.value, error_type=type(exc).__name__)
        return result(code, [], [f"Check failed with an internal error ({type(exc).__name__}); not performed."],
                      not_performed=True)


def evaluate(inp: EngineInput, kb: InMemoryKB, policy: LoadedPolicy) -> EngineResult:
    """Run the full check catalogue over ``inp``."""
    ctx = CheckContext.build(inp, kb, policy.policy)
    return EngineResult(
        engine_version=ENGINE_VERSION,
        policy_version=policy.policy.version,
        policy_checksum=policy.checksum,
        kb_release_id=kb.info.release_id,
        kb_version=kb.info.version,
        kb_checksum=kb.info.checksum,
        kb_synthetic=kb.info.synthetic,
        input_hash=input_hash(inp),
        checks=tuple(_run(code, ctx) for code in CheckCode),
    )
