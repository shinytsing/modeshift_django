"""错误码契约（对应 03-用例设计 第 5 节）。

关注的不是「返回了几几几」，而是「错误响应有没有把内部实现泄露出去」。

缺陷 F4：user_id 不存在时 get_object_or_404 抛 Http404，被 except Exception 吞掉，
返回 500 + "No User matches the given query."（ORM 原文）。
这个模式在 grading 域也出现（BUG-001），说明是系统性问题，不是个例。
"""

from __future__ import annotations

import pytest

from tests.endpoints import ADMIN_USER_PAGE, admin_change_status
from tests.factories import UserFactory

pytestmark = [pytest.mark.contract, pytest.mark.django_db]

# 不允许出现在任何客户端可见响应里的内部痕迹
LEAK_MARKERS = [
    "matches the given query",
    "Traceback",
    "django.db",
    "sqlite3",
    "constraint failed",
    "IntegrityError",
    "OperationalError",
]


def _assert_no_internal_leak(text: str, context: str) -> None:
    lowered = text.lower()
    for marker in LEAK_MARKERS:
        assert marker.lower() not in lowered, f"[{context}] 响应泄露内部实现痕迹 {marker!r}: {text[:300]}"


# --- 资源不存在（缺陷 F4）---------------------------------------------------
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="缺陷 F4：views.py:352 的 get_object_or_404 抛 Http404，"
    "被 376 行的 except Exception 捕获转成 500，且把 ORM 原文返回给客户端",
)
def test_不存在的用户应返回404且不泄露ORM信息(admin_client):
    result = admin_client.post_json(admin_change_status(999999), {"status": "banned"})

    assert result.status == 404, f"资源不存在应 404，实际 {result.status}，body={result.text[:200]}"
    _assert_no_internal_leak(result.text, "不存在用户")


# --- 正常错误响应也不应泄露 -------------------------------------------------
def test_正常成功响应不含内部痕迹(admin_client):
    """对照组：证明 LEAK_MARKERS 检查本身不会误报。"""
    target = UserFactory()

    result = admin_client.post_json(admin_change_status(target.pk), {"status": "banned"})

    assert result.status == 200
    _assert_no_internal_leak(result.text, "成功响应")


# --- 错误响应必须是 JSON ----------------------------------------------------
def test_管理API的拒绝响应应是JSON而非HTML(client_anon):
    """匿名调管理 API，期望拿到机器可读的响应。

    实然：302 + 空 body（跳转）。至少不能是 HTML 页面 ——
    前端 fetch 会尝试解析 HTML 并报 SyntaxError。
    """
    target = UserFactory()

    result = client_anon.post_json(admin_change_status(target.pk), {"status": "banned"})

    if result.status == 302:
        pytest.xfail("缺陷 F3：拒绝响应是 302 跳转，body 为空，不是 JSON 错误体")

    assert isinstance(result.payload, dict), f"错误响应应是 JSON，实际类型 {type(result.payload).__name__}"
    assert result.status in (401, 403)


# --- 404 页面本身 -----------------------------------------------------------
def test_不存在的路径返回404(client_anon):
    result = client_anon.get("/users/admin/this-does-not-exist/")

    assert result.status == 404, f"未注册路径应 404，实际 {result.status}"


# --- 方法不允许 -------------------------------------------------------------
def test_用GET调POST专用接口应被拒绝(admin_client):
    """GET 打到只接受 POST 的接口，应 405，而不是 500 或静默成功。"""
    target = UserFactory()

    result = admin_client.get(admin_change_status(target.pk))

    assert result.status in (405, 302), f"方法不允许应 405（或按登录态跳转），实际 {result.status}"
    assert result.status != 500
