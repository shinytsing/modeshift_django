# 07 · food_randomizer UI 测试说明（REQ-002 姐妹篇）

> 对应需求：`test-agent/spec/requirements/REQ-002.md`
> 用例规格：`test-agent/spec/cases/REQ-002.yaml`
> 可执行实现：`qa/ui/test_food_randomizer_ui.py`
> API 姐妹篇：`qa_framework/docs/06-food_randomizer分析.md`

## 1. 本轮做了什么

按「读代码与往期文档 → 反推需求 → 按需求点选场景 → 写 UI 用例 → 执行 → 自我验收」。
**没有复用 `qa/ui/` 里既有的 8 个 Playwright 文件**，本轮 10 条用例全部新写，且都可追溯到 REQ-002 的 AC 编号。

仓库里没有该功能的原始 PRD，需求文件由下列材料反推（每条 AC 的来源见 REQ-002「需求来源」表）：

| 材料 | 类型 |
| --- | --- |
| `templates/tools/food_randomizer.html`（2029 行） | 代码（UI 文案、DOM、交互） |
| `apps/tools/legacy_views.py` / `views/food_randomizer_views.py` / `urls.py` | 代码（页面鉴权、4 个 API、路由） |
| `apps/tools/management/commands/create_complete_office_food_library.py` | 代码（餐次/菜系/tags 业务分类） |
| `docs/MODESHIFT_PRODUCT_GUIDE.md` §6 | 往期 MD（产品定位：生活模块·吃饭随机选择） |
| `qa_framework/docs/06-food_randomizer分析.md` | 往期 MD（API 契约与 F01~F06 缺陷） |
| `test-agent/spec/README.md` | 往期 MD（需求文件与用例 YAML 的格式规范） |
| `apps/tools/tests/test_food_randomizer_views.py` | 代码（既有测试意图） |

**需求与实现不一致的地方单列为「已知偏差」，不写成需求**（REQ-002 末尾 D1~D4）。

## 2. UI 代码事实清单

| 项 | 事实 | 证据 |
| --- | --- | --- |
| 页面 | `@login_required`，render 模板，context 仅 `user` | `legacy_views.py` 7341 行 |
| 未登录跳转 | `LOGIN_URL="/"`，302 → `/?next=/tools/food_randomizer/` | 实测 AC-1 |
| 筛选 | 5 组：餐种 4 / 心情 6 / 菜系 6 / 价格 3 / 忌口 6（复选） | 模板 1313-1425 |
| 默认值 | 午餐 / 混合 / 开心 / 经济实惠 | 模板 `checked` + DOMContentLoaded 2006-2011 |
| 原生控件 | `input[type=radio]` 被 CSS `display:none`，用户点的是 `<label for=...>` | 模板 175/236/297/358；实测 `display:none` |
| 主流程 | `startRandomization()` → POST pure-random → 3s 后 `showResult()` | 模板 1637-1694 |
| 纯随机 | `startPureRandomization()` 固定 body `all/all/exclude_recent=true` | 模板 1696-1745 |
| 结果区 | `#resultContainer`：`foodName` / `foodDescription` / `ingredientsList` / `nutritionInfo` / `alternativeGrid` | 模板 1462-1500 |
| 备选切换 | 点卡片 → `showResult(food, alternatives.filter(...))` | 模板 1897-1900 |
| 评分弹窗 | `showRatingModal` / `updateStars` / `quickRate` / `submitRating` | 模板 1924-1989 |
| 前端调用 API | 仅 `pure-random` ×2 处、`rate` ×1 处；statistics/history 未被前端调用 | 模板 1653/1704/1965 |
| CSRF | 模板无 `{% csrf_token %}`，`X-CSRFToken` 恒为 null；依赖两个 API 的 `@csrf_exempt` | 模板全文 + `views` 128/514 行 |
| 错误反馈 | 只用 `alert()`，DOM 无反馈 | 模板 1672/1686/1691/1958 |

## 3. 需求点 → 场景选择

| AC | 场景 | 是否选 | 理由 |
| --- | --- | --- | --- |
| AC-1 | 未登录拦截 / 登录可访问 | ✅ | 只读、稳定，鉴权边界必测 |
| AC-2/3 | 五组控件数量 + 默认值 + 初始状态 | ✅ | 纯 DOM 断言，无随机性 |
| AC-4 | 开始选择把菜系/餐种带入请求 | ✅ | 前后端连通 + 请求体契约，走真实 API |
| AC-5 | 结果区渲染名称/描述/食材/营养/备选 | ✅ | 固定响应隔离渲染逻辑，断言明确 |
| AC-6 | 纯随机忽略筛选 | ✅ | 请求体契约，可精确断言 |
| AC-7 | 备选卡片切换主结果 | ✅ | 纯前端交互，可精确断言 |
| AC-8 | 失败提示并重置 UI | ✅ | 用 route 模拟失败，不依赖真实数据 |
| AC-9 | 评分弹窗星星/快捷评分/未评分拦截 | ✅ | 只验弹窗，不提交写库 |
| AC-10 | 心情/价格/忌口影响请求 | ✅ | 期望正确行为，做成 strict xfail 保留缺陷证据 |
| — | 真实评分提交写库 | ❌ | `rate` 有 F04（未知 session 静默回退），避免产生脏数据；API 层已覆盖 |
| — | 图片视觉正确性 / 老虎机动画 | ❌ | 依赖 21 张本地图与浏览器渲染，仅手工 |
| — | statistics / history 页面化 | ❌ | 前端未调用，06 文档已在 API 层覆盖 |
| — | 真实 LLM / 视觉模型 | ❌ | 本页不涉及 |

