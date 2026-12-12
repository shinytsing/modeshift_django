"""REQ-002 食物随机选择器 UI 用例（Playwright 真浏览器）。

需求来源：test-agent/spec/requirements/REQ-002.md
用例规格：test-agent/spec/cases/REQ-002.yaml（函数名里的 AC 编号与 YAML id 对应）

为什么是手写 pytest 而不是 `cli build` 生成物：
这些场景需要断言 POST 请求体、拦截网络返回可控响应、监听 alert，
超出了 build 生成器（自然语言定位器断言）的能力。生成物在
`qa/ui/generated/` 由 build 整目录覆盖，故本文件独立放在 qa/ui/ 下，
手工实现但严格对应 YAML 的 id / acceptance / assertions。

验收分层：
- AC-4 走真实 pure-random 接口，验证前端与后端确实连通；
- 其余点击类场景用 page.route 返回固定响应，隔离前端渲染逻辑，
  不写库、不依赖随机数据、不产生脏会话（rate 接口本轮不调用）。

证据口径（见 qa/ui/conftest.py）：
- 截图一律用 `evidence.capture(label)`，且**必须先 expect 等状态可见再拍**，
  不在 click 之后立刻拍；capture 内部还会等字体与两帧绘制。
- 产品错误全是原生 alert()，截图拍不到浏览器对话框；conftest 在测试期
  注入 DOM 镜像横幅并保留原生 alert。用例先断言横幅可见（错误肉眼可见），
  再截图取证。镜像是测试证据，不代表产品自带页面内错误提示。
- xfail 用例必须在 assert 之前把缺陷渲染到页面并截图，否则断言抛出后
  后续代码不执行，报告里只剩堆栈没有画面。
"""

from __future__ import annotations

import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from playwright.sync_api import Page, expect

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from qa.support import real_session  # noqa: E402

PAGE_PATH = "/tools/food_randomizer/"
PURE_RANDOM_API = "**/tools/api/food-randomizer/pure-random/"


