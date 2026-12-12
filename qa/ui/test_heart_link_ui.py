"""心动链接页面 UI 验收：只测 http://localhost:8000/tools/heart_link/。

遵循 AGENTS.md 与 qa-ui-automation skill：语义定位器优先、web-first 断言、
无 sleep、BASE_URL 统一注入；不 mock 被测页面，跨用户数据由真实 API 产生。

覆盖页面 JS 状态机分支（templates/tools/heart_link.html）：
初始态 → 等待 → 重复请求 400 → 取消 → 对方匹配后自动进聊天室 →
已匹配再点开始走重连 → pending 过期复位 → 匹配后聊天页消息真实可见。
"""

from __future__ import annotations

import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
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

PAGE_PATH = "/tools/heart_link/"
CREATE_API = "/tools/api/heart_link/create/"


@dataclass
class BrowserSession:
    pk: int
    sessionid: str


def _in_orm_thread(fn, *args):
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn, *args).result()


def _create_session():
    """在真实开发库建会话，必须走独立进程（见 qa/support/real_session.py）。"""
    return real_session.create_session("qa-ui-hl")


def _delete_user(pk: int) -> None:
    real_session.delete_user(pk)


def _age_pending_request(pk: int, minutes: int = 11) -> int:
    """把该用户 pending 请求的创建时间改早，触发后端 10 分钟过期判定。

    必须走独立进程（qa/support/real_session.py）：本进程连接在跑过 django_db 用例后
    已指向 test_xxx，进程内改的是测试库，服务端读真实库看不到，断言会变成 updated == 0。
    ``django_db_blocker.unblock()`` 只解除访问限制，不改库名，挡不住这个问题。
    """
    updated = real_session.run_orm(
        "from apps.tools.models.chat_models import HeartLinkRequest\n"
        "from django.utils import timezone\n"
        "from datetime import timedelta\n"
        f"print(HeartLinkRequest.objects.filter(requester_id={int(pk)}, status='pending')"
        f".update(created_at=timezone.now() - timedelta(minutes={int(minutes)})))\n"
    )
    return int(updated.strip() or 0)


@pytest.fixture
def signed_in_heart_link(page: Page, base_url: str, django_db_blocker) -> BrowserSession:
    """注入一次性登录会话；会话在独立进程里建（见 qa/support/real_session.py）。"""
    from qa.support.auth import auth_mutations_are_allowed

    if not auth_mutations_are_allowed(base_url):
        pytest.skip("心动链接页面受登录保护；当前只支持本机创建和清理 QA 用户")
    with django_db_blocker.unblock():
        pk, sessionid = _in_orm_thread(_create_session)
    page.context.add_cookies([{"name": "sessionid", "value": sessionid, "url": base_url}])
    try:
        yield BrowserSession(pk, sessionid)
    finally:
        with django_db_blocker.unblock():
            _in_orm_thread(_delete_user, pk)


def _api_session(sessionid: str) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": "qatoolbox-qa-suite/1.0"})
    session.cookies.set("sessionid", sessionid)
    return session


def _register_peer(base_url: str, qa_user_cleanup) -> requests.Session:
    """注册一个真实对端用户，用于制造匹配/重连状态。"""
    ident = uuid4().hex
    email = f"qa-e2e-{ident}@example.invalid"
    username = f"qa-ui-peer-{ident[:10]}"
    password = f"QaPeer!{ident[:10]}"
    qa_user_cleanup(email)
    session = requests.Session()
    session.headers.update({"User-Agent": "qatoolbox-qa-suite/1.0"})
    assert (
        session.post(
            f"{base_url}/users/api/register/",
            json={"username": username, "password": password, "email": email},
            timeout=3.0,
        ).status_code
        == 200
    )
    assert (
        session.post(
            f"{base_url}/users/api/login/",
            json={"username": username, "password": password},
            timeout=3.0,
        ).status_code
        == 200
    )
    return session


