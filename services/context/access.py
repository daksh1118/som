"""Care-relationship resolution for ABAC (assumption A15; decision pending, ADR-0008).

* :class:`FhirCareTeamResolver` (default, required in production): the caller's SMART
  ``fhirUser`` must be a participant of an *active* CareTeam whose subject is the patient.
* :class:`FacilityResolver` (development/test only): facility match is enough.

Both return the attributes :func:`services.common.auth.can_access_patient` needs. A
failure to resolve raises ``DependencyUnavailableError``. The workflow then refuses to
read stored patient data and degrades to a drafts-only check.
"""

from __future__ import annotations

from typing import Any, Protocol

from services.common.auth import PatientAccessContext, Principal
from services.context.fhir_client import FHIRClient
from services.context.mapping import facility_of

Resource = dict[str, Any]


def _id_part(ref: str | None) -> str:
    return (ref or "").rsplit("/", 1)[-1]


class CareRelationshipResolver(Protocol):
    """Builds the ABAC context for (caller, patient)."""

    async def resolve(self, principal: Principal, patient_ref: str, patient: Resource) -> PatientAccessContext:
        """ABAC attributes of the patient relative to the caller."""
        ...


class FhirCareTeamResolver:
    """Care team members of active CareTeams for the patient."""

    def __init__(self, fhir: FHIRClient) -> None:
        self._fhir = fhir

    async def resolve(self, principal: Principal, patient_ref: str, patient: Resource) -> PatientAccessContext:
        """Search active CareTeams; members are matched to ``principal.fhir_user``."""
        teams = await self._fhir.search("CareTeam", {"patient": patient_ref, "status": "active"})
        members = {
            str((p.get("member") or {}).get("reference"))
            for t in teams.resources
            for p in t.get("participant", []) or []
            if (p.get("member") or {}).get("reference")
        }
        team = frozenset({principal.user_id}) if principal.fhir_user and principal.fhir_user in members else frozenset()
        return PatientAccessContext(
            tenant_id=principal.tenant_id, facility_id=_id_part(facility_of(patient)), care_team_user_ids=team
        )


class FacilityResolver:
    """DEVELOPMENT ONLY: any clinician of the patient's facility has a care relationship."""

    async def resolve(self, principal: Principal, patient_ref: str, patient: Resource) -> PatientAccessContext:
        """Facility match only."""
        return PatientAccessContext(
            tenant_id=principal.tenant_id,
            facility_id=_id_part(facility_of(patient)),
            care_team_user_ids=frozenset({principal.user_id}),
        )
