# /tools/food_randomizer/ 完整分析（代码 + API）

> 生成方式：只读解析 `apps/tools/urls.py`、`apps/tools/legacy_views.py`、
> `apps/tools/views/food_randomizer_views.py`、`apps/tools/models/legacy_models.py`、
> `apps/tools/models/nutrition_models.py`、`templates/tools/food_randomizer.html`，
> 再用 `qa_framework` 的 sqlite 内存库逐条实测。业务代码一行未改。
> 日期：2026-12-10　｜　基线：`qa_framework`，`qafw_config.settings.test`

## 1. 范围与路由事实

根路由 `urls.py:147` 把 `tools/` 挂到 `apps.tools.urls`（namespace=`tools`）。
实际注册（`reverse` 实测一致）：

| # | 路径 | 方法 | 视图 | 鉴权 | 写操作 | 外部依赖 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `/tools/food_randomizer/` | GET | `legacy_views.food_randomizer` | `@login_required` | 否 | 无 |
| 1 | `/tools/api/food-randomizer/pure-random/` | POST | `food_randomizer_pure_random_api` | 无（匿名可用） | 是（登录时） | 无 |
| 2 | `/tools/api/food-randomizer/statistics/` | GET | `food_randomizer_statistics_api` | 无（匿名可用） | 否 | 无 |
| 3 | `/tools/api/food-randomizer/history/` | GET | `food_randomizer_history_api` | 无（匿名返回空） | 否 | 无 |
| 4 | `/tools/api/food-randomizer/rate/` | POST | `food_randomizer_rate_api` | `@login_required` | 是 | 无 |

补充事实：

- 4 个 API 全部 `@csrf_exempt` + `@require_http_methods`，**不是 DRF**，是普通 Django 函数视图 + `JsonResponse`。
  所以 `force_authenticate` 无效，必须用 `force_login`（session）。
- 页面的 `LOGIN_URL` 指向首页 `/`：未登录实测 302 → `/?next=/tools/food_randomizer/`，**不是** `/accounts/login/`。
- 前端模板（2029 行）实际只调用 `pure-random`（1653、1704 行）和 `rate`（1965 行）。
  `statistics` / `history` 无前端调用，属于遗留接口。
- 数据模型两套且不同表：`FoodItem`（legacy_models，业务主表）与 `FoodNutrition`（nutrition_models，营养域）。
  `FoodRandomizationLog.food` 指向 `FoodNutrition`，`FoodHistory.food_item` 指向 `FoodItem`。

## 2. 代码分析

### 2.1 依赖与副作用

- `pure_random` 登录时写 3 张表：`FoodRandomizationSession` 1 条、`FoodHistory` 1 主 + N 备选；
  匿名时不写库，`session_id` 返回 `None`。
- `rate` 写 `FoodHistory.rating/feedback`，并回写 `FoodItem.popularity_score = 平均分 / 5`。
- 无 Celery、无爬虫、无第三方 API、无邮件。全部外部调用为 0 —— 这是该模块**适合自动化**的主因。
- `food_to_dict` 会 `os.path.exists` 检查 `settings.STATIC_ROOT` / `MEDIA_ROOT` 下的图片；
  测试 settings 把 `BASE_DIR` 指到临时目录，因此图片一律回退默认图。属环境差异，不影响契约断言。

### 2.2 `_calculate_food_health_score`（23-125 行）

纯函数，按蛋白/脂肪/碳水/纤维/钠/糖 6 项 + 健康标签加分，clamp 到 0-100。
实测：零卡路里不除零；高蛋白低脂高纤维低钠低糖配置分数显著高于高脂高糖配置；`tags=None` 不崩。

可疑口径（非阻断）：
- `sodium=0` 时假设 500mg、`sugar=0` 时假设 10g（80、93 行）——把「数据缺失」当成「中等水平」，会拉低本来该高分的食物。
- `nutrition` 字典里 `calcium/iron/vitamin_c` 恒为 0（273-275 行），`is_healthy` 恒为 `True`（310 行），
  `health_metrics.healthy_foods_count` 直接等于 `FoodItem.objects.count()`（426 行）——
  这些字段没有真实语义，前端若据此展示会误导。

