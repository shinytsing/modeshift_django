"""Schema gate for the first generated API/UI case set."""

from pathlib import Path

import pytest

from qa.ai_eval.generated_case import load_cases, validate_cases


CASE_FILE = Path(__file__).resolve().parents[1] / "generated" / "cases" / "lunch-recommendation.yaml"


@pytest.mark.ai_eval
def test_lunch_generated_cases_pass_schema_gate():
    cases = load_cases(CASE_FILE)
    assert [case["id"] for case in cases] == ["LUNCH-API-001", "LUNCH-UI-001"]
    assert validate_cases(cases) == []


@pytest.mark.ai_eval
@pytest.mark.parametrize(
    "case, expected",
    [
        ({"id": "X", "title": "x", "type": "api", "steps": [], "assertions": []}, "needs at least one step"),
        ({"id": "X", "title": "x", "type": "api", "steps": [{"action": "click"}], "assertions": ["ok"]}, "invalid HTTP method"),
    ],
)
def test_generated_case_errors_are_actionable(case, expected):
    assert any(expected in issue for issue in validate_cases([case]))
