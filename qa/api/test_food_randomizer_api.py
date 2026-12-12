"""食物随机选择器 API 契约（REQ-002-10 ~ REQ-002-23）。

遵循 AGENTS.md：
- 契约来自 2026-12-11 本地真实探测（Django test client 与 HTTP 各一轮），不是从代码猜的
- 断言写精确状态码与业务字段，不用宽泛状态码列表替代
- 已知缺陷用 strict xfail 保留证据，不放宽断言骗绿

覆盖维度：permission / exception / boundary / data / security。
统计接口与历史接口前端未调用，不在本文件覆盖范围（见需求文件「不测范围」）。
"""

from __future__ import annotations

import allure
import pytest

from qa.api.clients.auth import AuthApi
from qa.api.clients.transport import ApiTransport
from qa.support.auth import auth_mutations_are_allowed, new_qa_credentials

PURE_RANDOM = "/tools/api/food-randomizer/pure-random/"
RATE = "/tools/api/food-randomizer/rate/"
PAGE = "/tools/food_randomizer/"


@pytest.fixture
def food_user(auth_api: AuthApi, qa_user_cleanup, base_url: str) -> str:
    if not auth_mutations_are_allowed(base_url):
        pytest.skip("食物随机器接口受登录保护；当前只支持本机创建和清理 QA 用户")
    credentials = new_qa_credentials()
    qa_user_cleanup(credentials.email)
    username = credentials.email.split("@")[0]
    with allure.step("注册并登录食物随机器 QA 用户"):
        assert auth_api.register_json(username, credentials.password, credentials.email).status_code == 200
        assert auth_api.login_json(username, credentials.password).status_code == 200
    return username


