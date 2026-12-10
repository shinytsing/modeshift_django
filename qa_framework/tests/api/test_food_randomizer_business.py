"""food_randomizer 批次 2：主流程、过滤、副作用、评分与历史。

覆盖 4 个 API 的业务语义，断言三层：HTTP -> 结构 -> 数据库状态变化。
其中「随机」结果用「属于候选集」断言，不写死具体食物，避免 flaky。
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
from tests.utils.schema import assert_json_schema

pytestmark = [pytest.mark.business, pytest.mark.contract]

RECOMMENDATION_SCHEMA = {
    "type": "object",
    "required": ["success", "recommendation"],
    "properties": {
        "success": {"type": "boolean"},
        "recommendation": {
            "type": "object",
            "required": ["food", "reason", "confidence", "alternatives", "nutrition_summary"],
            "properties": {
                "food": {
                    "type": "object",
                    "required": ["id", "name", "cuisine", "health_score", "nutrition", "tags"],
                    "properties": {
                        "id": {"type": "integer"},
                        "name": {"type": "string", "minLength": 1},
                        "cuisine": {"type": "string"},
                        "health_score": {"type": "integer", "minimum": 0, "maximum": 100},
                        "nutrition": {"type": "object"},
                        "tags": {"type": "array"},
                        "image_url": {"type": "string"},
                    },
                },
                "reason": {"type": "string", "minLength": 1},
                "confidence": {"type": "integer", "minimum": 70, "maximum": 95},
                "alternatives": {"type": "array"},
                "generated_at": {"type": "string"},
                "nutrition_summary": {"type": "object"},
            },
        },
    },
}


def test_纯随机从候选集返回推荐且不超出候选(client_anon, db):
    """造 3 条食物，随机结果必须是其中之一，且备选 ≤3 条、不重复主推荐。"""
    foods = [FoodItemFactory(name=f"候选{i}") for i in range(3)]
    candidate_ids = {f.id for f in foods}
    candidate_names = {f.name for f in foods}

    result = client_anon.post_json(FOOD_PURE_RANDOM, {})

    assert result.status == 200, f"期望 200，实际 {result.status}: {result.payload!r}"
    assert_json_schema(result.payload, RECOMMENDATION_SCHEMA, context="pure-random")
    rec = result.payload["recommendation"]
    assert rec["food"]["id"] in candidate_ids
    assert rec["food"]["name"] in candidate_names
    assert 0 <= rec["food"]["health_score"] <= 100
    assert all(a["id"] in candidate_ids for a in rec["alternatives"])
    assert all(a["id"] != rec["food"]["id"] for a in rec["alternatives"]), "备选不应包含主推荐"


def test_菜系过滤生效(client_anon, db):
    chinese = FoodItemFactory(name="中餐A", cuisine="chinese")
    FoodItemFactory(name="西餐A", cuisine="western")

    result = client_anon.post_json(FOOD_PURE_RANDOM, {"cuisine_type": "chinese"})

    assert result.status == 200
    assert result.payload["recommendation"]["food"]["cuisine"] == "chinese"
    assert result.payload["recommendation"]["food"]["id"] == chinese.id


def test_餐型过滤生效(client_anon, db):
    FoodItemFactory(name="早餐A", meal_types=["breakfast"])
    FoodItemFactory(name="午餐A", meal_types=["lunch"])

    result = client_anon.post_json(FOOD_PURE_RANDOM, {"meal_type": "breakfast"})

    assert result.status == 200
    assert result.payload["recommendation"]["food"]["name"] == "早餐A"


def test_无匹配食物返回404(client_anon, db):
    FoodItemFactory(name="仅晚餐", meal_types=["dinner"])

    result = client_anon.post_json(FOOD_PURE_RANDOM, {"meal_type": "breakfast"})

    assert result.status == 404
    assert result.payload["success"] is False
    assert "没有找到符合条件的食物" in result.payload["error"]


def test_无效JSON返回400(client_anon, db):
    """json.JSONDecodeError 被单独捕获成 400，不能被通用 except 吞成 500。"""
    raw = client_anon.client.post(
        FOOD_PURE_RANDOM, data="not-json", content_type="application/json"
    )

    assert raw.status_code == 400, f"期望 400，实际 {raw.status_code}"
    assert raw.json()["success"] is False


def test_登录用户随机推荐会写会话与历史(auth_client, user, db):
    """主流程：造数据 -> 调接口 -> 断言数据库状态变化。"""
    from apps.tools.models.legacy_models import FoodHistory, FoodRandomizationSession

    FoodItemFactory(name="食物A")
    FoodItemFactory(name="食物B")
    FoodItemFactory(name="食物C")

    result = auth_client.post_json(FOOD_PURE_RANDOM, {"meal_type": "lunch"})

    assert result.status == 200, f"期望 200，实际 {result.status}: {result.payload!r}"
    session_id = result.payload["recommendation"]["session_id"]
    assert session_id is not None, "登录用户应拿到 session_id"

    session = FoodRandomizationSession.objects.get(id=session_id)
    assert session.user_id == user.id
    assert session.status == "completed"
    histories = FoodHistory.objects.filter(session=session)
    assert histories.count() >= 1, "应写入至少一条 FoodHistory"
    assert all(h.user_id == user.id for h in histories), "历史记录应归属当前用户"


def test_统计接口反映真实数据(auth_client, user, db):
    # session 与 food_item 必须复用同一条 FoodItem，否则两个 SubFactory
    # 会各自级联造一条，把 total_foods 撑到 4，测的就不是统计逻辑了。
    chinese = FoodItemFactory(name="中餐1", cuisine="chinese", tags=["素食"])
    FoodItemFactory(name="西餐1", cuisine="western", tags=["高蛋白"])
    FoodHistoryFactory(
        user=user,
        food_item=chinese,
        session__user=user,
        session__selected_food=chinese,
    )

    result = auth_client.get(FOOD_STATISTICS)

    assert result.status == 200
    stats = result.payload["stats"]
    assert stats["total_foods"] == 2
    assert stats["total_recommendations"] == 1
    assert stats["cuisine_distribution"].get("chinese") == 1
    assert stats["cuisine_distribution"].get("western") == 1
    assert stats["meal_type_distribution"].get("lunch") == 2
    assert stats["user_stats"]["total_recommendations"] == 1
    assert stats["most_popular_food"] is not None


def test_历史接口只返回自己的记录且支持分页(auth_client, user, other_user, db):
    own = [FoodHistoryFactory(user=user) for _ in range(3)]
    FoodHistoryFactory(user=other_user)

    result = auth_client.get(FOOD_HISTORY, limit=2, offset=0)

    assert result.status == 200
    body = result.payload
    assert body["pagination"]["total"] == 3, "历史未按用户隔离"
    assert body["pagination"]["has_more"] is True
    assert len(body["history"]) == 2
    own_ids = {h.id for h in own}
    assert all(r["id"] in own_ids for r in body["history"])

    page2 = auth_client.get(FOOD_HISTORY, limit=2, offset=2)
    assert page2.status == 200
    assert len(page2.payload["history"]) == 1
    assert page2.payload["pagination"]["has_more"] is False


def test_评分接口写入评分并更新受欢迎度(auth_client, user, db):
    """缺必填/越界 -> 400；正常 -> 200 + DB 状态变化。"""
    from apps.tools.models.legacy_models import FoodHistory, FoodItem

    food = FoodItemFactory(name="待评分食物", popularity_score=0.0)
    session = FoodRandomizationSessionFactory(user=user, selected_food=food)
    history = FoodHistoryFactory(user=user, session=session, food_item=food)

    bad = auth_client.post_json(FOOD_RATE, {"session_id": session.id, "rating": 6})
    assert bad.status == 400, f"越界评分应 400，实际 {bad.status}: {bad.payload!r}"
    assert "1-5" in bad.payload["error"]

    result = auth_client.post_json(
        FOOD_RATE, {"session_id": session.id, "rating": 5, "feedback": "很好"}
    )
    assert result.status == 200, f"期望 200，实际 {result.status}: {result.payload!r}"
    assert result.payload["data"]["rating"] == 5

    history.refresh_from_db()
    food.refresh_from_db()
    assert history.rating == 5
    assert history.feedback == "很好"
    assert food.popularity_score == 1.0, "5 分应换算成 popularity_score=1.0"


def test_评分接口未登录被拒绝(client_anon, db):
    """rate 是唯一带 @login_required 的 API，未登录应 302 而非静默成功。"""
    result = client_anon.post_json(FOOD_RATE, {"rating": 5})

    assert result.status == 302, f"期望 302，实际 {result.status}: {result.payload!r}"


def test_无历史记录时评分返回404(auth_client, db):
    result = auth_client.post_json(FOOD_RATE, {"rating": 5})

    assert result.status == 404, f"期望 404，实际 {result.status}: {result.payload!r}"
    assert result.payload["success"] is False
