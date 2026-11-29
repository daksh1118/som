"""Event contracts for the Kafka/Redpanda topics (specification §Caching, messaging, search).

Events carry identifiers only (no clinical content). Consumers fetch what they need.
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Topic(StrEnum):
    """Topics."""

    ORDER_DRAFTED = "med.order.drafted"
    DISPENSED = "med.dispensed"
    LAB_RESULTED = "lab.resulted"
    ALLERGY_UPDATED = "allergy.updated"
    CHECK_COMPLETED = "check.completed"


#: Topics that trigger a background recheck of the patient's active list (S1).
RECHECK_TOPICS = frozenset({Topic.DISPENSED, Topic.LAB_RESULTED, Topic.ALLERGY_UPDATED})


class Event(BaseModel):
    """An inbound event (FHIR Subscription notification relayed to Kafka)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    topic: Topic
    tenant_id: str
    patient_ref: str = Field(pattern=r"^Patient/[A-Za-z0-9\-.]{1,64}$")
    resource_ref: str | None = None
    occurred_at: dt.datetime


class CheckCompleted(BaseModel):
    """Outbound result of a background recheck."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    topic: Topic = Topic.CHECK_COMPLETED
    tenant_id: str
    patient_ref: str
    check_id: str
    cause_event_id: str
    #: True only if there are new or worsened findings (the notification rule).
    notify: bool
    new_or_worsened: tuple[str, ...] = ()
    baseline_known: bool = True
    occurred_at: dt.datetime