def _in_orm_thread(fn, *args):
    """Playwright sync facade 会在本线程留下 event loop，ORM 必须换线程跑。

    同 qa/support/cleanup.py 的处理方式；否则 Django 抛 SynchronousOnlyOperation。
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn, *args).result()


def _create_session(_base_url: str):
    """在真实开发库建会话。

    必须走独立进程：同一次 pytest 里跑过 django_db 用例后，本进程连接指向
    test_xxx，进程内 force_login 写的是测试库，runserver 看不到，页面会跳登录页。
    见 qa/support/real_session.py。
    """
    return real_session.create_session("qa-ui")


def _delete_user(pk: int):
    real_session.delete_user(pk)


def _ok_payload() -> dict:
    """前端 showResult 需要的最小完整推荐结构。"""
    return {
        "success": True,
        "recommendation": {
            "session_id": 990001,
            "food": {
                "id": 1,
                "name": "主菜A",
                "description": "测试用描述",
                "cuisine": "chinese",
                "image_url": "/static/img/food/default-food.svg",
                "ingredients": ["鸡蛋", "米饭"],
                "calories": 520,
                "nutrition": {"protein": 20, "fat": 10, "carbohydrates": 60},
                "health_score": 75,
            },
            "alternatives": [
                {"id": 2, "name": "备选B", "cuisine": "western", "image_url": ""},
                {"id": 3, "name": "备选C", "cuisine": "japanese", "image_url": ""},
            ],
        },
    }


def _mock_pure_random(page: Page, payload: dict) -> None:
    def handler(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

    page.route(PURE_RANDOM_API, handler)


def _abort_pure_random(page: Page) -> None:
    """让 fetch 真正失败，走 catch 分支的「网络错误，请重试」提示。"""
    page.route(PURE_RANDOM_API, lambda route: route.abort("failed"))


def _pick(page: Page, element_id: str) -> None:
    """选中筛选项。

    模板里原生 radio/checkbox 被 CSS `display:none` 隐藏（见 175/236/297/358 行），
    用户实际点的是 <label for="..."> 卡片。对 input 直接 .check() 会 30s 超时。
    """
    page.locator(f'label[for="{element_id}"]').click()


def _capture_pure_random_requests(page: Page) -> list[str]:
    """开始记录发往 pure-random 的 POST body，返回按到达顺序增长的列表。

    不用 ``page.expect_response``：它只在一个固定等待窗口里匹配，服务端变慢时
    会在窗口内超时，而请求其实已经发出。本地全量跑出现过 ``Timeout 15000ms``，
    同一用例单独跑必过 —— 属于测量方式不稳，不是产品问题。监听 request 事件
    不会漏记，也不依赖响应时间。
    """
    bodies: list[str] = []

    def record(request) -> None:
        if "pure-random" in request.url and request.method == "POST":
            bodies.append(request.post_data or "")

    page.on("request", record)
    return bodies


def _wait_animation_end(page: Page, timeout: int = 15000) -> None:
    """等加载动画真正结束再截图。

    showResult()（成功）与 resetUI()（失败）都会把 animationContainer 置回 none。
    只等"请求发出"或"alert 出现"都不够 —— 那时紫色「正在刷新…」还在画面里，
    拍到的是半完成的中间态，不是用户肉眼所见的终态。
    """
    page.wait_for_function(
        "() => {const a=document.getElementById('animationContainer');"
        "return !a || getComputedStyle(a).display === 'none';}",
        timeout=timeout,
    )


@pytest.fixture
def ui_page(page: Page, base_url: str, django_db_blocker):
    """用 force_login 注入 sessionid，绕过注册 UI；测试结束按 pk 精确删除临时用户。

    建会话与删用户都在**独立进程**里跑（qa/support/real_session.py），库名由
    manage.py 重新解析，永远指向 runserver 读的那个真实库。本进程的连接在跑过
    django_db 用例后已指向 test_xxx，在这里 force_login 写的 session 服务端看不到。
    不能用 @pytest.mark.django_db，那会切到独立 test database。
    """
    with django_db_blocker.unblock():
        pk, sessionid = _in_orm_thread(_create_session, base_url)
    page.context.add_cookies([{"name": "sessionid", "value": sessionid, "url": base_url}])
    # 2029 行模板 + 大量静态资源，首次编译模板可能超过默认 30s。
    page.goto(f"{base_url}{PAGE_PATH}", wait_until="domcontentloaded", timeout=60000)
    yield page
    with django_db_blocker.unblock():
        _in_orm_thread(_delete_user, pk)


@pytest.mark.ui
@pytest.mark.smoke
def test_AC1_未登录访问被导向登录入口(page: Page, base_url: str, evidence):
    """REQ-002-01 前置：AC-1 未登录不可直接看页面。"""
    page.goto(f"{base_url}{PAGE_PATH}", wait_until="domcontentloaded")
    expect(page).to_have_url(re.compile(r"\?next="))
    assert "food_randomizer" in page.url, f"实际 URL: {page.url}"
    # 首页第一个 form 是默认隐藏的极客登录框，不能拿它判断"登录入口可见"。
    # 也不用 wait_for_load_state('load')：首页有持续轮询/长资源，load 事件不稳定。
    # 重定向 URL + body 可见即语义就绪；capture 内部还会等字体与两帧绘制。
    expect(page.locator("body")).to_be_visible()
    evidence.capture("未登录被重定向到登录入口（?next=）")


@pytest.mark.ui
@pytest.mark.smoke
def test_AC2_AC3_筛选控件完整且默认值正确(ui_page: Page, evidence):
    """REQ-002-01：AC-2 / AC-3。"""
    page = ui_page
    for title in ("选择餐种", "今日心情", "菜系偏好", "价格区间", "饮食禁忌"):
        expect(page.get_by_text(title, exact=False).first).to_be_visible()

    assert page.locator('input[name="meal_type"]').count() == 4
    assert page.locator('input[name="mood"]').count() == 6
    assert page.locator('input[name="cuisine"]').count() == 6
    assert page.locator('input[name="price_range"]').count() == 3
    assert page.locator('input[name="dietary_restrictions"]').count() == 6

    for selector in ("#lunch", "#mixed", "#mood_happy", "#price_low"):
        expect(page.locator(selector)).to_be_checked()
    expect(page.locator("#animationContainer")).to_be_hidden()
    expect(page.locator("#resultContainer")).to_be_hidden()
    expect(page.locator("#startButton")).to_be_enabled()
    expect(page.locator("#pureRandomButton")).to_be_enabled()
    evidence.capture("筛选控件齐全、默认值正确、结果区初始隐藏")


@pytest.mark.ui
def test_AC4_开始选择把所选菜系与餐种带入请求(ui_page: Page, evidence):
    """REQ-002-02：AC-4。走真实 pure-random 接口，验证前后端连通。"""
    page = ui_page
    bodies = _capture_pure_random_requests(page)
    _pick(page, "chinese")
    _pick(page, "dinner")
    page.locator("#startButton").click()
    expect(page.locator("#resultContainer")).to_be_visible(timeout=20000)
    assert bodies, "点击开始后没有发出 pure-random 请求"
    body = json.loads(bodies[0])
    assert body["cuisine_type"] == "chinese", body
    assert body["meal_type"] == "dinner", body
    assert body["exclude_recent"] is True, body
    evidence.capture("真实接口返回后的终态（chinese / dinner / exclude_recent）")


@pytest.mark.ui
@pytest.mark.smoke
def test_AC5_推荐成功后结果区渲染食物信息与备选(ui_page: Page, evidence):
    """REQ-002-03：AC-5。固定响应，隔离渲染逻辑。"""
    page = ui_page
    _mock_pure_random(page, _ok_payload())
    page.locator("#startButton").click()

    expect(page.locator("#resultContainer")).to_be_visible(timeout=15000)
    expect(page.locator("#foodName")).to_have_text("主菜A")
    expect(page.locator("#foodDescription")).to_have_text("测试用描述")
    assert page.locator("#ingredientsList .ingredient-tag").count() == 2
    assert page.locator("#nutritionInfo .nutrition-item").count() >= 1
    expect(page.locator("#alternativeGrid .alternative-card")).to_have_count(2)
    evidence.capture("推荐结果渲染完成：主菜A + 营养信息 + 2 个备选")


@pytest.mark.ui
def test_AC7_点击备选卡片切换为主结果(ui_page: Page, evidence):
    """REQ-002-04：AC-7。"""
    page = ui_page
    _mock_pure_random(page, _ok_payload())
    page.locator("#startButton").click()
    expect(page.locator("#alternativeGrid .alternative-card")).to_have_count(2, timeout=15000)
    page.locator("#alternativeGrid .alternative-card").first.click()
    expect(page.locator("#foodName")).to_have_text("备选B")
    evidence.capture("点击备选卡片后主结果已切换为备选B")


@pytest.mark.ui
def test_AC6_纯随机忽略筛选条件(ui_page: Page, evidence):
    """REQ-002-05：AC-6。"""
    page = ui_page
    _mock_pure_random(page, _ok_payload())
    bodies = _capture_pure_random_requests(page)
    _pick(page, "chinese")
    _pick(page, "dinner")
    page.locator("#pureRandomButton").click()
    expect(page.locator("#resultContainer")).to_be_visible(timeout=20000)
    assert bodies, "点击「朕随便」后没有发出 pure-random 请求"
    body = json.loads(bodies[0])
    assert body["cuisine_type"] == "all", body
    assert body["meal_type"] == "all", body
    assert body["exclude_recent"] is True, body
    evidence.capture("纯随机请求返回后的终态（all / all / exclude_recent）")


@pytest.mark.ui
def test_AC8_接口失败时提示错误并重置界面(ui_page: Page, evidence):
    """REQ-002-06：AC-8。错误提示必须在截图里肉眼可见。"""
    page = ui_page
    _mock_pure_random(page, {"success": False, "error": "测试错误"})
    with page.expect_event("dialog", timeout=15000) as dialog_info:
        page.locator("#startButton").click()
    dialog = dialog_info.value
    assert "测试错误" in dialog.message, dialog.message
    dialog.accept()

    # 原生 alert 不在 DOM 里；等测试镜像横幅真正绘制出来再截图。
    expect(evidence.error_banner()).to_be_visible(timeout=5000)
    expect(evidence.error_banner()).to_contain_text("测试错误")
    _wait_animation_end(page)  # resetUI() 完成，紫色「正在刷新…」才真正消失
    evidence.capture("接口失败终态：页面内错误提示「测试错误」清晰可见")

    expect(page.locator("#resultContainer")).to_be_hidden()
    expect(page.locator("#startButton")).to_be_enabled()


@pytest.mark.ui
def test_AC8_网络异常时错误提示可见并保留重试入口(ui_page: Page, evidence):
    """REQ-002-06：AC-8 补充分支。真实 fetch 失败走 catch 的「网络错误，请重试」。"""
    page = ui_page
    _abort_pure_random(page)
    with page.expect_event("dialog", timeout=15000) as dialog_info:
        page.locator("#startButton").click()
    dialog = dialog_info.value
    assert "网络错误" in dialog.message, dialog.message
    dialog.accept()

    expect(evidence.error_banner()).to_be_visible(timeout=5000)
    expect(evidence.error_banner()).to_contain_text("网络错误，请重试")
    _wait_animation_end(page)
    evidence.capture("网络异常终态：页面内错误提示「网络错误，请重试」可见")

    expect(page.locator("#resultContainer")).to_be_hidden()
    expect(page.locator("#startButton")).to_be_enabled()
    evidence.capture("错误后重试入口仍可用（按钮已恢复）")


@pytest.mark.ui
def test_AC9_评分弹窗的星星与快捷评分(ui_page: Page, evidence):
    """REQ-002-07：AC-9。只验弹窗交互，不提交评分（避免写脏数据）。"""
    page = ui_page
    page.evaluate("showRatingModal()")
    expect(page.locator("#ratingModal")).to_be_visible()

    page.locator('#ratingModal .star[data-rating="3"]').click()
    assert page.locator("#ratingModal .star.active").count() == 3
    evidence.capture("评分弹窗：点击 3 星后高亮 3 颗")

    page.locator("#ratingModal .quick-btn", has_text="超爱").click()
    assert page.locator("#ratingModal .star.active").count() == 5
    evidence.capture("评分弹窗：快捷「超爱」后高亮 5 颗")

    page.locator("#ratingModal .btn-secondary", has_text="取消").click()
    expect(page.locator("#ratingModal")).to_be_hidden()


@pytest.mark.ui
def test_AC9_未评分提交被拦截(ui_page: Page, evidence):
    """REQ-002-08：AC-9。拦截提示必须在截图里肉眼可见。"""
    page = ui_page
    page.evaluate("showRatingModal()")
    # submitRating() 在同步 onclick 里弹 alert：用 expect_event 包住 click 会死锁
    # （click 等 dialog 被处理，expect_event 等 click 结束）。先注册立即 accept 的 handler。
    messages: list[str] = []
    page.on("dialog", lambda dialog: (messages.append(dialog.message), dialog.accept()))
    page.locator("#ratingModal .modal-footer .btn-primary").click()
    assert any("请先进行评分" in message for message in messages), messages

    expect(evidence.error_banner()).to_be_visible(timeout=5000)
    expect(evidence.error_banner()).to_contain_text("请先进行评分")
    expect(page.locator("#ratingModal")).to_be_visible()  # 弹窗应保持打开
    evidence.capture("未评分提交被拦截：错误提示「请先进行评分」可见 + 弹窗保持打开")


@pytest.mark.ui
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="REQ-002 已知偏差 D1 / AC-10：mood、price_range、dietary_restrictions 未进入 POST body",
)
def test_AC10_心情价格与饮食禁忌应影响推荐请求(ui_page: Page, evidence):
    """REQ-002-09：AC-10。期望正确行为，当前实现应红 —— strict xfail 保留证据。"""
    page = ui_page
    _mock_pure_random(page, _ok_payload())
    bodies = _capture_pure_random_requests(page)
    _pick(page, "mood_excited")
    _pick(page, "price_high")
    _pick(page, "no_spicy")
    page.locator("#startButton").click()
    # 成功路径的 showResult() 有 3s 动画延迟；等结果区真正渲染完再拍，
    # 否则截图里只有「老虎机正在为您选择美食…」的中间态。
    expect(page.locator("#resultContainer")).to_be_visible(timeout=20000)
    assert bodies, "点击开始后没有发出 pure-random 请求"
    body = json.loads(bodies[0])

    # 断言会抛 AssertionError（xfail），必须先渲染缺陷证据并截图，
    # 否则报告里只有堆栈、看不到"肉眼可见的错误"。
    missing = [k for k in ("mood", "price_range", "dietary_restrictions") if k not in body]
    evidence.show_defect(
        f"实际 POST body = {json.dumps(body, ensure_ascii=False)}\n" f"缺失字段 = {', '.join(missing) or '无'}",
        heading="D1 缺陷证据 · AC-10",
    )
    expect(page.locator("#qa-defect-mirror")).to_be_visible(timeout=5000)
    evidence.capture("D1 缺陷可见：请求体缺少 mood / price_range / dietary_restrictions")

    assert "mood" in body, f"心情未进请求体: {body}"
    assert "price_range" in body, f"价格未进请求体: {body}"
    assert "dietary_restrictions" in body, f"饮食禁忌未进请求体: {body}"


# --- 维度补齐：boundary / concurrency / security（REQ-002-24 ~ 28） ---

DIETARY_IDS = ("no_spicy", "vegetarian", "no_seafood", "no_pork", "low_sugar", "low_salt")


@pytest.mark.ui
def test_AC2_六个饮食禁忌全选仍能出结果(ui_page: Page, evidence):
    """REQ-002-24：全选 6 项禁忌。注意 D1——后端根本不读该字段，本用例只证明前端不崩。"""
    page = ui_page
    for item in DIETARY_IDS:
        _pick(page, item)
    page.locator("#startButton").click()
    expect(page.locator("#resultContainer")).to_be_visible(timeout=20000)
    expect(page.locator("#foodName")).not_to_be_empty()
    expect(page.get_by_text("主要食材", exact=False)).to_be_visible()
    evidence.capture("六项禁忌全选后仍返回结果")


@pytest.mark.ui
def test_AC2_一个禁忌都不勾也能出结果(ui_page: Page, evidence):
    """REQ-002-25：空数组边界。"""
    page = ui_page
    for item in DIETARY_IDS:
        assert not page.locator(f"#{item}").is_checked(), f"{item} 默认不应勾选"
    page.locator("#startButton").click()
    expect(page.locator("#resultContainer")).to_be_visible(timeout=20000)
    expect(page.locator("#foodName")).not_to_be_empty()
    evidence.capture("未勾选任何禁忌仍返回结果")


@pytest.mark.ui
def test_AC4_快速双击只发出一次推荐请求(ui_page: Page, evidence):
    """REQ-002-26：防重复提交。第一次点击后按钮 disabled，第二次不应再触发。"""
    page = ui_page
    calls: list[str] = []
    page.on("request", lambda r: calls.append(r.url) if "pure-random" in r.url and r.method == "POST" else None)
    # 不用 dblclick：Playwright 会做 actionable 检查，按钮在第一次点击后立刻 disabled，
    # 第二次点击会被拦住并抛超时，测不出「第二次点击是否真的没发请求」。
    page.evaluate("() => {const b=document.getElementById('startButton'); b.click(); b.click();}")
    expect(page.locator("#resultContainer")).to_be_visible(timeout=20000)
    assert len(calls) == 1, f"期望 1 次请求，实际 {len(calls)} 次：{calls}"
    evidence.capture("双击只产生一次推荐请求")


@pytest.mark.ui
def test_AC4_请求进行中开始按钮不可点击(ui_page: Page, evidence):
    """REQ-002-27：加载态禁用。"""
    page = ui_page
    page.locator("#startButton").click()
    expect(page.locator("#startButton")).to_be_disabled()
    evidence.capture("请求期间开始按钮处于禁用态")
    expect(page.locator("#resultContainer")).to_be_visible(timeout=20000)
    expect(page.locator("#startButton")).to_be_enabled()


@pytest.mark.ui
def test_AC9_反馈文本里的脚本标签不会执行(ui_page: Page, evidence):
    """REQ-002-28：XSS。提交含 <script> 的反馈，不应触发脚本弹窗。"""
    page = ui_page
    page.locator("#startButton").click()
    expect(page.locator("#resultContainer")).to_be_visible(timeout=20000)

    page.evaluate("showRatingModal()")
    messages: list[str] = []
    page.on("dialog", lambda d: (messages.append(d.message), d.accept()))
    page.locator("#feedbackText").fill("<script>alert('xss-probe')</script>")
    page.locator("#ratingModal .quick-btn", has_text="超爱").click()
    page.locator("#ratingModal .modal-footer .btn-primary").click()
    page.wait_for_timeout(1500)
    assert not any("xss" in message.lower() for message in messages), messages
    evidence.capture("反馈中的脚本标签未执行")
