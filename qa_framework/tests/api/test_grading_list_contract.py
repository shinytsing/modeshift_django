"""金路径 1：只读列表接口的鉴权与响应契约。

覆盖：/api/grading/submissions/（DRF ModelViewSet list）
断言三层：HTTP 状态 -> 响应 schema -> 业务语义（只返回自己的数据）
"""

from __future__ import annotations

import pytest

from tests.endpoints import GRADING_SUBMISSIONS
from tests.factories import HomeworkSubmissionFactory
from tests.utils.schema import assert_json_schema

pytestmark = [pytest.mark.smoke, pytest.mark.contract]

PAGINATED_LIST_SCHEMA = {
    "type": "object",
    "required": ["count", "results"],
    "properties": {
        "count": {"type": "integer", "minimum": 0},
        "next": {"type": ["string", "null"]},
        "previous": {"type": ["string", "null"]},
        "results": {"type": "array"},
    },
}

SUBMISSION_ITEM_SCHEMA = {
    "type": "object",
    "required": ["id", "status", "file_type", "task_id", "status_display"],
    "properties": {
        "id": {"type": "integer"},
        "status": {"type": "string"},
        "file_type": {"type": "string"},
        "task_id": {"type": "string", "minLength": 1},
        "status_display": {"type": "string", "minLength": 1},
        "questions": {"type": "array"},
    },
}


def test_未登录访问列表被拒绝(client_anon):
    """鉴权边界：未登录不能读列表。

    注意：DRF 在 session 认证下对未认证请求返回 403 而非 401（RFC 允许两者）。
    断言用「in (401, 403)」而不是硬写 401 —— 写死 401 会在换了认证类后假红。
    """
    result = client_anon.get(GRADING_SUBMISSIONS)

    assert result.status in (401, 403), f"期望被拒绝，实际 {result.status}: {result.payload!r}"
    assert "detail" in result.payload, "拒绝响应应带可读原因，便于前端提示"


def test_登录后列表返回分页结构且只含自己的数据(auth_client, user, other_user):
    mine = HomeworkSubmissionFactory(user=user)
    HomeworkSubmissionFactory(user=other_user)

    result = auth_client.get(GRADING_SUBMISSIONS)

    assert result.status == 200
    assert_json_schema(result.payload, PAGINATED_LIST_SCHEMA)
    assert result.payload["count"] == 1, "列表未按当前用户隔离"
    first = result.payload["results"][0]
    assert_json_schema(first, SUBMISSION_ITEM_SCHEMA)
    assert first["id"] == mine.pk
    assert first["task_id"] == mine.task_id
