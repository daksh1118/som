"""Shadow scoring: every recorded check gets a risk score saved for later comparison.

Isolation rules (the model must never affect a check):

* scoring runs only after the check is persisted, and saving runs as a background task in its own
  transaction, so neither adds latency nor can fail the check;
* any exception is caught, counted (``som_risk_shadow_total``) and logged without data;
* nothing is added to the API response, the FHIR outbox or the audit view shown to clinicians.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from knowledge_base.memory import InMemoryKB
from services.agent_api import persistence
from services.agent_api.db_models import RiskShadowScoreRow
from services.common import metrics
from services.common.logs import get_logger
from services.risk_model.features import FEATURE_SET_VERSION, extract
from services.risk_model.model import RiskModel, RiskScore
from services.rule_engine.inputs import EngineInput
from services.rule_engine.policy import CheckPolicy
from services.rule_engine.results import EngineResult

log = get_logger(__name__)


@dataclass
class ShadowScorer:
    """Scores checks with one loaded model and saves the scores in the background."""

    model: RiskModel
    sessions: Callable[[], async_sessionmaker[AsyncSession] | None]
    pending: set[asyncio.Task[None]] = field(default_factory=set)

    def observe(
        self, tenant_id: str, check_run_id: uuid.UUID, inp: EngineInput, kb: InMemoryKB, policy: CheckPolicy,
        result: EngineResult,
    ) -> None:
        """Score one persisted check and schedule the save. Never raises."""
        try:
            features = extract(inp, kb, policy, result)
            score = self.model.score(features)
        except Exception as exc:  # noqa: BLE001 (shadow must never affect the check)
            metrics.RISK_SHADOW.labels(outcome="failed", band="none").inc()
            log.warning("risk_shadow.score_failed", error_type=type(exc).__name__)
            return
        task = asyncio.create_task(self._save(tenant_id, check_run_id, score, features))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    async def _save(self, tenant_id: str, check_run_id: uuid.UUID, score: RiskScore, features: dict[str, Any]) -> None:
        factory = self.sessions()
        if factory is None:
            metrics.RISK_SHADOW.labels(outcome="not_saved", band=score.band).inc()
            return
        try:
            async with factory() as session, session.begin():
                await persistence.set_tenant(session, tenant_id)
                session.add(RiskShadowScoreRow(
                    id=uuid.uuid4(), tenant_id=tenant_id, check_run_id=check_run_id, model_id=score.model_id,
                    feature_set_version=FEATURE_SET_VERSION, probability=score.probability, band=score.band,
                    top_factors=[list(t) for t in score.top_factors], features=features,
                ))
        except Exception as exc:  # noqa: BLE001 (shadow must never affect the check)
            metrics.RISK_SHADOW.labels(outcome="failed", band=score.band).inc()
            log.warning("risk_shadow.save_failed", error_type=type(exc).__name__)
            return
        metrics.RISK_SHADOW.labels(outcome="saved", band=score.band).inc()

    async def drain(self) -> None:
        """Wait for pending saves (shutdown and tests)."""
        if self.pending:
            await asyncio.gather(*list(self.pending), return_exceptions=True)
