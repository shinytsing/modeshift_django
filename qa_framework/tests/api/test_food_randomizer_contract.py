"""food_randomizer 批次 1：页面鉴权 + 4 个 API 的响应契约。

事实来源（只读勘察，未改业务代码）：
- apps/tools/urls.py:911, 1260-1263
- apps/tools/legacy_views.py:7341（页面 @login_required）
- apps/tools/views/food_randomizer_views.py（4 个 API）

鉴权事实：4 个 API 全部 @csrf_exempt，但只有 rate 带 @login_required；
pure-random / statistics / history 匿名可访问（匿名时返回空历史、全局统计）。
页面的 @login_required 是普通 Django 视图，未登录返回 302 跳转，不是 401/403。
"""

from __future__ import annotations

import pytest

from tests.endpoints import (
    FOOD_HISTORY,
    FOOD_PURE_RANDOM,
    FOOD_RANDOMIZER_PAGE,
    FOOD_RATE,
    FOOD_STATISTICS,
)
from tests.utils.schema import assert_error_envelope, assert_json_schema

pytestmark = [pytest.mark.smoke, pytest.mark.contract]

STATS_SCHEMA = {
    "type": "object",
    "required": ["success", "stats"],
    "properties": {
        "success": {"type": "boolean"},
        "stats": {
            "type": "object",
            "required": [
                "total_foods",
                "total_recommendations",
                "cuisine_distribution",
                "meal_type_distribution",
                "weekly_usage",
                "user_stats",
                "health_metrics",
            ],
            "properties": {
                "total_foods": {"type": "integer", "minimum": 0},
                "total_recommendations": {"type": "integer", "minimum": 0},
                "most_popular_food": {"type": ["string", "null"]},
                "cuisine_distribution": {"type": "object"},
                "meal_type_distribution": {"type": "object"},
                "weekly_usage": {"type": "array"},
                "user_stats": {"type": "object"},
                "health_metrics": {"type": "object"},
            },
        },
    },
}

HISTORY_SCHEMA = {
    "type": "object",
    "required": ["success", "history", "pagination"],
    "properties": {
        "success": {"type": "boolean"},
        "history": {"type": "array"},
        "pagination": {
            "type": "object",
            "required": ["total", "limit", "offset", "has_more"],
            "properties": {
                "total": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer"},
                "offset": {"type": "integer"},
                "has_more": {"type": "boolean"},
            },
        },
    },
}


def test_页面未登录跳转首页并带上原目标(client_anon):
    """页面是 @login_required 的普通 Django 视图，未登录应 302。

    实测：项目 LOGIN_URL 指向首页 `/`，Location 形如 `/?next=/tools/food_randomizer/`。
    断言只锁「302 + 保留 next 目标」，不写死跳转路径 —— 换登录页配置不会假红。
    """
    result = client_anon.get(FOOD_RANDOMIZER_PAGE)

    assert result.status == 302, f"期望 302，实际 {result.status}"
    location = result.headers.get("Location", "")
    assert "next=" in location and FOOD_RANDOMIZER_PAGE in location, f"未保留原目标: {location!r}"


def test_页面登录后返回200(auth_client):
    result = auth_client.get(FOOD_RANDOMIZER_PAGE)

    assert result.status == 200, f"期望 200，实际 {result.status}: {result.text[:200]}"
    assert "食物" in result.text or "food" in result.text.lower(), "页面未渲染出预期内容"


def test_纯随机接口空库返回404带错误信封(client_anon, db):
    """没有任何食物时返回 404 + success:false，而不是 200 空结果。"""
    result = client_anon.post_json(FOOD_PURE_RANDOM, {})

    assert result.status == 404, f"期望 404，实际 {result.status}: {result.payload!r}"
    assert_error_envelope(result.payload)


def test_统计接口空库返回完整结构(client_anon, db):
    result = client_anon.get(FOOD_STATISTICS)

    assert result.status == 200, f"期望 200，实际 {result.status}: {result.payload!r}"
    assert_json_schema(result.payload, STATS_SCHEMA, context="statistics 空库")
    assert result.payload["stats"]["total_foods"] == 0
    assert len(result.payload["stats"]["weekly_usage"]) == 7, "周使用统计应固定 7 天"


def test_历史接口匿名返回空分页(client_anon):
    """匿名时返回空历史而非 401/403 —— 这是实测行为，锁定它防止静默改鉴权。"""
    result = client_anon.get(FOOD_HISTORY)

    assert result.status == 200, f"期望 200，实际 {result.status}: {result.payload!r}"
    assert_json_schema(result.payload, HISTORY_SCHEMA, context="history 匿名")
    assert result.payload["history"] == []
    assert result.payload["pagination"]["total"] == 0