### 2.3 数据库与时间处理

- 155 行 `datetime.now() - timedelta(days=3)`、324 行 `completed_at=datetime.now()`、
  412 行 `datetime.now().date()` 用的是 **naive datetime**；项目 `USE_TZ=True`。
  实测 3 条 `RuntimeWarning: DateTimeField ... received a naive datetime`。
  在 PostgreSQL 上会按 UTC 解释，与本地时间差 8 小时，跨天边界的「最近 3 天」「周使用统计」会算错。
- 379-382 行注释说明 SQLite 不支持 JSONField `contains`，改成 Python 层过滤 —— 正确规避，但
  `available_foods = list(queryset)` 会全表加载。当前食物条目少，规模化后是性能点。

## 3. API 分析（契约与错误码）

| API | 请求 | 成功 | 失败码 | 实测失败原因 |
| --- | --- | --- | --- | --- |
| pure-random | JSON: `cuisine_type`(all), `meal_type`(all), `exclude_recent`(true) | 200 `{success, recommendation}` | 404 无匹配食物 / 400 非法 JSON / 500 其它 | 500 会把异常原文透出 |
| statistics | 无参数 | 200 `{success, stats}` | 500 其它 | 同上 |
| history | query: `limit`(20), `offset`(0) | 200 `{success, history, pagination}` | 500 其它 | `limit` 非整数 → 500 |
| rate | JSON: `session_id`, `rating`(1-5), `feedback` | 200 `{success, message, data}` | 400 评分越界 / 404 无记录 / 302 未登录 / 500 其它 | 字符串 rating → 500 |

响应结构要点：

- `recommendation.food` 含 `id/name/cuisine/meal_type/calories/health_score/nutrition/tags/image_url`
  及 3 个布尔标记；`alternatives` 最多 3 条；`confidence` 是 `random.randint(70,95)`。
  **随机性**：用例只断言「属于候选集」「不重复」，不写死具体值。
- `stats` 含 `total_foods/total_recommendations/most_popular_food/cuisine_distribution/
  meal_type_distribution/weekly_usage(固定7天)/user_stats/health_metrics`。
  匿名时 `user_stats={}`，登录时含 `total_recommendations/favorite_cuisine/healthy_choices`。
- `history` 按 `user` 过滤、`-created_at` 排序，`pagination.has_more` 由 `offset+limit < total` 计算。
  匿名返回 `history=[]`、`total=0`（**200 而非 401/403**）。

## 4. 自动化就绪评分表

| 接口 | 环境稳定 | 数据可造可清 | 鉴权可程序化 | 断言明确 | 依赖可 mock | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 页面 GET | ✅ | ✅ | ✅ force_login | ✅ 302/200 | ✅ 无 | **可自动化（已覆盖）** |
| 1 pure-random | ✅ | ✅ factory | ✅ | ✅ 候选集断言 | ✅ 无外部 | **可自动化（已覆盖）** |
| 2 statistics | ✅ | ✅ | ✅ | ✅ 全字段 schema | ✅ | **可自动化（已覆盖）** |
| 3 history | ✅ | ✅ | ✅ | ✅ 分页+隔离 | ✅ | **可自动化（已覆盖）** |
| 4 rate | ✅ | ✅ | ✅ | ✅ DB 状态变化 | ✅ | **可自动化（已覆盖）** |
| 健康评分纯函数 | ✅ | ✅ build() | - | ✅ 0-100 边界 | ✅ | **可自动化（已覆盖）** |

结论：**该模块 5 个接口全部可自动化，无「暂缓 / 仅手工」项**。与 `grading` 上传成功分支（同步 OCR+LLM）
和 `/api/tests/run/`（起 pytest 子进程）不同，food_randomizer 没有不可控外部依赖。

刻意不测：前端 2029 行模板的视觉渲染与交互（属 Web/Playwright 层职责）、
随机结果的具体值（flaky）、静态图片文件是否真实存在（环境相关）。

## 5. 缺陷清单（已登记，未修，均为 strict xfail）

