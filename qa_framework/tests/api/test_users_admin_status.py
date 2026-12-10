"""管理员改状态的等价类、迁移矩阵、时间边界（对应 03-用例设计 第 3 节）。

缺陷 F2：status 无白名单校验，任意字符串原样写库（views.py:349-364）。
缺陷 F5：suspended 到期后 status 字段不回落到 active，与 is_active 属性矛盾。
缺陷 F6：deleted -> active 无任何限制。
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.users.models import UserStatus
from tests.endpoints import admin_change_status
from tests.factories import UserFactory

pytestmark = [pytest.mark.business, pytest.mark.django_db]

VALID_STATUSES = ["active", "suspended", "banned", "deleted"]


# --- 有效等价类 -------------------------------------------------------------
@pytest.mark.parametrize("target_status", VALID_STATUSES)
def test_合法状态可以写入(admin_client, target_status):
    target = UserFactory()

    result = admin_client.post_json(admin_change_status(target.pk), {"status": target_status, "reason": "用例"})

    assert result.status == 200, f"合法状态 {target_status} 应成功: {result.status} {result.payload!r}"
    assert result.payload.get("success") is True
    assert UserStatus.objects.get(user=target).status == target_status


# --- 无效等价类（缺陷 F2）---------------------------------------------------
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="缺陷 F2：views.py:356 直接 user_status.status = status，"
    "Django save() 不校验 choices，非法值原样入库",
)
@pytest.mark.parametrize(
    "bad_status, label",
    [
        ("totally_invalid_value", "完全非法"),
        ("ACTIVE", "大小写错误"),
        (" active", "首尾空格"),
        ("", "空字符串"),
    ],
)
def test_非法状态应被拒绝(admin_client, bad_status, label):
    target = UserFactory()

    result = admin_client.post_json(admin_change_status(target.pk), {"status": bad_status})

    assert result.status == 400, f"[{label}] 非法状态应 400，实际 {result.status} {result.payload!r}"
    assert UserStatus.objects.get(user=target).status == "active", f"[{label}] 非法值被写入了数据库"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="缺陷 F2 第二症状：缺 status 键时 status=None 直接落库，"
    "触发 NOT NULL 约束，返回 500 且把 'NOT NULL constraint failed: users_userstatus.status' 透给客户端",
)
def test_缺少status字段应被拒绝(admin_client):
    """边界：JSON 里完全没有 status 键。

    应然：400 + 字段级错误。
    实然：500 + 数据库约束名。这属于「把内部实现泄露给客户端」，
    攻击者可据此推断表结构与字段名。
    """
    target = UserFactory()

    result = admin_client.post_json(admin_change_status(target.pk), {"reason": "只给原因"})

    assert result.status == 400, f"缺 status 应 400，实际 {result.status} {result.payload!r}"
    assert "constraint" not in result.text.lower(), "错误响应泄露了数据库约束信息"
    assert UserStatus.objects.get(user=target).status == "active"


# --- 时间边界 ---------------------------------------------------------------
def test_设为suspended自动带7天到期时间(admin_client):
    target = UserFactory()

    before = timezone.now()
    admin_client.post_json(admin_change_status(target.pk), {"status": "suspended"})
    after = timezone.now()

    st = UserStatus.objects.get(user=target)
    assert st.suspended_until is not None, "暂停状态必须写入到期时间，否则永远不解除"
    expected_min = before + timedelta(days=7) - timedelta(minutes=1)
    expected_max = after + timedelta(days=7) + timedelta(minutes=1)
    assert expected_min <= st.suspended_until <= expected_max, (
        f"到期时间应约为 now+7天，实际 {st.suspended_until}"
    )


@pytest.mark.parametrize("target_status", ["active", "banned", "deleted"])
def test_非暂停状态必须清空到期时间(admin_client, target_status):
    """从 suspended 转到其它状态时，suspended_until 必须清空，否则残留脏数据。"""
    target = UserFactory()
    UserStatus.objects.filter(user=target).update(
        status="suspended", suspended_until=timezone.now() + timedelta(days=3)
    )

    admin_client.post_json(admin_change_status(target.pk), {"status": target_status})

    st = UserStatus.objects.get(user=target)
    assert st.status == target_status
    assert st.suspended_until is None, f"切到 {target_status} 后 suspended_until 仍残留：{st.suspended_until}"


# --- 状态机一致性（缺陷 F5）-------------------------------------------------
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="缺陷 F5：is_active 在暂停到期后返回 True，但 status 字段仍是 suspended，"
    "get_status_display() 仍显示「已暂停」，前后端语义不一致",
)
def test_暂停到期后状态应回落为active(admin_client, user):
    """暂停到期是「被动时间事件」，没有定时任务去改字段。

    应然：读取时把已过期的 suspended 视为 active（或由定时任务落库）。
    实然：字段恒为 suspended，只有 is_active 属性偷偷变 True。
    """
    UserStatus.objects.filter(user=user).update(
        status="suspended", suspended_until=timezone.now() - timedelta(days=1)
    )

    st = UserStatus.objects.get(user=user)

    assert st.status == "active", (
        f"暂停已过期，status 应回落 active，实际 {st.status}；"
        f"is_active={st.is_active}，display={st.get_status_display()}"
    )


# --- 迁移矩阵（缺陷 F6）-----------------------------------------------------
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="缺陷 F6：无状态转移矩阵，已软删除的账号可被直接改回 active",
)
def test_已删除账号不得直接恢复为active(admin_client):
    """软删除应不可逆，或必须走独立的恢复流程（留审计）。

    当前实现：任何状态都能直接跳到任何状态，deleted -> active 一步完成，
    UserActionLog 里只留一条「状态从 deleted 变更为 active」，无法区分误操作与恶意恢复。
    """
    target = UserFactory()
    UserStatus.objects.filter(user=target).update(status="deleted")

    result = admin_client.post_json(admin_change_status(target.pk), {"status": "active"})

    assert result.status in (400, 403, 409), (
        f"deleted -> active 应被拒绝，实际 {result.status}，DB={UserStatus.objects.get(user=target).status}"
    )


def test_每次状态变更都写审计日志(admin_client, admin_user):
    """审计是管理端的基本要求，这条必须绿 —— 它是上面几条缺陷的对照基线。"""
    from apps.users.models import UserActionLog

    target = UserFactory()

    admin_client.post_json(admin_change_status(target.pk), {"status": "banned", "reason": "违规"})

    logs = UserActionLog.objects.filter(target_user=target, action="status_change")
    assert logs.count() == 1, f"状态变更应写 1 条审计日志，实际 {logs.count()} 条"
    log = logs.first()
    assert log.admin_user_id == admin_user.pk
    assert "banned" in log.details
