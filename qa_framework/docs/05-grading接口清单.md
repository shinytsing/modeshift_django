# grading 域接口清单（附录）

> 本文只覆盖 `apps.grading`。全局的域划分、存活状态实测、表结构核对见 `01-系统探索.md`。
> 保留本文是因为它包含 grading 的字段级事实（serializer 必填项、分页、错误信封），
> 这些细节对写 grading 用例仍然有用。

> 生成方式：从 `urls.py` / `apps.grading.urls` 递归解析实际路由，再逐个读视图源码与 serializer，
> 而不是抄接口文档。文档会过时，代码不会骗人。
> 生成时间：2026-12-09　｜　被测项目：modeshift_django　｜　基线提交：见 `git rev-parse HEAD`

## 0. 环境事实（先于用例确认，否则后面全是假绿）

| 项 | 事实 | 对测试的影响 |
| --- | --- | --- |
| settings 入口 | `config/settings/` 下有 15 个文件，`base.py` 的 DATABASES 用 `django_db_connection_pool` 后端 | 该包**不在** `requirements.txt` 里，本地 `django.setup()` 直接报 `ImproperlyConfigured`。测试必须整体覆盖 DATABASES，不能只改 NAME |
| 可用 settings | `config.settings.testing` 虽存在，但 INSTALLED_APPS 漏了 `allauth.*` 与 `apps.grading` | 用它会在 import 阶段就炸（`EmailAddress doesn't declare an app_label`）。**不可用** |
| 数据库 | sqlite `:memory:` 下 173 个 model 的迁移可以全部跑通 | 证明业务模型本身与 PostgreSQL 没有强耦合，测试可以用内存库 |
| import 期副作用 | `cookie_manager.py:308` 模块级实例化 → `__init__` 里 `Path("cookies").mkdir()`；`clash_service.py:729` 模块级实例化 → `BASE_DIR/clash_embedded.mkdir()`；`apps/tools/urls.py:418` import 即触发 | 只要加载 urlconf 就往项目目录落盘。实测目录已存在时 `mkdir(exist_ok=True)` 抛 EEXIST → 换机器红绿不一致。测试把 `BASE_DIR` 与 CWD 指到临时目录规避，**业务代码不改** |
| 外部依赖 | OCR（easyocr/pytesseract）、LLM（zhipu/gemini）、爬虫（boss_zhipin_playwright）、Celery | 测试期间通过 `tests/utils/external.py` 在库层（requests/httpx/smtplib）统一拦截 |

## 1. 鉴权事实

| 项 | 事实 | 证据 | 测试写法 |
| --- | --- | --- | --- |
| 默认认证 | DRF + session 认证，`IsAuthenticated` | `apps/grading/views.py:39` | 用 `force_authenticate` 造登录态 |
| 未登录状态码 | **403**，不是 401，body 为 `{"detail": "身份认证信息未提供。"}` | 实测 `GET /api/grading/submissions/` | 断言 `in (401, 403)`，不写死 |
| 分页 | DRF 全局分页开启，返回 `{count,next,previous,results}` | 实测 | schema 断言四字段 |

## 2. 业务接口清单（apps.grading，唯一真正用 DRF 写的模块）

| # | 路径 | 方法 | 视图 | 鉴权 | 写操作 | 外部依赖 | 数据隔离 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `/api/grading/` | GET | APIRootView | 无 | 否 | 无 | - |
| 2 | `/api/grading/subjects/` | GET | `get_available_subjects` | IsAuthenticated | 否 | 无（纯字典） | - |
| 3 | `/api/grading/submissions/` | GET/POST | `HomeworkSubmissionViewSet` | IsAuthenticated | POST 写 | POST 会触发 OCR+LLM | `filter(user=request.user)` |
| 4 | `/api/grading/submissions/{pk}/` | GET/PUT/PATCH/DELETE | 同上 | IsAuthenticated | 是 | 无 | 同 get_queryset，他人资源 → 404 |
| 5 | `/api/grading/submissions/upload/` | POST | `upload` action | IsAuthenticated | 是 | **OCR + LLM 同步调用** | 按 user |
| 6 | `/api/grading/submissions/result/` | GET | `result` action | IsAuthenticated | 否 | 无 | 按 user |
| 7 | `/api/grading/status/{task_id}/` | GET | `homework_status` | IsAuthenticated | 否 | 无 | 按 user |
| 8 | `/api/grading/papers/` | GET/POST | `GeneratedPaperViewSet` | IsAuthenticated | 是 | POST 不调外部 | 按 user |
| 9 | `/api/grading/papers/{pk}/` | GET/PUT/PATCH/DELETE | 同上 | IsAuthenticated | 是 | 无 | 按 user |
| 10 | `/api/grading/papers/generate/` | POST | `generate` action | IsAuthenticated | 是 | **调用 LLM 出题** | 按 user |
| 11 | `/api/tests/*`（6 个） | GET/POST | `apps.testing.views` | 函数视图，抓取全局测试状态 | 是（会跑子进程） | 启动 pytest 子进程 | **无 user 概念，所有人可触发** |