| ID | 严重度 | 现象 | 源码证据 | 用例 |
| --- | --- | --- | --- | --- |
| **BUG-F01** | 中 | `limit=abc` 返回 500 而非 400，且错误体泄露 `invalid literal for int()` | `food_randomizer_views.py:447`，被 `:508` 的 `except Exception` 吞掉 | `test_food_randomizer_defects.py::test_历史接口非法limit应返回400而非500` |
| **BUG-F02** | 中 | `rating="5"`（字符串）触发 TypeError → 500，而非 400 | `:525` `rating < 1 or rating > 5` 未做类型校验，被 `:597` 吞掉 | `...::test_评分接口非整数rating应返回400而非500` |
| **BUG-F03** | 高 | `exclude_recent` 把 `FoodRandomizationLog.food_id`（指向 `FoodNutrition`）拿去 `exclude(FoodItem.id)`，跨表 ID 混用 | `:155-158` | `...::test_排除最近食用应按FoodItem排除而非FoodNutrition的ID` |
| **BUG-F04** | 高 | 传不存在的 `session_id` 会静默回退到「用户最新一条」记录评分，写脏数据 | `:529-561` 三级 fallback | `...::test_评分传不存在的session应返回404而非给最新记录打分` |
| **BUG-F05** | 中（安全） | 4 个 API 的 500 响应统一用 `error: f"...{str(e)}"`，把 ORM/异常原文透给前端 | `:359, :438, :510, :599` | `...::test_服务端错误不应把异常文本返回给客户端` |
| **BUG-F06** | 低 | naive `datetime.now()` 写入 TZ-aware 字段，实测 3 条 RuntimeWarning；PostgreSQL 上会差 8 小时 | `:154, :324, :412` | 由全量跑的 warnings 捕获，未单独 xfail |

修复优先级：F03 / F04（数据正确性）> F01 / F02 / F05（契约与信息泄露）> F06（时间口径）。

### 5.1 xfail 真实性校验（防假绿）

用 `--runxfail` 把 5 条强制当普通用例跑，全部精确红在「期望的正确行为」，
没有一条是构造失败 / DB 没连上 / import 报错：

| ID | `--runxfail` 实际断言消息 |
| --- | --- |
| F01 | `期望 400，实际 500: {'error': "获取历史失败: invalid literal for int() with base 10: 'not-a-number'"}` |
| F02 | `期望 400，实际 500: {'error': "评分提交失败: '<' not supported between instances of 'str' and 'int'"}` |
| F03 | `...不应排除 FoodItem；实际 404: {'error': '没有找到符合条件的食物'}` |
| F04 | `未知 session 应 404，实际 200: {'message': '评分提交成功', 'data': {'food_name': 'qafw_food_2'}}` |
| F05 | `错误响应泄露了内部异常: "获取历史失败: invalid literal for int() with base 10: 'oops'"` |

F04 的证据尤其明确：传了不存在的 `session_id=99999999`，接口仍返回「评分提交成功」并
给另一条记录（`qafw_food_2`）打了 5 分 —— 静默写脏数据已复现。

## 6. 执行结果

命令（分批，每批跑绿再下一批）：

```
cd qa_framework && PYTHONPATH=../qa_framework/tools/envfix \
  ../.venv311/bin/python -m pytest --rootdir=. tests -q -p no:cacheprovider
```

| 批次 | 范围 | 结果 |
| --- | --- | --- |
| 1 | 契约与鉴权 | 5 passed |
| 2 | 主流程/过滤/副作用/评分/历史 | 11 passed |
| 3 | 已定位缺陷（strict xfail） | 5 xfailed |
| 4 | 边界/方法约束/健康评分 | 10 passed |
| 新增合计 | `test_food_randomizer_*.py` | **26 passed, 5 xfailed** |
| 全量回归 | `qa_framework/tests` | **64 passed, 20 xfailed, EXIT=0** |

新增文件：

- `tests/api/test_food_randomizer_contract.py`（5）
- `tests/api/test_food_randomizer_business.py`（11）
- `tests/api/test_food_randomizer_defects.py`（5 xfail）
- `tests/api/test_food_randomizer_edge.py`（10）
- `tests/endpoints.py` 追加 5 个路径常量
- `tests/factories/__init__.py` 追加 6 个工厂

未验证：CI runner 上的执行、生产环境（PostgreSQL）行为、前端浏览器交互。
