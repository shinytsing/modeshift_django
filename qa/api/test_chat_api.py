"""聊天室 API 契约：requests 实现的 happy path 与 error path。

遵循 AGENTS.md。契约来自本地真实请求探测，不是从代码推测：
- 创建房间 ``POST /tools/api/chat/create-room/`` 需要登录 + CSRF（form 表单）。
- 发消息 / 读消息端点 ``@csrf_exempt`` + ``@login_required``。
- 所有状态断言写精确值，不接收宽泛状态码列表。

QA 用户邮箱沿用 ``new_qa_credentials()`` 命名空间，由 ``qa_user_cleanup``
精确删除；ChatRoom.user1 / ChatMessage.sender 为 CASCADE，用户删除时一并清理。
"""

from __future__ import annotations

from uuid import uuid4

import allure
import pytest
import requests

from qa.api.clients.auth import AuthApi
from qa.api.clients.transport import ApiTransport
from qa.support.auth import auth_mutations_are_allowed, new_qa_credentials

MAX_RESPONSE_SECONDS = 3.0  # 与 ApiTransport.timeout 一致


@pytest.fixture
def chat_user(auth_api: AuthApi, qa_user_cleanup, base_url: str) -> str:
    """注册并显式登录一个可清理的本地 QA 用户，返回 username。"""
    if not auth_mutations_are_allowed(base_url):
        pytest.skip("聊天室接口受登录保护；当前只支持本机创建和清理 QA 用户")
    credentials = new_qa_credentials()
    qa_user_cleanup(credentials.email)
    username = credentials.email.split("@")[0]
    with allure.step("注册并登录聊天室 QA 用户"):
        assert auth_api.register_json(username, credentials.password, credentials.email).status_code == 200
        assert auth_api.login_json(username, credentials.password).status_code == 200
    return username


@pytest.fixture
def chat_room(api_transport: ApiTransport, chat_user: str) -> str:
    """通过带 CSRF 的表单创建独立房间；房间 ID 由唯一名称派生。"""
    room_name = f"qa-chat-{uuid4().hex[:12]}"
    token = api_transport.session.cookies.get("csrftoken")
    assert token, "登录会话必须提供 csrftoken"
    response = api_transport.post(
        "/tools/api/chat/create-room/",
        data={"room_name": room_name, "csrfmiddlewaretoken": token},
        headers={"Referer": api_transport.url("/tools/chat/")},
    )
    assert response.status_code == 200
    return response.json()["room_id"]


