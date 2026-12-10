"""food_randomizer 批次 3：代码分析定位到的真实缺陷，登记为 strict xfail。

规矩（qa_framework/AGENTS.md 第 4 节）：
- 只有「已定位到源码行 + 已登记缺陷表」的缺陷才允许 xfail；
- 必须 strict=True（缺陷修好后 XPASS 变红，逼我们回来删标记）；
- 必须 raises=AssertionError（不许 raises=None，否则 DB 没连上也会假绿）。

这些用例当前是红的，但红的是「期望的正确行为」，不是环境/import 问题。
证据链见 qa_framework/docs/06-food_randomizer分析.md。
"""

from __future__ import annotations

import pytest

from tests.endpoints import FOOD_HISTORY, FOOD_PURE_RANDOM, FOOD_RATE, FOOD_STATISTICS
from tests.factories import (
    FoodHistoryFactory,
    FoodItemFactory,
    FoodRandomizationLogFactory,
    FoodRandomizationSessionFactory,
)

pytestmark = pytest.mark.business


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG-F01: limit 非整数应 400，实际 500")
def test_历史接口非法limit应返回400而非500(client_anon, db):
    """源码 food_randomizer_views.py:447 int(request.GET['limit']) 未捕获 ValueError，
    被 508 行 except Exception 吞成 500，还把 ORM/异常原文透给前端。"""
    result = client_anon.get(FOOD_HISTORY, limit="not-a-number")

    assert result.status == 400, f"期望 400，实际 {result.status}: {result.payload!r}"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG-F02: rating 类型未校验，字符串触发 500")
def test_评分接口非整数rating应返回400而非500(auth_client, user, db):
    """源码 525 行 `rating < 1 or rating > 5` 对字符串会 TypeError，
    被 597 行 except 吞成 500。前端传 '5' 就会被当成服务器错误。"""
    food = FoodItemFactory()
    session = FoodRandomizationSessionFactory(user=user, selected_food=food)
    FoodHistoryFactory(user=user, session=session, food_item=food)

    result = auth_client.post_json(FOOD_RATE, {"session_id": session.id, "rating": "5"})

    assert result.status == 400, f"期望 400，实际 {result.status}: {result.payload!r}"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG-F03: exclude_recent 跨表 ID 混用")
def test_排除最近食用应按FoodItem排除而非FoodNutrition的ID(auth_client, user, db):
    """源码 155-158 行：从 FoodRandomizationLog（food -> FoodNutrition）取 food_id，
    拿去 exclude FoodItem.id。两张表 ID 空间独立，属于跨表 ID 混用。

    构造：FoodItem 只有 1 条（id 必然=1），另造一条 FoodRandomizationLog
    且其 FoodNutrition.id 恰好=1、selected=True、3 天内。
    正确行为：FoodRandomizationLog 记录的是另一种模型的食物，不应据此排除 FoodItem；
    更不应让接口返回 404（无食物可选）。
    """
    from apps.tools.models.nutrition_models import FoodNutrition

    target = FoodItemFactory(name="应可选食物")
    nutrition = FoodNutrition.objects.create(name="营养表食物", cuisine="chinese", meal_type="lunch", calories=100)
    # 让 FoodNutrition.id 与 FoodItem.id 相同（新库里两者都从 1 开始）
    assert nutrition.id == target.id, "构造前提：两表 ID 相同才能暴露跨表混用"
    FoodRandomizationLogFactory(user=user, food=nutrition, selected=True)

    result = auth_client.post_json(FOOD_PURE_RANDOM, {"exclude_recent": True})

    assert result.status == 200, (
        f"FoodRandomizationLog 指向 FoodNutrition，不应排除 FoodItem；实际 {result.status}: {result.payload!r}"
    )
    assert result.payload["recommendation"]["food"]["id"] == target.id


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG-F04: 未知 session_id 静默回退到最新记录")
def test_评分传不存在的session应返回404而非给最新记录打分(auth_client, user, db):
    """源码 529-561 行：session_id 查不到时先试时间戳解析，再回退到
    `FoodHistory.objects.filter(user).order_by('-created_at').first()`。
    结果是传错 session_id 也会给「最近一次」记录评分，静默写脏数据。"""
    food = FoodItemFactory()
    session = FoodRandomizationSessionFactory(user=user, selected_food=food)
    history = FoodHistoryFactory(user=user, session=session, food_item=food)

    result = auth_client.post_json(FOOD_RATE, {"session_id": 99999999, "rating": 5})

    assert result.status == 404, f"未知 session 应 404，实际 {result.status}: {result.payload!r}"
    history.refresh_from_db()
    assert history.rating is None, "回退逻辑把评分写到了不相关的记录上"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG-F05: 500 响应泄露异常原文")
def test_服务端错误不应把异常文本返回给客户端(client_anon, db):
    """源码 359/438/510/599 行统一 `error: f"...: {str(e)}"`，
    会把 ORM 错误、路径、SQL 片段透给前端。应返回通用错误文案 + 服务端记日志。"""
    result = client_anon.get(FOOD_HISTORY, limit="oops")

    assert result.status == 500
    error_text = str(result.payload.get("error", ""))
    assert "int(" not in error_text and "invalid literal" not in error_text, (
        f"错误响应泄露了内部异常: {error_text!r}"
    )