def _match_with_peer(base_url: str, sessionid: str, qa_user_cleanup) -> str:
    """当前用户发起 + 真实对端加入，返回共用房间号。"""
    api = _api_session(sessionid)
    peer = _register_peer(base_url, qa_user_cleanup)
    try:
        created = api.post(f"{base_url}{CREATE_API}", timeout=3.0)
        assert created.status_code == 200, created.text
        assert created.json()["matched"] is False, created.json()
        matched = peer.post(f"{base_url}{CREATE_API}", timeout=3.0)
        assert matched.status_code == 200, matched.text
        payload = matched.json()
        assert payload["matched"] is True, payload
        return payload["room_id"]
    finally:
        api.close()
        peer.close()


def _open_page(page: Page, base_url: str) -> None:
    page.goto(f"{base_url}{PAGE_PATH}", wait_until="domcontentloaded")
    expect(page.get_by_role("button", name="开始寻找")).to_be_visible()


def _visible_toasts(page: Page) -> list[str]:
    """读当前挂在 body 上的浮层通知文本。

    页面自定义的 `.notification` class 会被 base.html 里后加载的同名 showNotification 覆盖，
    实际渲染是没有 class 的 fixed div，所以只能按「挂在 body 上 + fixed 定位」识别。
    """
    try:
        return page.evaluate(
            """() => Array.from(document.body.children)
                .filter(el => el.tagName === 'DIV' && getComputedStyle(el).position === 'fixed')
                .map(el => (el.innerText || el.textContent || '').trim())
                .filter(t => t.length > 0)"""
        )
    except Exception:  # 页面正在跳转时 evaluate 会失败，只影响失败信息
        return []


