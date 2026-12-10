"""金路径 3：资源级越权边界。

DRF ModelViewSet 的 detail 路由共用 get_queryset()，本项目在那里做了 user 过滤，
所以别人的资源表现为 404（而不是 403）。这两种实现都算安全，但语义不同：
- 403：我知道这个资源存在，但不给你看（泄露存在性）
- 404：在你眼里它就不存在（更安全）

用例断言「必须是 404」，并在 docstring 记录原因，避免后续有人「优化成 403」时无声回归。
"""

from __future__ import annotations

import pytest

from tests.endpoints import submission_detail
from tests.factories import HomeworkSubmissionFactory

pytestmark = [pytest.mark.smoke, pytest.mark.permission]


def test_不能读取他人的作业详情(auth_client, other_user):
    others = HomeworkSubmissionFactory(user=other_user)

    result = auth_client.get(submission_detail(others.pk))

    assert result.status == 404, (
        f"越权读取应表现为资源不存在(404)，实际 {result.status}: {result.payload!r}"
    )


def test_管理员也不能绕过用户隔离读他人作业(admin_client, other_user):
    """管理员页面走的是 admin 路由；API 侧仍按 user 隔离，不应因 is_staff 放开。"""
    others = HomeworkSubmissionFactory(user=other_user)

    result = admin_client.get(submission_detail(others.pk))

    assert result.status == 404, f"API 层不允许 is_staff 直读他人数据，实际 {result.status}"


def test_本人可以读取自己的详情(auth_client, user):
    """对照组：证明 404 来自隔离逻辑，而不是路由写错了。"""
    mine = HomeworkSubmissionFactory(user=user)

    result = auth_client.get(submission_detail(mine.pk))

    assert result.status == 200
    assert result.payload["id"] == mine.pk
