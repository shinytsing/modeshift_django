"""心动链接 API 契约：完整状态机（等待/匹配/重连/取消/过期/清理/越权）。

遵循 AGENTS.md 与 qa-api-automation skill：
- 契约来自本地真实请求探测，断言精确状态码、JSON 键集合、字段值/类型、响应时间；
- 每个业务风险至少一条 happy path 与一条 error path；
- 只对本地开发库做可清理的状态变更，用户邮箱走 ``qa-e2e-<32hex>@example.invalid``
  命名空间，由 ``qa_user_cleanup`` 精确删除（ChatRoom / HeartLinkRequest 级联清理）。

状态机（来自 apps/tools/legacy_views.py 与 heart_link_matcher.py）：
首次 create → pending；第二个用户 create → 双方 matched 并共用一个 active 房间；
已匹配用户再次 create → reconnect；cancel 只接受 pending；pending 超过 10 分钟 → expired。
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

import allure
import pytest
import requests

from qa.support import real_session
from qa.support.auth import auth_mutations_are_allowed

MAX_RESPONSE_SECONDS = 3.0
CREATE_PATH = "/tools/api/heart_link/create/"
CANCEL_PATH = "/tools/api/heart_link/cancel/"
STATUS_PATH = "/tools/api/heart_link/status/"
CLEANUP_PATH = "/tools/api/heart_link/cleanup/"


@dataclass
class HeartLinkUser:
    username: str
    user_id: int
    email: str
    session: requests.Session

    def post(self, path: str, **kwargs) -> requests.Response:
        return self.session.post(self.session.base_url + path, timeout=3.0, **kwargs)

    def get(self, path: str) -> requests.Response:
        return self.session.get(self.session.base_url + path, timeout=3.0)


def _register_user(base_url: str, qa_user_cleanup) -> HeartLinkUser:
    ident = uuid4().hex
    email = f"qa-e2e-{ident}@example.invalid"
    username = f"qa-hl-{ident[:12]}"
    password = f"QaHl!{ident[:12]}"
    qa_user_cleanup(email)
    session = requests.Session()
    session.headers.update({"User-Agent": "qatoolbox-qa-suite/1.0"})
    session.base_url = base_url  # type: ignore[attr-defined]
    with allure.step(f"注册并登录 {username}"):
        registered = session.post(
            f"{base_url}/users/api/register/",
            json={"username": username, "password": password, "email": email},
            timeout=3.0,
        )
        assert registered.status_code == 200
        user_id = registered.json()["user"]["id"]
        logged_in = session.post(
            f"{base_url}/users/api/login/",
            json={"username": username, "password": password},
            timeout=3.0,
        )
        assert logged_in.status_code == 200
    return HeartLinkUser(username, user_id, email, session)


@pytest.fixture(autouse=True)
def _expire_stale_qa_pending(base_url: str) -> None:
    """每个用例开始前，把**历史 QA 用户**留下的 pending 请求置为过期。

    匹配是全局池子：任何一条别人遗留的 pending 会让本用例第一个 create 直接
    matched，于是 ``matched is False``、重复 create 的 400 全部失真。本地开发库会
    累积这些残留（同一文件里的前一个用例就会留下一条），CI 全新库不会 ——
    但不能靠运气。只动 ``@example.invalid`` 命名空间的 QA 用户，不碰真实数据。
    """
    if not auth_mutations_are_allowed(base_url):
        return
    real_session.run_orm(
        "from apps.tools.models.chat_models import HeartLinkRequest\n"
        "print(HeartLinkRequest.objects.filter(status='pending', requester__email__endswith='@example.invalid')"
        ".update(status='expired'))\n"
    )


@pytest.fixture
def heart_user(base_url: str, qa_user_cleanup) -> HeartLinkUser:
    if not auth_mutations_are_allowed(base_url):
        pytest.skip("心动链接 API 受登录保护；当前只支持本机创建和清理 QA 用户")
    return _register_user(base_url, qa_user_cleanup)


@pytest.fixture
def matched_pair(base_url: str, qa_user_cleanup, heart_user: HeartLinkUser):
    """A 发起等待，B 发起后被立即匹配，返回 (A, B, room_id)。"""
    first = heart_user.post(CREATE_PATH)
    assert first.status_code == 200
    assert first.json()["matched"] is False
    peer = _register_user(base_url, qa_user_cleanup)
    second = peer.post(CREATE_PATH)
    assert second.status_code == 200
    assert second.json()["matched"] is True
    return heart_user, peer, second.json()["room_id"]


def _assert_fast(response: requests.Response) -> None:
    assert response.elapsed.total_seconds() < MAX_RESPONSE_SECONDS


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 创建与等待")
@pytest.mark.api
@pytest.mark.e2e
def test_first_create_returns_waiting_state(heart_user: HeartLinkUser) -> None:
    response = heart_user.post(CREATE_PATH)
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("application/json")
    _assert_fast(response)
    payload = response.json()
    assert set(payload) == {"success", "matched", "request_id", "message"}
    assert payload["success"] is True
    assert payload["matched"] is False
    assert isinstance(payload["request_id"], int) and payload["request_id"] > 0
    assert payload["message"] == "正在等待匹配..."


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 创建与等待")
@pytest.mark.api
@pytest.mark.e2e
def test_duplicate_create_is_rejected(heart_user: HeartLinkUser) -> None:
    assert heart_user.post(CREATE_PATH).status_code == 200
    duplicate = heart_user.post(CREATE_PATH)
    assert duplicate.status_code == 400
    assert duplicate.json() == {
        "success": False,
        "error": "您已有一个正在等待匹配的心动链接请求，请稍后再试或先取消当前请求",
    }


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 状态查询")
@pytest.mark.api
@pytest.mark.e2e
def test_status_without_request_is_not_found(heart_user: HeartLinkUser) -> None:
    response = heart_user.get(STATUS_PATH)
    assert response.status_code == 200
    _assert_fast(response)
    assert response.json() == {"success": True, "status": "not_found", "message": "没有找到请求记录"}


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 状态查询")
@pytest.mark.api
@pytest.mark.e2e
def test_status_reports_pending(heart_user: HeartLinkUser) -> None:
    assert heart_user.post(CREATE_PATH).status_code == 200
    response = heart_user.get(STATUS_PATH)
    assert response.status_code == 200
    assert response.json() == {"success": True, "status": "pending", "message": "正在等待匹配..."}


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 双人匹配")
@pytest.mark.api
@pytest.mark.e2e
def test_two_users_are_matched_into_one_active_room(matched_pair) -> None:
    first, second, room_id = matched_pair
    second_status = second.get(STATUS_PATH).json()
    assert second_status == {
        "success": True,
        "status": "matched",
        "room_id": room_id,
        "matched_user": first.username,
    }
    first_status = first.get(STATUS_PATH).json()
    assert first_status == {
        "success": True,
        "status": "matched",
        "room_id": room_id,
        "matched_user": second.username,
    }

    participants = first.get(f"/tools/api/chat/{room_id}/participants/")
    assert participants.status_code == 200
    data = participants.json()["data"]
    assert data["room_id"] == room_id
    assert data["status"] == "活跃"
    assert sorted(p["username"] for p in data["participants"]) == sorted([first.username, second.username])


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 双人匹配")
@pytest.mark.api
@pytest.mark.e2e
def test_second_create_returns_match_contract(base_url: str, heart_user: HeartLinkUser, qa_user_cleanup) -> None:
    assert heart_user.post(CREATE_PATH).status_code == 200
    peer = _register_user(base_url, qa_user_cleanup)
    response = peer.post(CREATE_PATH)
    assert response.status_code == 200
    _assert_fast(response)
    payload = response.json()
    assert set(payload) == {"success", "matched", "request_id", "room_id", "matched_user", "chat_url", "auto_redirect"}
    assert payload["success"] is True and payload["matched"] is True
    assert payload["matched_user"] == heart_user.username
    assert payload["auto_redirect"] is True
    assert payload["chat_url"] == f"/tools/heart_link/chat/{payload['room_id']}/"


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 重连")
@pytest.mark.api
@pytest.mark.e2e
def test_create_after_match_reconnects_to_the_same_room(matched_pair) -> None:
    first, second, room_id = matched_pair
    response = first.post(CREATE_PATH)
    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "reconnect": True,
        "room_id": room_id,
        "matched_user": second.username,
        "message": "您已有一个活跃的聊天室，正在为您重连...",
    }


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 取消")
@pytest.mark.api
@pytest.mark.e2e
def test_cancel_without_pending_is_404(heart_user: HeartLinkUser) -> None:
    response = heart_user.post(CANCEL_PATH)
    assert response.status_code == 404
    assert response.json() == {"success": False, "error": "没有找到待处理的请求"}


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 取消")
@pytest.mark.api
@pytest.mark.e2e
def test_cancel_pending_then_status_is_cancelled(heart_user: HeartLinkUser) -> None:
    assert heart_user.post(CREATE_PATH).status_code == 200
    cancelled = heart_user.post(CANCEL_PATH)
    assert cancelled.status_code == 200
    assert cancelled.json() == {"success": True, "message": "已取消 1 个匹配请求"}
    assert heart_user.get(STATUS_PATH).json() == {
        "success": True,
        "status": "cancelled",
        "message": "请求已取消",
    }


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 过期")
@pytest.mark.api
@pytest.mark.e2e
def test_expired_pending_is_closed_and_new_request_allowed(heart_user: HeartLinkUser) -> None:
    """10 分钟边界：过期 pending 必须落为 expired，且不阻塞下一次 create。

    回拨 created_at 必须在**独立进程**里对真实库做：进程内
    ``django_db_blocker.unblock()`` 只解除访问限制，连接仍指向 ``test_xxx``，
    改的是测试库，服务端读真实库根本看不到，断言就变成 ``updated == 0``。
    """
    assert heart_user.post(CREATE_PATH).status_code == 200
    updated = real_session.run_orm(
        "from apps.tools.models.chat_models import HeartLinkRequest\n"
        "from django.utils import timezone\n"
        "from datetime import timedelta\n"
        f"print(HeartLinkRequest.objects.filter(requester_id={heart_user.user_id}, status='pending')"
        ".update(created_at=timezone.now() - timedelta(minutes=11)))\n"
    )
    assert updated.strip() == "1", updated

    expired = heart_user.get(STATUS_PATH)
    assert expired.status_code == 200
    assert expired.json() == {"success": True, "status": "expired", "message": "匹配请求已过期"}

    again = heart_user.post(CREATE_PATH)
    assert again.status_code == 200
    assert again.json()["matched"] is False


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 清理")
@pytest.mark.api
@pytest.mark.e2e
def test_cleanup_force_ends_room_and_expires_requests(matched_pair) -> None:
    first, second, room_id = matched_pair
    response = first.post(CLEANUP_PATH, json={"room_id": room_id, "force_end": True})
    assert response.status_code == 200
    assert response.json() == {"success": True, "message": "聊天室已结束", "room_id": room_id}

    participants = first.get(f"/tools/api/chat/{room_id}/participants/")
    assert participants.json()["data"]["status"] == "已结束"
    assert first.get(STATUS_PATH).json()["status"] == "expired"


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 清理")
@pytest.mark.api
@pytest.mark.e2e
def test_cleanup_rejects_non_participant(matched_pair, heart_user: HeartLinkUser, base_url: str, qa_user_cleanup) -> None:
    _, _, room_id = matched_pair
    outsider = _register_user(base_url, qa_user_cleanup)
    response = outsider.post(CLEANUP_PATH, json={"room_id": room_id, "force_end": True})
    assert response.status_code == 403
    assert response.json() == {"success": False, "error": "您没有权限结束此聊天室"}


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 清理")
@pytest.mark.api
@pytest.mark.e2e
def test_cleanup_missing_room_is_404(heart_user: HeartLinkUser) -> None:
    response = heart_user.post(CLEANUP_PATH, json={"room_id": f"qa-missing-{uuid4().hex[:8]}"})
    assert response.status_code == 404
    assert response.json() == {"success": False, "error": "聊天室不存在"}


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 访问控制")
@pytest.mark.api
@pytest.mark.smoke
def test_anonymous_create_is_redirected_to_login(http_session: requests.Session, base_url: str) -> None:
    response = http_session.post(f"{base_url}{CREATE_PATH}", allow_redirects=False, timeout=3.0)
    assert response.status_code == 302
    assert response.headers["Location"] == f"/?next={CREATE_PATH}"


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 访问控制")
@pytest.mark.api
@pytest.mark.e2e
@pytest.mark.parametrize(
    ("method", "path"),
    [("get", CREATE_PATH), ("post", STATUS_PATH)],
    ids=["read-on-create", "write-on-status"],
)
def test_method_boundaries_are_enforced(heart_user: HeartLinkUser, method: str, path: str) -> None:
    response = heart_user.get(path) if method == "get" else heart_user.post(path)
    assert response.status_code == 405


# --------------------------------------------------------------------------- #
# 匹配后的消息链路：用户要求验证「双方进入匹配之后能互相发消息」
# --------------------------------------------------------------------------- #


def _send(user: HeartLinkUser, room_id: str, content: str) -> requests.Response:
    return user.post(f"/tools/api/chat/{room_id}/send/", json={"content": content})


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 匹配后互发消息")
@pytest.mark.api
@pytest.mark.e2e
def test_matched_user_a_message_is_readable_by_b(matched_pair) -> None:
    first, second, room_id = matched_pair
    content = f"from-a-{uuid4().hex[:8]}"
    sent = _send(first, room_id, content)
    assert sent.status_code == 200
    message = sent.json()["message"]
    assert message["content"] == content
    assert message["sender"] == first.username

    received = second.get(f"/tools/api/chat/{room_id}/messages/")
    assert received.status_code == 200
    stored = next(m for m in received.json()["messages"] if m["id"] == message["id"])
    assert stored["content"] == content
    assert stored["sender"] == first.username
    assert stored["is_own"] is False


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 匹配后互发消息")
@pytest.mark.api
@pytest.mark.e2e
def test_matched_user_b_message_is_readable_by_a(matched_pair) -> None:
    first, second, room_id = matched_pair
    content = f"from-b-{uuid4().hex[:8]}"
    sent = _send(second, room_id, content)
    assert sent.status_code == 200
    message = sent.json()["message"]
    assert message["sender"] == second.username

    received = first.get(f"/tools/api/chat/{room_id}/messages/")
    assert received.status_code == 200
    stored = next(m for m in received.json()["messages"] if m["id"] == message["id"])
    assert stored["content"] == content
    assert stored["sender"] == second.username


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 匹配后互发消息")
@pytest.mark.api
@pytest.mark.e2e
def test_both_directions_are_independent(matched_pair) -> None:
    """同一条会话里双向各发一条，双方都应看到两条且 is_own 相反。"""
    first, second, room_id = matched_pair
    a_text = f"a-{uuid4().hex[:8]}"
    b_text = f"b-{uuid4().hex[:8]}"
    assert _send(first, room_id, a_text).status_code == 200
    assert _send(second, room_id, b_text).status_code == 200

    as_first = first.get(f"/tools/api/chat/{room_id}/messages/").json()["messages"]
    as_second = second.get(f"/tools/api/chat/{room_id}/messages/").json()["messages"]
    assert sorted((m["content"], m["sender"], m["is_own"]) for m in as_first) == sorted(
        [(a_text, first.username, True), (b_text, second.username, False)]
    )
    assert sorted((m["content"], m["sender"], m["is_own"]) for m in as_second) == sorted(
        [(a_text, first.username, False), (b_text, second.username, True)]
    )


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 匹配后互发消息")
@pytest.mark.api
@pytest.mark.e2e
def test_outsider_cannot_read_or_write_matched_room(matched_pair, base_url: str, qa_user_cleanup) -> None:
    _, _, room_id = matched_pair
    outsider = _register_user(base_url, qa_user_cleanup)
    read = outsider.get(f"/tools/api/chat/{room_id}/messages/")
    assert read.status_code == 403
    assert read.json()["error"] == "您没有权限访问此聊天室"
    write = _send(outsider, room_id, "intruder")
    assert write.status_code == 403
    assert write.json()["error"] == "您没有权限在此聊天室发送消息"


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("心动链接 - 匹配后互发消息")
@pytest.mark.api
@pytest.mark.e2e
def test_ended_room_blocks_both_users(matched_pair) -> None:
    first, second, room_id = matched_pair
    assert _send(first, room_id, f"before-end-{uuid4().hex[:6]}").status_code == 200
    ended = first.post(CLEANUP_PATH, json={"room_id": room_id, "force_end": True})
    assert ended.status_code == 200

    for user in (first, second):
        read = user.get(f"/tools/api/chat/{room_id}/messages/")
        assert read.status_code == 410
        assert read.json()["room_ended"] is True
        write = _send(user, room_id, f"after-end-{uuid4().hex[:6]}")
        assert write.status_code == 410
        assert write.json()["room_ended"] is True
