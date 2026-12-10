"""Execute the API case declared in the generated lunch case file."""

from __future__ import annotations

from pathlib import Path

import pytest

from qa.ai_eval.generated_case import load_cases, validate_cases


CASE_FILE = Path(__file__).resolve().parents[1] / "generated" / "cases" / "lunch-recommendation.yaml"


@pytest.mark.api
@pytest.mark.e2e
def test_generated_lunch_api_case_runs(api_transport):
    cases = load_cases(CASE_FILE)
    assert validate_cases(cases) == []
    case = next(item for item in cases if item["id"] == "LUNCH-API-001")

    response = api_transport.post(case["path"], json=case["request"])

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["recommendation"]["food"]["name"]
    assert body["recommendation"]["food"]["description"]
