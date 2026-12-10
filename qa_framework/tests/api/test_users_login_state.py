"""登录分支判定表（对应 03-用例设计 第 2 节）。

核心断言不是「状态码是 200」，而是「**有没有真的建立登录态**」。
因为存在这种陷阱：接口返回 200 success，但 session 里没有 _auth_user_id；
或者返回 403，但 session 已经写进去了。只看状态码会漏掉一半问题。

缺陷 F1：登录接口完全不校验 UserStatus，被封禁/暂停/已删除的账号都能登录成功。
"""

from __future__ import annotations

import pytest

from tests.endpoints import LOGIN_API
from tests.factories import UserFactory

pytestmark = [pytest.mark.smoke, pytest.mark.business, pytest.mark.django_db]

PASSWORD = "Qafw!test123"


def _login(client, username: str, password: str = PASSWORD):
    return client.post_json(LOGIN_API, {"username": username, "password": password})


# --- 正例基线 ---------------------------------------------------------------
def test_正常账号正确密码可以登录(client_anon):
    u = UserFactory(password=PASSWORD, account_status="active")

    result = _login(client_anon, u.username)

    assert result.status == 200, f"正例不应失败: {result.status} {result.payload!r}"
    assert result.payload.get("success") is True
    assert client_anon.is_logged_in, "返回 200 但 session 里没有登录态"


def test_正常账号错误密码被拒绝(client_anon):
    u = UserFactory(password=PASSWORD)

    result = _login(client_anon, u.username, "wrong-password")

    assert result.status == 401, f"密码错误应 401，实际 {result.status}"
    assert result.payload.get("success") is False
    assert not client_anon.is_logged_in, "认证失败却建立了登录态"


# --- 负例：账号状态（缺陷 F1）-----------------------------------------------
@pytest.mark.xfail(
    strict=True,
    # 必须显式限定 AssertionError：写 raises=None 会让任何异常（包括数据库没连上、
    # import 失败）都被当成「已知缺陷」，缺陷就永远查不出来。
    raises=AssertionError,
    reason="缺陷 F1：apps/users/views.py:1245 的 user_login_api 只调 authenticate()，"
    "全程不检查 UserStatus，封禁账号仍可登录",
)
@pytest.mark.parametrize("blocked_status", ["suspended", "banned", "deleted"])
def test_非活跃账号不得登录(client_anon, blocked_status):
    u = UserFactory(password=PASSWORD, account_status=blocked_status)

    result = _login(client_anon, u.username)

    assert result.status in (401, 403), (
        f"账号状态={blocked_status} 应拒绝登录，实际 {result.status} {result.payload!r}"
    )
    assert not client_anon.is_logged_in, (
        f"账号状态={blocked_status} 却被建立了登录态，session={client_anon.session}"
    )


# --- 边界：无 UserStatus 记录的历史用户 -------------------------------------
def test_缺少状态记录的历史账号按正常处理(client_anon):
    """老数据可能没有 UserStatus 行。此时应视为 active，不能因为查不到就拒绝登录。

    这条用来区分「状态校验」和「状态记录缺失」两件事：
    修 F1 时如果写成 `if status.status != "active": reject`，
    会在 UserStatus 不存在时抛 DoesNotExist，把历史用户全部锁死。
    """
    from apps.users.models import UserStatus

    u = UserFactory(password=PASSWORD)
    UserStatus.objects.filter(user=u).delete()

    result = _login(client_anon, u.username)

    assert result.status == 200, f"无状态记录不应导致登录失败: {result.status} {result.payload!r}"
    assert client_anon.is_logged_in


# --- 参数校验 ---------------------------------------------------------------
@pytest.mark.parametrize(
    "payload, label",
    [
        ({}, "两个字段都缺"),
        ({"username": "", "password": ""}, "空字符串"),
        ({"username": "only_user"}, "缺密码"),
    ],
)
def test_缺少必填参数返回400(client_anon, payload, label):
    result = client_anon.post_json(LOGIN_API, payload)

    assert result.status == 400, f"[{label}] 应 400，实际 {result.status} {result.payload!r}"
    assert result.payload.get("success") is False
    assert not client_anon.is_logged_in