## 4. 自动化就绪评分

| 接口/场景 | 环境稳定 | 数据可造可清 | 鉴权可程序化 | 断言明确 | 依赖可 mock | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| 页面 GET / 鉴权 | ✅ | ✅ | ✅ force_login | ✅ | ✅ | **可自动化** |
| 筛选控件与默认值 | ✅ | ✅ | ✅ | ✅ DOM | ✅ | **可自动化** |
| 开始选择（真实 API） | ✅ 本地服务 | ✅ 77 条 FoodItem | ✅ | ✅ 请求体 | ✅ | **可自动化** |
| 结果区渲染 | ✅ | ✅ route 固定响应 | ✅ | ✅ DOM | ✅ | **可自动化** |
| 纯随机 / 备选 / 失败路径 | ✅ | ✅ route | ✅ | ✅ | ✅ | **可自动化** |
| 评分弹窗交互 | ✅ | ✅ | ✅ | ✅ DOM + dialog | ✅ | **可自动化** |
| 评分真实写库 | ⚠️ 有脏数据风险 | ✅ | ✅ | ✅ | ⚠️ | **暂缓**（API 层已覆盖） |
| 图片/动画视觉正确性 | ❌ | — | — | ❌ | ❌ | **仅手工** |

结论：10 个选定场景全部可自动化，无「暂缓 / 仅手工」项落进本轮用例集。

## 5. 本轮登记 / 确证的缺陷

| ID | 现象 | 证据 |
| --- | --- | --- |
| **D1（高）** | AC-10 未实现：`startRandomization()` 读了 mood / price_range / dietary_restrictions，但 POST body 只有三项 | `--runxfail` 打印真实 body：`{'cuisine_type': 'mixed', 'meal_type': 'lunch', 'exclude_recent': True}`；模板 1638-1663 |
| D2 | 错误提示只有 `alert()`，页面 DOM 无反馈 | 模板 1672/1686/1691 |
| D3 | `showResult` 固定 3 秒延迟，每次点击至少等 3 秒 | 模板 1681/1732 |
| D4 | 模板无 csrf_token，`X-CSRFToken` 恒为 null | 模板全文 + views 128/514 |

D1 是**本轮新确证**的 UI 层缺陷：用户在界面上选的「不吃辣 / 高端享受 / 兴奋」完全不影响后端推荐。已用 strict xfail 登记，不是假绿。

## 6. 执行结果（本地）

最终命令：

```
CI=1 .venv311/bin/python -m pytest -c qa/pytest.ini \
  qa/ui/test_food_randomizer_ui.py --browser-channel chrome -p no:cacheprovider
```

```
9 passed, 1 xfailed, 1 warning in 40.47s   EXIT=0
```

分轮排查记录（每轮都是真失败，不是配置假绿）：

| 轮次 | 结果 | 根因 | 处理 |
| --- | --- | --- | --- |
| 1 | 10 errors | Playwright 1.40 自带 Chromium 在这台 macOS 启动即崩 | 改用 `--browser-channel chrome`（本机 Chrome 158.0.8127.108）；`run_suite.py` 在 macOS 本来就自动加它 |
| 2 | 1 passed / 9 errors | pytest-django 全局 DB blocker，子线程 ORM 也被拦 | fixture 用 `django_db_blocker.unblock()`；不能用 `@pytest.mark.django_db`（会切独立测试库，session 不再与 runserver 共享） |
| 3 | 5 passed / 4 failed / 1 error | ① 原生 radio `display:none`，`.check()` 30s 超时；② 同步 `onclick` 弹 alert 与 `expect_event`+`click()` 组成死锁；③ 一次 `page.goto` 30s 超时 | 改点 `label[for=...]`；dialog 改用 `page.on(...)` 立即 accept；goto 超时提到 60s |
| 4 | **9 passed / 1 xfailed** | — | 定稿 |

**环境说明**：Chromium 崩溃是本机 macOS 环境问题，GitHub Actions 的 ubuntu runner 用 `playwright install chromium` 自带浏览器，不受影响；CI 侧未验证。

## 7. 自我验收

| 检查 | 方法 | 结果 |
| --- | --- | --- |
| xfail 不是假绿 | `--runxfail` 单跑 AC-10 | `EXIT=1`，精确 `AssertionError: 心情未进请求体`，并打印真实 body |
| 正常用例不是空跑 | 把 mock 的 `主菜A` 改成 `主菜A-DIFF` 后单跑 AC-5 | `EXIT=1`，`Locator expected to have text '主菜A'`，实际 `主菜A-DIFF`；文件已按字节恢复 |
| 恢复后仍绿 | 重新跑全文件 | `9 passed, 1 xfailed, EXIT=0` |
| 集成归属 | `pytest -c qa/pytest.ini --collect-only -q qa/api qa/ui` | 新文件 **10 条**被默认套件收集；`run_suite.py` 默认 `["qa/api","qa/ui"]`，即每次跑 API+UI 都会带上 |
| 报告产物 | `qa/artifacts/` | `junit.xml`、`report.html`（31K）、Allure 原始结果（成功/失败均挂截图 + URL/title，见 `qa/ui/conftest.py`） |

## 8. 未验证

- GitHub Actions runner 上跑本文件（CI 侧未接这条用例的独立门禁；`testing-system.yml` 只在 PR / develop push 触发，`qa-framework.yml` 只跑 API）。
- 生产 PostgreSQL 行为、远端目标环境。
- 真实浏览器 headed 模式、图片与动画的视觉正确性（仅手工）。
