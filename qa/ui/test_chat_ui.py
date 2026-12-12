"""聊天室 UI 场景：Playwright 真浏览器验证用户可见结果。

遵循 AGENTS.md。定位器优先 get_by_role / get_by_text / get_by_placeholder，
全部用 web-first 断言，不用固定 sleep；BASE_URL 由 qa/conftest.py 统一提供。

登录态沿用 qa/ui/test_food_randomizer_ui.py 的做法：会话由 qa/support/real_session.py
在独立进程里 force_login 后只把 sessionid 注进浏览器 cookie。不能在本进程建会话——
跑过 django_db 用例后本进程连接已切到 test_xxx，runserver 读真实库看不到。

消息可见性场景通过 send API 写入、再由页面模板渲染 recent_messages 验证，
不依赖本地 runserver 是否具备 WebSocket/ASGI 能力；未验证的部分会在报告中说明。
"""

from __future__ import annotations

import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import allure
import pytest
import requests
from playwright.sync_api import Page, expect

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from qa.support import real_session  # noqa: E402

ENTRANCE_PATH = "/tools/chat/"


def _in_orm_thread(fn, *args):
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn, *args).result()


def _create_session():
    """在真实开发库建会话，必须走独立进程（见 qa/support/real_session.py）。"""
    return real_session.create_session("qa-ui-chat")


def _delete_user(pk: int) -> None:
    real_session.delete_user(pk)


@pytest.fixture
def signed_in_chat_context(page: Page, base_url: str, django_db_blocker):
    """注入一次性登录会话；teardown 按 pk 精确删除用户（CASCADE 清房间与消息）。

    unblock 只用于 teardown 的本地清理判断；建会话与删用户都走独立进程，
    所以不受「本进程已切到测试库」影响。不能用 django_db mark 切测试库。
    """
    from qa.support.auth import auth_mutations_are_allowed

    if not auth_mutations_are_allowed(base_url):
        pytest.skip("聊天室页面受登录保护；当前只支持本机创建和清理 QA 用户")
    with django_db_blocker.unblock():
        pk, sessionid = _in_orm_thread(_create_session)
    page.context.add_cookies([{"name": "sessionid", "value": sessionid, "url": base_url}])
    try:
        yield sessionid
    finally:
        with django_db_blocker.unblock():
            _in_orm_thread(_delete_user, pk)


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("聊天入口到多人聊天室的可见路径")
@pytest.mark.ui
@pytest.mark.e2e
def test_chat_entrance_to_room_renders_the_conversation_ui(
    page: Page, base_url: str, evidence, signed_in_chat_context
) -> None:
    room_id = f"qa-ui-{uuid4().hex[:8]}"

    with allure.step("打开聊天入口页面"):
        page.goto(f"{base_url}{ENTRANCE_PATH}")
    expect(page).to_have_title(re.compile(r"聊天入口"))
    expect(page.get_by_role("heading", name=re.compile("多人聊天中心"))).to_be_visible()
    room_input = page.get_by_placeholder("输入聊天室名称（如：技术讨论、随意聊天等）")
    expect(room_input).to_be_visible()
    evidence.capture("聊天入口页可见")

    with allure.step("输入房间名并进入多人聊天室"):
        room_input.fill(room_id)
        page.get_by_role("button", name="进入").click()

    expect(page).to_have_url(re.compile(r"/tools/chat/room/qa-ui-[0-9a-f]{8}/"))
    expect(page.get_by_role("button", name="发送")).to_be_visible()
    expect(page.get_by_placeholder("输入消息...")).to_be_visible()
    expect(page.get_by_text(re.compile(rf"房间ID: {room_id} \| 多人聊天室"))).to_be_visible()
    evidence.capture("多人聊天室页面可见")


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("聊天消息的用户可见性")
@pytest.mark.ui
@pytest.mark.e2e
def test_sent_message_is_visible_in_the_room(page: Page, base_url: str, evidence, signed_in_chat_context: str) -> None:
    room_id = f"qa-ui-{uuid4().hex[:8]}"
    content = f"ui-visible-{uuid4().hex[:8]}"

    with allure.step("先访问房间页以创建聊天室"):
        page.goto(f"{base_url}/tools/chat/room/{room_id}/")
        expect(page.get_by_role("button", name="发送")).to_be_visible()

    with allure.step("通过 send API 写入一条消息"):
        session = requests.Session()
        try:
            response = session.post(
                f"{base_url}/tools/api/chat/{room_id}/send/",
                json={"content": content},
                cookies={"sessionid": signed_in_chat_context},
                timeout=3.0,
            )
        finally:
            session.close()
        assert response.status_code == 200
        assert response.json()["message"]["content"] == content

    with allure.step("刷新房间页，验证消息气泡真实可见"):
        page.reload()
        expect(page.get_by_text(content, exact=True)).to_be_visible()
    evidence.capture("已发送消息在聊天室可见")