def _expect_toast(page: Page, expected: str, timeout: float = 8000) -> None:
    """断言用户能看到通知原文：按文本判断，不绑定页面自定义 class。"""
    try:
        expect(page.get_by_text(expected, exact=True)).to_be_visible(timeout=timeout)
    except AssertionError as exc:
        raise AssertionError(f"未出现预期通知 {expected!r}；同一时刻 body 上的浮层文本={_visible_toasts(page)!r}") from exc
    allure.attach(expected, name="页面通知原文", attachment_type=allure.attachment_type.TEXT)


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_page_renders_identity_and_initial_state(page: Page, base_url: str, evidence, signed_in_heart_link) -> None:
    with allure.step("打开心动链接页面"):
        _open_page(page, base_url)

    with allure.step("验证页面身份与初始状态"):
        expect(page).to_have_title(re.compile(r"心动链接 - QAToolBox$"))
        expect(page.get_by_role("heading", name="心动链接")).to_be_visible()
        expect(page.get_by_text("准备开始心动之旅")).to_be_visible()
        expect(page.get_by_text("点击下方按钮开始寻找有缘人")).to_be_visible()
        expect(page.get_by_role("button", name="开始寻找")).to_be_enabled()
        expect(page.get_by_role("button", name="取消匹配")).to_be_hidden()
        expect(page.get_by_role("button", name="密码搜寻")).to_be_visible()
        expect(page.get_by_role("link", name="返回首页")).to_be_visible()
    evidence.capture("心动链接页面初始状态")


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_start_then_cancel_returns_to_initial_state(page: Page, base_url: str, evidence, signed_in_heart_link) -> None:
    with allure.step("开始寻找并进入等待态"):
        _open_page(page, base_url)
        page.get_by_role("button", name="开始寻找").click()
        expect(page.get_by_text("匹配请求已发送")).to_be_visible()
        expect(page.get_by_text(re.compile("正在等待其他用户响应"))).to_be_visible()
        expect(page.get_by_role("button", name="取消匹配")).to_be_visible()
    evidence.capture("等待匹配状态")

    with allure.step("取消匹配并验证回到初始态"):
        page.get_by_role("button", name="取消匹配").click()
        _expect_toast(page, "已取消匹配请求")
        evidence.capture("取消匹配后的通知与初始态")
        expect(page.get_by_text("准备开始心动之旅")).to_be_visible()
        expect(page.get_by_role("button", name="开始寻找")).to_be_enabled()
        expect(page.get_by_role("button", name="取消匹配")).to_be_hidden()


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_duplicate_request_shows_warning_and_cancel_option(
    page: Page, base_url: str, evidence, signed_in_heart_link: BrowserSession
) -> None:
    """真实 400 路径：后端已有 pending，页面必须提示原因并给出取消入口。"""
    with allure.step("先用真实 API 制造一个等待中的请求"):
        api = _api_session(signed_in_heart_link.sessionid)
        try:
            assert api.post(f"{base_url}{CREATE_API}", timeout=3.0).json()["matched"] is False
        finally:
            api.close()

    with allure.step("再点开始寻找，验证警告提示与取消入口"):
        _open_page(page, base_url)
        page.get_by_role("button", name="开始寻找").click()
        _expect_toast(page, "您已有一个等待中的匹配请求，请先取消当前请求")
        evidence.capture("重复请求的警告提示")
        expect(page.get_by_text("您有一个等待中的匹配请求", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name=re.compile("等待中"))).to_be_disabled()
        expect(page.get_by_role("button", name="取消匹配")).to_be_visible()

    with allure.step("点取消匹配，验证警告态可以自行退出"):
        page.get_by_role("button", name="取消匹配").click()
        _expect_toast(page, "已取消匹配请求")
        expect(page.get_by_role("button", name="开始寻找")).to_be_enabled()
        expect(page.get_by_text("准备开始心动之旅")).to_be_visible()


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_peer_match_redirects_into_chat_room(
    page: Page, base_url: str, evidence, signed_in_heart_link: BrowserSession, qa_user_cleanup
) -> None:
    with allure.step("当前用户在页面发起匹配"):
        _open_page(page, base_url)
        page.get_by_role("button", name="开始寻找").click()
        expect(page.get_by_text("匹配请求已发送")).to_be_visible()

    with allure.step("对端用户通过真实 API 加入并完成匹配"):
        peer = _register_peer(base_url, qa_user_cleanup)
        try:
            matched = peer.post(f"{base_url}{CREATE_API}", timeout=3.0)
        finally:
            peer.close()
        assert matched.status_code == 200
        payload = matched.json()
        assert payload["matched"] is True
        room_id = payload["room_id"]

    with allure.step("页面轮询到匹配成功并自动进入聊天室"):
        expect(page.get_by_text("匹配成功！").first).to_be_visible(timeout=15000)
        evidence.capture("页面显示匹配成功")
        expect(page).to_have_url(re.compile(rf"/tools/heart_link/chat/{re.escape(room_id)}/"), timeout=15000)
        expect(page).to_have_title(re.compile("心动聊天 - QAToolBox$"))


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_matched_room_shows_message_sent_by_peer(
    page: Page, base_url: str, evidence, signed_in_heart_link: BrowserSession, qa_user_cleanup
) -> None:
    """用户要求：匹配后双方要能互相发消息。这里验证对端发的消息在本方聊天页真实可见。"""
    with allure.step("通过真实 API 完成匹配并让对端发一条消息"):
        api = _api_session(signed_in_heart_link.sessionid)
        peer = _register_peer(base_url, qa_user_cleanup)
        try:
            assert api.post(f"{base_url}{CREATE_API}", timeout=3.0).json()["matched"] is False
            matched = peer.post(f"{base_url}{CREATE_API}", timeout=3.0).json()
            assert matched["matched"] is True
            room_id = matched["room_id"]
            content = f"peer-hello-{uuid4().hex[:8]}"
            sent = peer.post(f"{base_url}/tools/api/chat/{room_id}/send/", json={"content": content}, timeout=3.0)
            assert sent.status_code == 200
        finally:
            api.close()
            peer.close()

    with allure.step("打开本方聊天室页面，验证对端消息可见"):
        page.goto(f"{base_url}/tools/heart_link/chat/{room_id}/", wait_until="domcontentloaded")
        expect(page).to_have_title(re.compile("心动聊天 - QAToolBox$"))
        expect(page.get_by_text(content, exact=True)).to_be_visible(timeout=10000)
    evidence.capture("聊天室页面对端消息可见")


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_existing_match_shows_reconnect_panel_on_load(
    page: Page, base_url: str, evidence, signed_in_heart_link: BrowserSession, qa_user_cleanup
) -> None:
    """已在聊天室中的用户打开页面，必须直接看到重连入口，而不是又发一次匹配请求。

    页面在 DOMContentLoaded 里调 /tools/api/heart_link/status/，matched 时走 handleReconnect
    替换整个 actions 容器，所以"开始寻找"按钮此时不存在。
    """
    with allure.step("通过真实 API 让当前用户与对端完成匹配"):
        room_id = _match_with_peer(base_url, signed_in_heart_link.sessionid, qa_user_cleanup)

    with allure.step("打开页面，验证自动进入重连态"):
        page.goto(f"{base_url}{PAGE_PATH}", wait_until="domcontentloaded")
        expect(page.get_by_text("发现活跃聊天室")).to_be_visible(timeout=10000)
        expect(page.get_by_text(re.compile(r"您已有一个与 .* 的聊天室"))).to_be_visible()
        reenter = page.get_by_role("link", name="重进房间")
        expect(reenter).to_be_visible()
        expect(reenter).to_have_attribute("href", f"/tools/heart_link/chat/{room_id}/")
        expect(page.get_by_role("button", name="拒绝重连并刷新")).to_be_visible()
        expect(page.get_by_role("button", name="开始寻找")).to_have_count(0)
    evidence.capture("已有匹配时页面自动显示重连入口")


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_reconnect_room_link_opens_the_same_chat_room(
    page: Page, base_url: str, evidence, signed_in_heart_link: BrowserSession, qa_user_cleanup
) -> None:
    """重进房间必须回到原来那个房间，而不是新建一个。"""
    with allure.step("通过真实 API 让当前用户与对端完成匹配"):
        room_id = _match_with_peer(base_url, signed_in_heart_link.sessionid, qa_user_cleanup)

    with allure.step("打开页面并点重进房间"):
        page.goto(f"{base_url}{PAGE_PATH}", wait_until="domcontentloaded")
        expect(page.get_by_text("发现活跃聊天室")).to_be_visible(timeout=10000)
        page.get_by_role("link", name="重进房间").click()

    with allure.step("验证进入的是同一个聊天室且可发消息"):
        expect(page).to_have_url(re.compile(rf"/tools/heart_link/chat/{re.escape(room_id)}/$"), timeout=10000)
        expect(page).to_have_title(re.compile("心动聊天 - QAToolBox$"))
        expect(page.locator("#chat-messages")).to_be_visible()
        expect(page.get_by_placeholder("输入消息...")).to_be_visible()
        content = f"reconnect-{uuid4().hex[:8]}"
        page.get_by_placeholder("输入消息...").fill(content)
        page.locator("#send-btn").click()
        expect(page.get_by_text(content, exact=True)).to_be_visible(timeout=10000)
    evidence.capture("重进房间回到原聊天室并成功发出消息")


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_reject_reconnect_ends_room_and_returns_to_initial_state(
    page: Page, base_url: str, evidence, signed_in_heart_link: BrowserSession, qa_user_cleanup
) -> None:
    """拒绝重连会 force_end 当前房间，刷新后必须回到初始态，服务端房间也要真的结束。"""
    with allure.step("通过真实 API 让当前用户与对端完成匹配"):
        room_id = _match_with_peer(base_url, signed_in_heart_link.sessionid, qa_user_cleanup)

    with allure.step("打开页面并点拒绝重连"):
        page.goto(f"{base_url}{PAGE_PATH}", wait_until="domcontentloaded")
        expect(page.get_by_text("发现活跃聊天室")).to_be_visible(timeout=10000)
        page.get_by_role("button", name="拒绝重连并刷新").click()
        _expect_toast(page, "已结束当前聊天室，页面即将刷新...")

    with allure.step("验证刷新后回到初始态"):
        expect(page.get_by_text("准备开始心动之旅")).to_be_visible(timeout=15000)
        expect(page.get_by_role("button", name="开始寻找")).to_be_enabled()
        expect(page.get_by_text("发现活跃聊天室")).to_have_count(0)
    evidence.capture("拒绝重连后回到初始态")

    with allure.step("验证服务端房间已结束（消息接口返回 410）"):
        api = _api_session(signed_in_heart_link.sessionid)
        try:
            resp = api.get(f"{base_url}/tools/api/chat/{room_id}/messages/", timeout=3.0)
        finally:
            api.close()
        assert resp.status_code == 410, f"期望 410，实际 {resp.status_code}: {resp.text[:200]}"
        assert resp.json()["room_ended"] is True


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_expired_request_resets_to_initial_state(
    page: Page, base_url: str, evidence, signed_in_heart_link: BrowserSession, django_db_blocker
) -> None:
    with allure.step("页面发起匹配，并把该请求改为 11 分钟前创建"):
        _open_page(page, base_url)
        page.get_by_role("button", name="开始寻找").click()
        expect(page.get_by_text("匹配请求已发送")).to_be_visible()
        with django_db_blocker.unblock():
            updated = _in_orm_thread(_age_pending_request, signed_in_heart_link.pk)
        assert updated == 1

    with allure.step("等待页面轮询发现过期并回到初始态"):
        _expect_toast(page, "匹配请求已过期", timeout=20000)
        evidence.capture("过期通知与复位后的初始态")
        expect(page.get_by_text("准备开始心动之旅")).to_be_visible()
        expect(page.get_by_role("button", name="开始寻找")).to_be_enabled()


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("UI 自动化 - Playwright")
@allure.story("心动链接页面")
@pytest.mark.ui
def test_password_search_navigates_to_number_match_page(page: Page, base_url: str, evidence, signed_in_heart_link) -> None:
    with allure.step("打开页面并点击密码搜寻"):
        _open_page(page, base_url)
        page.get_by_role("button", name="密码搜寻").click()

    with allure.step("验证跳转到数字匹配页面"):
        expect(page).to_have_url(re.compile(r"/tools/number-match/"))
        expect(page).to_have_title(re.compile("数字匹配"))
        expect(page.get_by_role("heading", name=re.compile("数字匹配"))).to_be_visible()
    evidence.capture("密码搜寻跳转到数字匹配页面")


