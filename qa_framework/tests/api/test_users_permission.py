"""权限判定表（对应 03-用例设计 第 4 节）。

这个项目是「页面型」权限模型，不是「API 型」：
越权时 `admin_required`（apps/content/views.py:117-134）执行 messages.error + redirect("home")，
返回 302 而不是 403。

对浏览器体验尚可，对 AJAX 是灾难 —— 前端 res.json() 会拿到 HTML 直接崩。
缺陷 F3 记录这一点。

缺陷 F6：Django superuser 进不了业务后台，因为 admin_required 只看 UserRole.role。
"""

from __future__ import annotations

import pytest

from tests.endpoints import ADMIN_CHANGE_STATUS, ADMIN_USER_PAGE, admin_change_status
from tests.factories import UserFactory

pytestmark = [pytest.mark.permission, pytest.mark.django_db]


# --- 匿名 -------------------------------------------------------------------
def test_匿名访问管理页被拦截(client_anon):
    result = client_anon.get(ADMIN_USER_PAGE)

    assert result.status == 302, f"匿名应跳登录，实际 {result.status}"
    assert "next=" in result.headers.get("Location", ""), "跳转应带 next 参数，便于登录后回跳"


def test_匿名调用管理API被拒绝(client_anon):
    target = UserFactory()

    result = client_anon.post_json(admin_change_status(target.pk), {"status": "banned"})

    # 当前实现 302；应然 401 + JSON。断言放宽到「不是成功」，
    # 具体契约问题由 test_users_error_contract.py 单独盯。
    assert result.status != 200, f"匿名不应成功，实际 {result.status}"
    assert result.status in (302, 401, 403)


# --- 普通用户越权（缺陷 F3）-------------------------------------------------
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="缺陷 F3：admin_required 越权时 redirect 到 home，返回 302 HTML；"
    "API 消费者应拿到 403 + JSON",
)
def test_普通用户调用管理API应返回403而非302(auth_client):
    target = UserFactory()

    result = auth_client.post_json(admin_change_status(target.pk), {"status": "banned"})

    assert result.status == 403, (
        f"越权应 403，实际 {result.status}，Location={result.headers.get('Location')}"
    )
    assert isinstance(result.payload, dict), "API 应返回 JSON 而非 HTML"


def test_普通用户越权时数据不被修改(auth_client):
    """比状态码更重要的一条：越权请求不能产生副作用。

    即使返回 302，也必须确认数据库没被改 —— 否则就是「看起来拦住了，其实没拦住」。
    """
    from apps.users.models import UserStatus

    target = UserFactory()

    auth_client.post_json(admin_change_status(target.pk), {"status": "banned"})

    assert UserStatus.objects.get(user=target).status == "active", "越权请求修改了数据"


def test_普通用户访问管理页被拦截(auth_client):
    result = auth_client.get(ADMIN_USER_PAGE)

    assert result.status == 302
    assert result.headers.get("Location", "").rstrip("/") in ("", "http://testserver")


# --- 业务管理员（正例基线）--------------------------------------------------
def test_业务管理员可以访问管理页(admin_client):
    result = admin_client.get(ADMIN_USER_PAGE)

    assert result.status == 200, f"业务管理员应可访问，实际 {result.status}"


def test_业务管理员可以调用管理API(admin_client):
    target = UserFactory()

    result = admin_client.post_json(admin_change_status(target.pk), {"status": "banned"})

    assert result.status == 200
    assert result.payload.get("success") is True


# --- Django 超管（缺陷 F6）--------------------------------------------------
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="缺陷 F6：admin_required 只读 request.user.role.is_admin，"
    "而 UserRole 不会随 create_superuser 自动创建（signals.py 只建 Profile），"
    "导致 is_superuser=True 的用户被挡在业务后台外",
)
def test_Django超管应可访问业务后台(superuser_client):
    """运维用 createsuperuser 建的账号，理应能进业务后台。

    实然：302 -> 首页。必须手工插 UserRole(role='admin') 才能进，
    这是运维容易踩的坑，也是权限模型「两套管理员」的设计缺陷。
    """
    result = superuser_client.get(ADMIN_USER_PAGE)

    assert result.status == 200, (
        f"is_superuser=True 应可访问业务后台，实际 {result.status}，"
        f"Location={result.headers.get('Location')}"
    )
