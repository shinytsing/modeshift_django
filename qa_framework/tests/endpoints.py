"""被测接口的事实来源。

单个文件集中维护 URL，避免同一个路径在十几个用例里被硬编码三四种写法。
路径均来自项目 urls.py / apps.grading.urls 的实际注册，
与 docs/api-inventory.md 一一对应。
"""

from __future__ import annotations

# 健康检查（函数视图，无鉴权）
HEALTH = "/health/"

# 学科字典（函数视图 + @api_view，IsAuthenticated）
GRADING_SUBJECTS = "/api/grading/subjects/"

# 作业提交（DRF ModelViewSet，IsAuthenticated，get_queryset 按 user 过滤）
GRADING_SUBMISSIONS = "/api/grading/submissions/"
GRADING_SUBMISSION_DETAIL = "/api/grading/submissions/{pk}/"
GRADING_SUBMISSION_UPLOAD = "/api/grading/submissions/upload/"

# 作业状态（函数视图 + @api_view，IsAuthenticated）
GRADING_STATUS = "/api/grading/status/{task_id}/"

# 生成试卷（DRF ModelViewSet，IsAuthenticated，按 user 过滤）
GRADING_PAPERS = "/api/grading/papers/"

# --- users 域（普通 Django 视图 + JsonResponse，鉴权靠 session + 自定义装饰器）---
LOGIN_API = "/users/api/login/"
LOGOUT_API = "/users/api/logout/"
SESSION_STATUS_API = "/users/api/session-status/"
ADMIN_USER_PAGE = "/users/admin/users/"
ADMIN_CHANGE_STATUS = "/users/api/admin/change-status/{user_id}/"
ADMIN_CHANGE_MEMBERSHIP = "/users/api/admin/change-membership/{user_id}/"
ADMIN_CHANGE_ROLE = "/users/api/admin/change-role/{user_id}/"


def submission_detail(pk) -> str:
    return GRADING_SUBMISSION_DETAIL.format(pk=pk)


def submission_status(task_id) -> str:
    return GRADING_STATUS.format(task_id=task_id)


def admin_change_status(user_id) -> str:
    return ADMIN_CHANGE_STATUS.format(user_id=user_id)


def admin_change_membership(user_id) -> str:
    return ADMIN_CHANGE_MEMBERSHIP.format(user_id=user_id)


def admin_change_role(user_id) -> str:
    return ADMIN_CHANGE_ROLE.format(user_id=user_id)


# --- tools 域：/tools/food_randomizer/ 及配套 4 个 API -----------------------
# 路径来自 apps/tools/urls.py:911 / 1260-1263，实测 reverse 结果与下列常量一致。
FOOD_RANDOMIZER_PAGE = "/tools/food_randomizer/"
FOOD_PURE_RANDOM = "/tools/api/food-randomizer/pure-random/"
FOOD_STATISTICS = "/tools/api/food-randomizer/statistics/"
FOOD_HISTORY = "/tools/api/food-randomizer/history/"
FOOD_RATE = "/tools/api/food-randomizer/rate/"