@pytest.mark.ui
@pytest.mark.xfail(
    strict=True,
    reason=(
        "已知产品缺陷：heart_link.html 自定义 showNotification 被 base.html 后加载的同名函数覆盖，"
        "页面自己的 .notification（带关闭按钮）从不渲染，实际只有基座的裸 div 提示"
    ),
)
def test_page_notification_component_with_close_button(page: Page, base_url: str, evidence, signed_in_heart_link) -> None:
    """预期行为：通知用页面自定义组件，用户可点 × 主动关闭。现状只有 3 秒自动消失。"""
    _open_page(page, base_url)
    page.get_by_role("button", name="开始寻找").click()
    expect(page.get_by_text("匹配请求已发送")).to_be_visible()
    page.get_by_role("button", name="取消匹配").click()
    evidence.show_defect(
        "页面的 .notification 组件从未渲染：base.html 在 content 块之后重新定义了 showNotification，"
        "覆盖了 heart_link.html 的同名实现，导致关闭按钮与页面配色全部失效"
    )
    expect(page.locator(".notification")).to_be_visible(timeout=3000)


@pytest.mark.ui
@pytest.mark.xfail(
    strict=True,
    reason=(
        "已知产品缺陷：heart_link_chat.html 的 displayMessages() 无条件移除 .welcome-message 与 "
        "#no-messages，空房间加载后看不到「还没有消息」引导文案"
    ),
)
def test_empty_chat_room_keeps_first_message_hint(
    page: Page, base_url: str, evidence, signed_in_heart_link: BrowserSession, qa_user_cleanup
) -> None:
    """预期行为：刚匹配、还没有任何消息时，页面应保留引导文案。"""
    room_id = _match_with_peer(base_url, signed_in_heart_link.sessionid, qa_user_cleanup)
    # 先等首屏消息请求真的回来：请求没回来时引导文案还在页面上，
    # 这条缺陷用例会假 XPASS，strict 下反而报错。
    with page.expect_response(lambda r: f"/tools/api/chat/{room_id}/messages/" in r.url, timeout=15000):
        page.goto(f"{base_url}/tools/heart_link/chat/{room_id}/", wait_until="domcontentloaded")
    expect(page).to_have_title(re.compile("心动聊天 - QAToolBox$"))
    evidence.show_defect(
        "空房间加载后引导文案消失：displayMessages([]) 也执行了 welcome-message / #no-messages 的 remove()，"
        "新用户进入房间只看到空白消息区"
    )
    expect(page.get_by_text("还没有消息，发送第一条消息开始聊天吧！")).to_be_visible(timeout=3000)