def _assert_fast(response: requests.Response) -> None:
    assert response.elapsed.total_seconds() < MAX_RESPONSE_SECONDS


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室创建与房间列表")
@pytest.mark.api
@pytest.mark.e2e
def test_create_room_returns_exact_contract(api_transport: ApiTransport, chat_user: str) -> None:
    room_name = f"qa-chat-{uuid4().hex[:12]}"
    token = api_transport.session.cookies.get("csrftoken")
    with allure.step("带 CSRF 创建聊天室"):
        response = api_transport.post(
            "/tools/api/chat/create-room/",
            data={"room_name": room_name, "csrfmiddlewaretoken": token},
            headers={"Referer": api_transport.url("/tools/chat/")},
        )
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("application/json")
    _assert_fast(response)
    assert response.json() == {
        "success": True,
        "room_id": room_name,
        "message": "聊天室创建成功",
    }


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室创建与房间列表")
@pytest.mark.api
@pytest.mark.e2e
def test_active_rooms_lists_the_created_room(api_transport: ApiTransport, chat_room: str) -> None:
    with allure.step("读取活跃聊天室列表"):
        response = api_transport.get("/tools/api/chat/active-rooms/")
    assert response.status_code == 200
    _assert_fast(response)
    payload = response.json()
    assert payload["success"] is True
    assert isinstance(payload["rooms"], list)
    room = next(item for item in payload["rooms"] if item["room_id"] == chat_room)
    assert set(room) == {
        "room_id",
        "room_name",
        "participants_count",
        "last_message",
        "created_at",
        "updated_at",
    }
    assert room["room_name"] == chat_room.replace("-", " ").title()
    assert room["participants_count"] == 1
    assert set(room["last_message"]) == {"content", "created_at", "sender"}
    assert room["last_message"]["content"] == ""
    assert room["last_message"]["created_at"] is None
    assert room["last_message"]["sender"] is None


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室消息收发")
@pytest.mark.api
@pytest.mark.e2e
def test_send_message_and_read_back(api_transport: ApiTransport, chat_room: str, chat_user: str) -> None:
    """回归用例：发消息后必须能读回同一条消息。

    本地探测发现：单人房间（user2 为空）读消息返回 500
    ``获取消息失败: 'NoneType' object has no attribute 'id'``；
    根因是 get_chat_messages_api 把 other_user=None 传给
    ChatMessage.is_read_by_user()，后者访问 user.id。
    """
    with allure.step("发送一条文本消息"):
        sent = api_transport.post(f"/tools/api/chat/{chat_room}/send/", json={"content": f"hello-{uuid4().hex[:8]}"})
    assert sent.status_code == 200
    _assert_fast(sent)
    message = sent.json()["message"]
    assert set(message) == {"id", "sender", "content", "message_type", "created_at", "is_own", "is_read"}
    assert isinstance(message["id"], int)
    assert message["sender"] == chat_user
    assert message["message_type"] == "text"
    assert message["is_own"] is True
    assert message["is_read"] is False

    with allure.step("读取消息列表并校验刚发送的消息"):
        listing = api_transport.get(f"/tools/api/chat/{chat_room}/messages/")
    assert listing.status_code == 200
    _assert_fast(listing)
    body = listing.json()
    assert body["success"] is True
    assert body["room_id"] == chat_room
    stored = next(item for item in body["messages"] if item["id"] == message["id"])
    assert stored["content"] == message["content"]
    assert stored["is_own"] is True


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室参与者")
@pytest.mark.api
@pytest.mark.e2e
def test_participants_contract(api_transport: ApiTransport, chat_room: str, chat_user: str) -> None:
    with allure.step("读取房间参与者"):
        response = api_transport.get(f"/tools/api/chat/{chat_room}/participants/")
    assert response.status_code == 200
    _assert_fast(response)
    data = response.json()["data"]
    assert data["room_id"] == chat_room
    assert data["status"] == "活跃"
    assert len(data["participants"]) == 1
    assert data["participants"][0]["username"] == chat_user


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室生命周期")
@pytest.mark.api
@pytest.mark.e2e
def test_end_room_blocks_reads_and_writes(api_transport: ApiTransport, chat_room: str) -> None:
    with allure.step("结束聊天室"):
        ended = api_transport.post(f"/tools/api/chat/{chat_room}/end/")
    assert ended.status_code == 200
    assert ended.json() == {"success": True, "message": "聊天室已结束"}

    with allure.step("已结束房间拒绝读取"):
        read = api_transport.get(f"/tools/api/chat/{chat_room}/messages/")
    assert read.status_code == 410
    assert read.json()["room_ended"] is True

    with allure.step("已结束房间拒绝发送"):
        write = api_transport.post(f"/tools/api/chat/{chat_room}/send/", json={"content": "after end"})
    assert write.status_code == 410
    assert write.json()["room_ended"] is True


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室错误路径")
@pytest.mark.api
@pytest.mark.e2e
def test_create_room_without_csrf_is_rejected(api_transport: ApiTransport, chat_user: str) -> None:
    with allure.step("不带 CSRF token 提交创建房间表单"):
        response = api_transport.post("/tools/api/chat/create-room/", data={"room_name": "no-csrf-room"})
    assert response.status_code == 403
    assert response.headers["Content-Type"].startswith("text/html")


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室错误路径")
@pytest.mark.api
@pytest.mark.smoke
def test_anonymous_message_read_is_redirected_to_login(http_session: requests.Session, base_url: str) -> None:
    with allure.step("匿名读取聊天消息"):
        response = http_session.get(
            f"{base_url}/tools/api/chat/qa-anonymous-room/messages/",
            allow_redirects=False,
            timeout=3.0,
        )
    assert response.status_code == 302
    # 本项目 LOGIN_URL="/"，未登录的 API 请求被导向首页并携带 next 参数。
    assert response.headers["Location"] == "/?next=/tools/api/chat/qa-anonymous-room/messages/"


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室错误路径")
@pytest.mark.api
@pytest.mark.e2e
def test_send_rejects_empty_content(api_transport: ApiTransport, chat_room: str) -> None:
    response = api_transport.post(f"/tools/api/chat/{chat_room}/send/", json={"content": "   "})
    assert response.status_code == 400
    assert response.json() == {"success": False, "error": "消息内容不能为空"}


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室错误路径")
@pytest.mark.api
@pytest.mark.e2e
def test_send_rejects_duplicate_content_within_one_second(api_transport: ApiTransport, chat_room: str) -> None:
    content = f"dup-{uuid4().hex[:8]}"
    assert api_transport.post(f"/tools/api/chat/{chat_room}/send/", json={"content": content}).status_code == 200
    duplicate = api_transport.post(f"/tools/api/chat/{chat_room}/send/", json={"content": content})
    assert duplicate.status_code == 429
    assert duplicate.json() == {"success": False, "error": "消息发送过于频繁，请稍后再试"}


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室错误路径")
@pytest.mark.api
@pytest.mark.e2e
@pytest.mark.parametrize(
    ("method", "path_suffix"),
    [("get", "messages/"), ("post", "send/")],
    ids=["unknown-room-read", "unknown-room-send"],
)
def test_unknown_room_returns_404(api_transport: ApiTransport, chat_user: str, method: str, path_suffix: str) -> None:
    path = f"/tools/api/chat/qa-no-such-room-{uuid4().hex[:8]}/{path_suffix}"
    response = getattr(api_transport, method)(path, json={"content": "x"}) if method == "post" else api_transport.get(path)
    assert response.status_code == 404
    assert response.json() == {"success": False, "error": "聊天室不存在"}


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室错误路径")
@pytest.mark.api
@pytest.mark.e2e
def test_non_participant_cannot_read_or_send(
    api_transport: ApiTransport, chat_room: str, base_url: str, qa_user_cleanup
) -> None:
    """第二个登录用户不是房间参与者时必须被拒绝。"""
    credentials = new_qa_credentials()
    qa_user_cleanup(credentials.email)
    other = requests.Session()
    other.headers.update({"User-Agent": "qatoolbox-qa-suite/1.0"})
    try:
        username = credentials.email.split("@")[0]
        assert (
            other.post(
                f"{base_url}/users/api/register/",
                json={"username": username, "password": credentials.password, "email": credentials.email},
                timeout=3.0,
            ).status_code
            == 200
        )
        assert (
            other.post(
                f"{base_url}/users/api/login/",
                json={"username": username, "password": credentials.password},
                timeout=3.0,
            ).status_code
            == 200
        )
        read = other.get(f"{base_url}/tools/api/chat/{chat_room}/messages/", timeout=3.0)
        assert read.status_code == 403
        assert read.json()["error"] == "您没有权限访问此聊天室"
        send = other.post(f"{base_url}/tools/api/chat/{chat_room}/send/", json={"content": "intruder"}, timeout=3.0)
        assert send.status_code == 403
        assert send.json()["error"] == "您没有权限在此聊天室发送消息"
    finally:
        other.close()


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室错误路径")
@pytest.mark.api
@pytest.mark.e2e
@pytest.mark.parametrize(
    ("method", "path_suffix"),
    [("get", "send/"), ("post", "messages/")],
    ids=["read-method-on-send", "write-method-on-read"],
)
def test_method_boundaries_are_enforced(api_transport: ApiTransport, chat_room: str, method: str, path_suffix: str) -> None:
    path = f"/tools/api/chat/{chat_room}/{path_suffix}"
    response = api_transport.get(path) if method == "get" else api_transport.post(path, json={"content": "x"})
    assert response.status_code == 405


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("聊天室错误路径")
@pytest.mark.api
@pytest.mark.e2e
def test_legacy_active_rooms_endpoint_contract(api_transport: ApiTransport, chat_room: str) -> None:
    """回归用例：旧版活跃房间端点不应 500。

    本地探测返回 500 ``'ChatRoom' object has no attribute 'participants'``；
    get_active_chat_rooms_api 访问了模型中不存在的 participants 属性。
    """
    response = api_transport.get("/tools/api/chat/active_rooms/")
    assert response.status_code == 200
    _assert_fast(response)
    assert response.json()["success"] is True
