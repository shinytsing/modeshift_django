"""金路径 4：业务主流程 —— 造数据 -> 调接口 -> 断言数据库状态流转。

这里选「作业状态查询」作为主流程，因为它有一条明确的状态机：
pending -> ocr_processing -> matching -> grading -> completed / failed。

断言方式：不只看接口返回的 status 字段，还要确认「接口返回的状态 = 数据库里的状态」，
防止视图里做了转换或缓存导致前后端看到的状态不一致。
"""

from __future__ import annotations

import pytest

from apps.grading.models import HomeworkSubmission
from tests.endpoints import submission_status
from tests.factories import HomeworkSubmissionFactory
from tests.utils.schema import assert_json_schema

pytestmark = [pytest.mark.smoke, pytest.mark.business]

STATUS_SCHEMA = {
    "type": "object",
    "required": ["success", "status", "status_display", "progress"],
    "properties": {
        "success": {"const": True},
        "status": {"type": "string"},
        "status_display": {"type": "string", "minLength": 1},
        "progress": {
            "type": "object",
            "required": ["ocr", "matching", "grading"],
            "properties": {
                "ocr": {"type": "boolean"},
                "matching": {"type": "boolean"},
                "grading": {"type": "boolean"},
            },
        },
        "error": {"type": ["string", "null"]},
    },
}


@pytest.mark.parametrize(
    "db_status, expected_progress",
    [
        ("pending", {"ocr": False, "matching": False, "grading": False}),
        ("ocr_processing", {"ocr": False, "matching": False, "grading": False}),
        ("completed", {"ocr": True, "matching": True, "grading": True}),
    ],
)
def test_状态查询与数据库状态一致(auth_client, user, db_status, expected_progress):
    """数据驱动：一条用例覆盖三个状态，新增状态只需加一行参数。"""
    submission = HomeworkSubmissionFactory(
        user=user,
        status=db_status,
        ocr_completed=expected_progress["ocr"],
        matching_completed=expected_progress["matching"],
        grading_completed=expected_progress["grading"],
    )

    result = auth_client.get(submission_status(submission.task_id))

    assert result.status == 200, f"查询失败 {result.status}: {result.payload!r}"
    assert_json_schema(result.payload, STATUS_SCHEMA)

    db_row = HomeworkSubmission.objects.get(pk=submission.pk)
    assert result.payload["status"] == db_row.status, "接口返回状态与落库状态不一致"
    assert result.payload["progress"] == expected_progress


def test_失败状态会把错误原因透出(auth_client, user):
    """error 字段只在 failed 时非空 —— 这是前端展示失败原因的唯一通道。"""
    submission = HomeworkSubmissionFactory(
        user=user, status="failed", error_message="OCR 服务超时"
    )

    result = auth_client.get(submission_status(submission.task_id))

    assert result.status == 200
    assert result.payload["error"] == "OCR 服务超时"