> `/api/tests/run/` 会真的起 pytest 子进程，属于典型的「不能进 CI 的接口」，见第 4 节评分表。

## 3. 权限实现事实（决定越权用例怎么写）

- `HomeworkSubmissionViewSet.get_queryset()` 与 `GeneratedPaperViewSet.get_queryset()` 都是 `self.queryset.filter(user=self.request.user)`。
- 因此越权读他人资源表现为 **404**，而非 403。用例断言 404，并在断言消息里写清原因，防止后续被「优化」成 403 时无声回归。
- 管理员（is_staff）在 API 层没有额外放行，只有 `/users/admin/*` 那套独立路由走 is_staff 判断。用例已覆盖「admin 也不能绕过隔离」。

## 4. API05 自动化就绪评分表

评分口径（五条全过才可自动化）：

| 接口 | 环境稳定 | 数据可造可清 | 鉴权可程序化 | 断言明确 | 依赖可 mock | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 `/api/grading/` | ✅ | ✅ | ✅ | ⚠️ 仅路由表 | ✅ | **可自动化** |
| 2 `/api/grading/subjects/` | ✅ | ✅ 无需造数 | ✅ | ✅ | ✅ | **可自动化** |
| 3 `submissions/` GET | ✅ | ✅ factory | ✅ | ✅ | ✅ | **可自动化（已覆盖）** |
| 3 `submissions/` POST | ✅ | ✅ | ✅ | ⚠️ 会触发外部 | ❌ 同步 OCR/LLM | **暂缓**（需先把副作用改成异步） |
| 4 `submissions/{pk}/` | ✅ | ✅ | ✅ | ✅ | ✅ | **可自动化（已覆盖 GET）** |
| 5 `submissions/upload/` 校验分支 | ✅ | ✅ | ✅ | ✅ | ✅ 校验失败不触达外部 | **可自动化（已覆盖）** |
| 5 `submissions/upload/` 成功分支 | ❌ | ✅ | ✅ | ❌ | ❌ | **仅手工 + mock 断言** |
| 6 `submissions/result/` | ✅ | ✅ | ✅ | ✅ 缺参 400 可断言 | ✅ | **可自动化**（下一批） |
| 7 `status/{task_id}/` | ✅ | ✅ | ✅ | ✅ | ✅ | **可自动化（已覆盖）** |
| 8/9 `papers/` | ✅ | ✅ | ✅ | ✅ | ✅ | **可自动化**（下一批） |
| 10 `papers/generate/` | ❌ | ✅ | ✅ | ❌ | ❌ | **暂缓**（强依赖 LLM） |
| 11 `/api/tests/*` | ❌ | ❌ | ❌ 无 user | ❌ | ❌ | **仅手工**（并建议业务侧加权限） |

## 5. 已知缺陷（本轮发现，未修，进 backlog）

| ID | 现象 | 证据 | 影响 | 用例 |
| --- | --- | --- | --- | --- |
| BUG-001 | 不存在的 `task_id` 查询状态返回 **500** 而非 404 | `apps/grading/views.py:764` 的 `except Exception` 吞掉 `get_object_or_404` 的 Http404 | 监控假告警、把 ORM 异常文本透给前端、客户端误重试 | `test_grading_known_defect_404.py`（strict xfail） |
| BUG-002 | 上传成功分支在**请求内同步**跑 OCR+LLM | `apps/grading/views.py:128` | 网关超时、worker 被占、无法自动化 | 见评分表 #5 成功分支 |
| RISK-001 | `/api/tests/run/` 无鉴权可直接触发 pytest 子进程 | `urls.py:125` + `apps/testing/views.py` | 任意人可耗 CPU | 未覆盖，建议业务侧先修 |

## 6. 本轮刻意不测的内容（评审会问「为什么」）

| 不测 | 原因 |
| --- | --- |
| OCR 识别准确率 | 属于模型质量，不是接口契约；应作为 `ai_eval` 离线集单独评估，混进 API 用例会让 CI 概率性红 |
| LLM 批改结果正确性 | 同上，且结果不确定，无法写稳定断言 |
| `boss_zhipin_*` 爬虫链路 | 依赖第三方站点结构与登录态，随时变；只能手工验证 + mock 断言解析逻辑 |
| 全量 886 条路由 | 其中绝大多数是页面视图与静态资源，合同测试价值远低于成本；先做有 DRF 契约的模块 |
| 前端渲染 | 属 Web 层（UAT/Playwright）职责，本框架只覆盖接口层 |
