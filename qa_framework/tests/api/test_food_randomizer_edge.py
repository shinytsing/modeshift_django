"""food_randomizer 批次 4：边界、方法约束、健康评分纯函数。

这一批不测新接口，测「输入边界有没有被正确处理」。
"""

from __future__ import annotations

import pytest

from apps.tools.views.food_randomizer_views import _calculate_food_health_score
from tests.endpoints import FOOD_HISTORY, FOOD_PURE_RANDOM, FOOD_RATE, FOOD_STATISTICS
from tests.factories import FoodItemFactory

pytestmark = [pytest.mark.contract, pytest.mark.business]


@pytest.mark.parametrize(
    "path, method",
    [
        (FOOD_PURE_RANDOM, "get"),
        (FOOD_RATE, "get"),
        (FOOD_STATISTICS, "post_json"),
        (FOOD_HISTORY, "post_json"),
    ],
)
def test_方法约束返回405(client_anon, db, path, method):
    """@require_http_methods 声明了各自允许的方法，越界方法必须 405。"""
    client = client_anon
    result = getattr(client, method)(path, {}) if method == "post_json" else client.get(path)

    assert result.status == 405, f"{method} {path} 期望 405，实际 {result.status}"


def test_历史分页参数合法边界(client_anon, db):
    FoodItemFactory()
    r = client_anon.get(FOOD_HISTORY, limit=0, offset=0)
    assert r.status == 200
    assert r.payload["pagination"]["limit"] == 0
    assert r.payload["history"] == []


def test_菜系传未知值返回404而非500(client_anon, db):
    FoodItemFactory(cuisine="chinese")
    result = client_anon.post_json(FOOD_PURE_RANDOM, {"cuisine_type": "unknown-cuisine"})

    assert result.status == 404, f"未知菜系应 404，实际 {result.status}: {result.payload!r}"
    assert result.payload["success"] is False


def test_健康评分在零卡路里时不除零且落在0到100(db):
    food = FoodItemFactory(calories=0, protein=0, fat=0, carbohydrates=0, fiber=0, sugar=0, sodium=0)
    score = _calculate_food_health_score(food)
    assert 0 <= score <= 100


def test_健康评分对营养均衡食物给出高分(db):
    """高蛋白、低脂、碳水适中、高纤维、低钠、低糖、带健康标签 -> 分数应显著高于垃圾配置。"""
    healthy = FoodItemFactory(
        calories=500, protein=30, fat=5, carbohydrates=60, fiber=9, sugar=2, sodium=100,
        tags=["素食", "无麸质", "低脂", "高蛋白", "低碳水", "有机"],
    )
    junk = FoodItemFactory(
        calories=800, protein=2, fat=60, carbohydrates=10, fiber=0, sugar=40, sodium=2000, tags=[],
    )
    healthy_score = _calculate_food_health_score(healthy)
    junk_score = _calculate_food_health_score(junk)

    assert 0 <= healthy_score <= 100 and 0 <= junk_score <= 100
    assert healthy_score > junk_score, f"健康食物({healthy_score})应高于高脂高糖食物({junk_score})"


def test_健康评分tags为None时不崩():
    # tags 是 NOT NULL JSONField，None 存不进库；但纯函数只吃属性，
    # 用 build() 不落库即可验证 getattr 与 `isinstance(tags, list)` 分支。
    food = FoodItemFactory.build(tags=None)
    score = _calculate_food_health_score(food)
    assert 0 <= score <= 100


def test_推荐响应的布尔标记与tags一致(client_anon, db):
    FoodItemFactory(name="素食高蛋白", tags=["素食", "高蛋白", "低碳水"])
    result = client_anon.post_json(FOOD_PURE_RANDOM, {})

    assert result.status == 200
    food = result.payload["recommendation"]["food"]
    assert food["is_vegetarian"] is True
    assert food["is_high_protein"] is True
    assert food["is_low_carb"] is True
    assert "health_score" in result.payload["recommendation"]["nutrition_summary"]
