from __future__ import annotations

import json

import pytest
import structlog

from services.common.hashing import pseudonymise
from services.common.logs import REDACTED, PHIFilter, configure_logging, get_logger, scrub_text

KEY = "test-key"


def _run(**event: object) -> dict[str, object]:
    return dict(PHIFilter(KEY)(None, "info", dict(event)))


def test_identifiers_are_pseudonymised() -> None:
    out = _run(event="x", patient_id="P-1", patient_ref="Patient/9", ABHA_Number="12-3456-7890-1234")
    assert out["patient_id"] == "pid:" + pseudonymise("P-1", KEY)
    assert out["patient_ref"] == "pid:" + pseudonymise("Patient/9", KEY)
    assert str(out["ABHA_Number"]).startswith("pid:")


def test_phi_keys_dropped_including_nested() -> None:
    out = _run(event="x", name="Ramesh", meta={"note": "pt has cough", "count": 3}, items=[{"phone": "9876543210"}])
    assert out["name"] == REDACTED
    assert out["meta"] == {"note": REDACTED, "count": 3}
    assert out["items"] == [{"phone": REDACTED}]


@pytest.mark.parametrize(("raw", "placeholder"), [
    ("abha 12-3456-7890-1234 seen", "[ABHA]"),
    ("abha 12345678901234 seen", "[ABHA]"),
    ("addr ramesh.k@abdm", "[ABHA-ADDR]"),
    ("mail a.b@example.org", "[EMAIL]"),
    ("call +91 9876543210", "[PHONE]"),
    ("call 09876543210", "[PHONE]"),
])
def test_scrub_patterns(raw: str, placeholder: str) -> None:
    assert placeholder in scrub_text(raw)


def test_scrub_leaves_clinical_numbers() -> None:
    assert scrub_text("eGFR 28 mL/min, dose 500 mg") == "eGFR 28 mL/min, dose 500 mg"


def test_event_message_scrubbed_and_none_identifier_kept() -> None:
    out = _run(event="lookup for 9876543210", patient_id=None, count=2)
    assert out["event"] == "lookup for [PHONE]"
    assert out["patient_id"] is None
    assert out["count"] == 2


def test_configure_logging_emits_json_without_phi(capsys: pytest.CaptureFixture[str]) -> None:
    structlog.reset_defaults()
    configure_logging("INFO", json_output=True, hash_key=KEY)
    get_logger("t").info("check.done", patient_id="P-1", name="Sita", n=1)
    line = capsys.readouterr().out.strip().splitlines()[-1]
    doc = json.loads(line)
    assert doc["event"] == "check.done"
    assert doc["name"] == REDACTED
    assert "P-1" not in line
    assert doc["level"] == "info"
    structlog.reset_defaults()


def test_configure_console_mode() -> None:
    configure_logging("DEBUG", json_output=False, hash_key=KEY)
    structlog.reset_defaults()