@pytest.fixture
def anon_transport(base_url: str) -> ApiTransport:
    import requests

    return ApiTransport(requests.Session(), base_url)


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：权限与鉴权")
@pytest.mark.api
def test_req002_10_未登录访问页面被重定向(anon_transport: ApiTransport) -> None:
    response = anon_transport.get(PAGE, allow_redirects=False)
    assert response.status_code == 302, response.text[:300]
    assert "next=" in response.headers.get("Location", ""), response.headers
    assert "中午吃什么" not in response.text


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：权限与鉴权")
@pytest.mark.api
def test_req002_11_匿名调用纯随机接口不写会话(anon_transport: ApiTransport) -> None:
    response = anon_transport.post(PURE_RANDOM, json={"cuisine_type": "all", "meal_type": "lunch", "exclude_recent": True})
    assert response.status_code == 200, response.text[:300]
    payload = response.json()
    assert payload["success"] is True
    assert payload["recommendation"]["session_id"] is None
    assert payload["recommendation"]["food"]["name"]
    assert "Traceback" not in response.text


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：权限与鉴权")
@pytest.mark.api
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="D6：rate 未登录时 302 到 /?next=，不是 401/403 JSON 错误",
)
def test_req002_12_未登录调用评分接口返回JSON错误(anon_transport: ApiTransport) -> None:
    response = anon_transport.post(RATE, json={"session_id": None, "rating": 5, "feedback": ""}, allow_redirects=False)
    assert response.status_code in (401, 403), f"实际 {response.status_code}，Location={response.headers.get('Location')}"
    assert "error" in response.text


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：异常分支")
@pytest.mark.api
def test_req002_13_空请求体返回400(anon_transport: ApiTransport) -> None:
    response = anon_transport.post(PURE_RANDOM, data="", headers={"Content-Type": "application/json"})
    assert response.status_code == 400, response.text[:300]
    assert response.json() == {"success": False, "error": "无效的JSON数据"}


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：异常分支")
@pytest.mark.api
def test_req002_14_GET方法返回405(anon_transport: ApiTransport) -> None:
    assert anon_transport.get(PURE_RANDOM).status_code == 405


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：异常分支")
@pytest.mark.api
def test_req002_15_无匹配食物返回404(anon_transport: ApiTransport) -> None:
    response = anon_transport.post(
        PURE_RANDOM, json={"cuisine_type": "north_pole", "meal_type": "lunch", "exclude_recent": False}
    )
    assert response.status_code == 404, response.text[:300]
    assert response.json()["error"] == "没有找到符合条件的食物"


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：评分边界")
@pytest.mark.api
def test_req002_16_评分为0返回400(api_transport: ApiTransport, food_user: str) -> None:
    response = api_transport.post(RATE, json={"session_id": None, "rating": 0, "feedback": ""})
    assert response.status_code == 400, response.text[:300]
    assert response.json()["error"] == "评分必须在1-5之间"


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：评分边界")
@pytest.mark.api
def test_req002_17_评分为6返回400(api_transport: ApiTransport, food_user: str) -> None:
    response = api_transport.post(RATE, json={"session_id": None, "rating": 6, "feedback": ""})
    assert response.status_code == 400, response.text[:300]
    assert response.json()["error"] == "评分必须在1-5之间"


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：评分边界")
@pytest.mark.api
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="D9：rating 未做类型校验，传字符串在 rating < 1 处抛 TypeError 返回 500",
)
def test_req002_18_评分传非数字返回400(api_transport: ApiTransport, food_user: str) -> None:
    response = api_transport.post(RATE, json={"session_id": None, "rating": "abc", "feedback": ""})
    assert response.status_code == 400, f"实际 {response.status_code}"
    assert "Traceback" not in response.text


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：餐种边界")
@pytest.mark.api
def test_req002_19_只选夜宵也能出结果(anon_transport: ApiTransport) -> None:
    response = anon_transport.post(PURE_RANDOM, json={"cuisine_type": "all", "meal_type": "snack", "exclude_recent": False})
    assert response.status_code == 200, response.text[:300]
    recommendation = response.json()["recommendation"]
    assert recommendation["food"]["name"]
    assert len(recommendation["alternatives"]) <= 3


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：餐种边界")
@pytest.mark.api
def test_req002_20_泰餐早餐组合返回404(anon_transport: ApiTransport) -> None:
    response = anon_transport.post(
        PURE_RANDOM, json={"cuisine_type": "thai", "meal_type": "breakfast", "exclude_recent": False}
    )
    assert response.status_code == 404, response.text[:300]


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：推荐落库")
@pytest.mark.api
def test_req002_21_登录抽奖返回可用会话id(api_transport: ApiTransport, food_user: str) -> None:
    response = api_transport.post(PURE_RANDOM, json={"cuisine_type": "all", "meal_type": "lunch", "exclude_recent": False})
    assert response.status_code == 200, response.text[:300]
    session_id = response.json()["recommendation"]["session_id"]
    assert isinstance(session_id, int) and session_id > 0, session_id


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：评分落库")
@pytest.mark.api
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="D10：rate 用 order_by('-created_at').first() 取记录，同 session 内主推荐先建、备选后建，"
    "评分实际落到最后一条备选上。本用例传真实的 session_id，不走 null 兜底分支",
)
def test_req002_22_评分成功返回对应食物名称(api_transport: ApiTransport, food_user: str) -> None:
    recommend = api_transport.post(PURE_RANDOM, json={"cuisine_type": "all", "meal_type": "lunch", "exclude_recent": False})
    assert recommend.status_code == 200, recommend.text[:300]
    food_name = recommend.json()["recommendation"]["food"]["name"]
    session_id = recommend.json()["recommendation"]["session_id"]
    assert session_id, "pure-random 未返回 session_id，无法定位主推荐记录"

    response = api_transport.post(RATE, json={"session_id": session_id, "rating": 5, "feedback": "自动化验收"})
    assert response.status_code == 200, response.text[:300]
    payload = response.json()
    assert payload["message"] == "评分提交成功"
    assert payload["data"]["rating"] == 5
    assert payload["data"]["food_name"] == food_name, f"评分落到了 {payload['data']['food_name']}，实际抽到的是 {food_name}"


@allure.epic("QAToolBox 左移质量门禁")
@allure.feature("API 自动化 - requests")
@allure.story("食物随机器：错误响应安全")
@pytest.mark.api
def test_req002_23_错误响应不泄露堆栈(anon_transport: ApiTransport) -> None:
    response = anon_transport.post(PURE_RANDOM, json={"cuisine_type": "north_pole", "meal_type": "lunch"})
    assert response.status_code == 404
    for marker in ("Traceback", 'File "', "sqlite3", "food_randomizer_views.py"):
        assert marker not in response.text, f"错误响应泄露 {marker}"
