"""金路径 2：写接口的「参数校验失败」契约。

选 upload 而不是 submissions 的 create，原因写在这里（面试时会问）：
- upload 是纯 serializer 校验 + 早返回，参数不合法时不会触达 OCR / LLM / Celery，
  断言是确定性的，不依赖任何外部能力。
- ModelViewSet.create 会真的落库并可能触发异步任务，不适合做「校验失败」的示范。

覆盖：POST /api/grading/submissions/upload/
"""

from __future__ import annotations

import pytest

from tests.endpoints import GRADING_SUBMISSION_UPLOAD
from tests.utils.schema import assert_error_envelope

pytestmark = [pytest.mark.smoke, pytest.mark.contract]


def test_缺少必填文件返回400且指明字段(auth_client):
    result = auth_client.post_form(GRADING_SUBMISSION_UPLOAD, {})

    assert result.status == 400, f"缺必填参数应 400，实际 {result.status}: {result.payload!r}"
    assert_error_envelope(result.payload)
    assert result.payload.get("success") is False
    assert "file" in result.payload.get("errors", {}), "错误信息必须落到具体字段，否则前端无法定位"


def test_缺少文件时不产生任何落库(auth_client, user):
    """反向断言：校验失败不应该有副作用。这条比「返回 400」更值钱。"""
    from apps.grading.models import HomeworkSubmission

    before = HomeworkSubmission.objects.filter(user=user).count()
    auth_client.post_form(GRADING_SUBMISSION_UPLOAD, {})
    after = HomeworkSubmission.objects.filter(user=user).count()

    assert after == before, "参数校验失败却写入了数据库"


def test_未登录不能调写接口(client_anon):
    result = client_anon.post_form(GRADING_SUBMISSION_UPLOAD, {})

    assert result.status in (401, 403), f"未登录写接口应被拒绝，实际 {result.status}"
