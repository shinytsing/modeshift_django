"""Contracts for the integrated AI test generation and execution gates."""

import json

import pytest

from apps.tools.services.testcase_pipeline import (
    evaluate_case_document,
    evaluate_execution_report,
    save_case_record,
)


GOOD_AUTO = """# 自动化用例
### AUTO-API-001：健康检查
**执行通道**：api
**前置条件**：服务已启动。
**测试步骤**：
1. 发送 GET /health/。
**自动化断言**：
1. 状态码为 200。
"""


@pytest.mark.ai_eval
def test_automation_document_passes_shared_quality_gate():
    result = evaluate_case_document(GOOD_AUTO)
    assert result["passed"] is True
    assert result["case_count"] == 1
    assert result["score"] == 100


@pytest.mark.ai_eval
def test_incomplete_document_is_rejected_by_shared_quality_gate():
    result = evaluate_case_document("### AUTO-API-001：不完整\n**执行通道**：api\n")
    assert result["passed"] is False
    assert any("前置条件" in issue for issue in result["issues"])


@pytest.mark.ai_eval
def test_case_catalog_is_atomic_and_reviewable(tmp_path):
    quality = evaluate_case_document(GOOD_AUTO)
    case_id = save_case_record(tmp_path, content=GOOD_AUTO, requirement="健康检查", model_id="test", quality=quality)
    records = json.loads((tmp_path / "case_catalog.json").read_text(encoding="utf-8"))
    assert records[0]["id"] == case_id
    assert records[0]["quality"]["passed"] is True


@pytest.mark.ai_eval
@pytest.mark.parametrize(
    "report, passed",
    [
        ({"summary": {"total": 1, "passed": 1, "failed": 0, "skipped": 0}}, True),
        ({"summary": {"total": 1, "passed": 0, "failed": 1, "skipped": 0}}, False),
        ({"summary": {"total": 0, "passed": 0, "failed": 0, "skipped": 0}}, False),
    ],
)
def test_system_gate_requires_real_execution_evidence(report, passed):
    assert evaluate_execution_report(report)["passed"] is passed
