# Spec 工作流审计说明

> 给 Codex 的审计输入。本文只描述**已落盘的现状**与**可复现的验证**，
> 不写"已完成""已发通"这类结论性代替证据的话。未验证项单列在最后一节。
>
> 生成时间：2026-12-10
>
> **2026-12-10 复审更新**：第 5 节列出的 7 个待审点已修复 3 项、打通 1 项，
> 离线自测失败也已修复。修复内容与验证证据见第 8 节。
> 当前受模型额度耗尽影响，AI 视觉段无法完成真实复验——这是环境限制，不是代码结论。

---

## 1. 这套东西要解决什么

把「需求 → 用例 → 测试代码 → 执行 → 报告」串成一条**有文件可查**的链。
每条链上的产物都是真实文件，不是聊天记录里的临时代码。

### 1.1 调研过的 GitHub 方案（结论：无可直接套用者）

| 项目 | 形态 | 为什么没直接用 |
| --- | --- | --- |
| `liwanlei/AITestCraft` | FastAPI + 7 节点 AI 工作流 | 是独立服务，需另起 8001 端口、SQLite、多源文档解析器；本项目只要一条本地 CLI 链 |
| `GalaxyXieyu/Api-Test-MCP` | YAML 声明式 API 测试 + MCP | 只覆盖 API，不管 UI；且要装 `uv tool` 并配 MCP |
| `terryso/claude-code-playwright-mcp-test` | YAML + Playwright MCP | 只覆盖 UI，依赖 Claude Code 的 MCP 命令 |
| `joe-qai/testgen` | Flask + RAG 平台 | 是平台，不是项目内嵌脚本 |

**采纳的共同内核**：AI 只产出结构化数据（YAML），执行交给框架代码；
生成物可重新生成，不手改。这跟上面几个项目的核心思路一致，但实现是本项目自己的。

---

## 2. 数据流与产物清单

```
spec/requirements/REQ-001.md   需求（人写/AI 提炼，含 AC 编号）
            │
            ▼
spec/cases/REQ-001.yaml        用例（唯一真相源）
            │
            │  python -m cli build
            ├──────────────┬──────────────────┐
            ▼              ▼                  ▼
test_spec_api.py    test_spec_ui.py     midscene/cases.yaml
（API pytest）      （UI Playwright）    （AI 视觉执行）
            │              │                  │
            └──────────────┼──────────────────┘
                           │  python -m cli spec
                           ▼
              allure-results/ + midscene-results.json
                           │
             python -m cli report
                           ▼
        artifacts/report/index.html   统一追溯报告（需求→用例→结果）
        artifacts/allure-report/index.html  Allure 明细（另由 qa/tools/allure_build.py 生成）
```

### 2.1 各文件职责

| 文件 | 角色 | 谁修改 |
| --- | --- | --- |
| `test-agent/spec/README.md` | YAML 字段规范（公共字段 + api/ui 专属字段） | 人 |
| `test-agent/spec/requirements/*.md` | 需求，文件名即需求 id | 人 / AI |
| `test-agent/spec/cases/*.yaml` | 用例，唯一真相源 | 人 / AI |
| `test-agent/cli/build.py` | 校验 YAML → 生成 pytest 代码与 Midscene 用例 | 开发者 |
| `test-agent/cli/report.py` | 读需求 + 用例 + 结果 → 追溯报告 | 开发者 |
| `test-agent/cli/__main__.py` | CLI 入口，新增 `build`/`report`/`spec` 三个子命令 | 开发者 |
| `qa_framework/tests/generated/test_spec_api.py` | **生成物**，API pytest | 只由 build 覆盖 |
| `qa/ui/generated/test_spec_ui.py` | **生成物**，UI pytest | 只由 build 覆盖 |
| `qa/midscene/generated/cases.yaml` | **生成物**，AI 视觉用例 | 只由 build 覆盖 |
| `qa/qa/artifacts/report/index.html` | 追溯报告 | 只由 report 覆盖 |

生成物头部都带「自动生成，请勿手改」标记。`build.py` 对这三个目录是**整文件覆盖**，
不是增量合并——手改会在下次 build 时丢失，这是刻意设计。

---

## 3. 关键实现细节

### 3.1 `build.py`

- **校验先于生成**：`validate()` 检查公共字段、id 唯一、type/priority 合法、AC 引用非空；
  API 检查 method/path/auth；UI 检查选择器污染、弱断言、浏览器标签栏断言、
  以及「把多个可能换行的文字连成长句」的脆弱断言。校验失败直接抛错退出，不产出半成品。
- **API 代码生成**：按 `request.auth` 映射到现有 fixture：
  `none→client_anon`、`user→auth_client`、`admin→admin_client`、`superuser→superuser_client`。
  复用 `tests.utils.schema.assert_json_schema`，不重写断言库。
  状态码支持 int 或 list；`json` 走点号路径精确匹配；`contains`/`not_contains` 防信息泄露。
- **UI 代码生成**：从断言里的引号提取关键词，用 Playwright `get_by_text(...).first` 逐个断言可见。
  这是**确定性定位**，不走视觉模型；视觉路由走 Midscene。
- **Midscene 用例生成**：只取 UI 用例的 steps/assertions，加 `needs_auth: false`。

### 3.2 `report.py`

- 需求解析只认固定格式：`# REQ-xxx 标题` 与 `- [ ] AC-n 描述`。格式不符直接报错，不猜。
- 用例 id 从 Allure `name` 关联，支持两种形态：
  - `test_REQ_001_01[chromium-REQ-001-01]`（原生 pytest）
  - `REQ-001-01 标题`（`ai_gate` 里 `allure.dynamic.title()` 覆盖后的名字）
- 同一个 id 允许多条执行记录（UI pytest + AI 门禁），`runs` 字段计数，不互相覆盖。
- 「覆盖盲区」= 需求里的 AC 没有被任何用例的 `acceptance` 引用，报告顶部黄条列出。

### 3.3 `spec` 全链路的错误处理

`build → api → ui → midscene → gate → report`，六段顺序执行。

- `build`/`report` 失败 → 立即中断（没有它们后面的结果没有意义）。
- 其余四段失败 → 打 `[WARN]` 但**继续往下跑**，目的是让报告汇总全部层级的失败，
  而不是第一处红了就看不到后面的情况。
- 「模型额度不足」的判定只对 `midscene` 段生效。API/UI 失败不会被误判成环境问题。

### 3.4 踩过并修掉的环境坑（审计时请重点看是否修得干净）

1. **pytest rootdir 漂移**：从链路里启动 pytest，rootdir 会漂到项目根，
   读到项目根的 `pytest.ini`（没注册 `contract` marker、没有 `qafw_config` 的 Django settings），
   API 段误报失败。修法：`_run_spec_api` / `_run_spec_ui` 都显式 `-c` 指定对应 ini，
   同时显式传 `DJANGO_SETTINGS_MODULE`。
2. **AI 门禁结果漏关联**：`allure.dynamic.title()` 把 name 里的方括号 id 抹掉了，
   原正则漏掉 3 条结果。修法：`report.py` 增加 `head_pat` 匹配开头 id。
3. **代理**：本机 `HTTPS_PROXY=127.0.0.1:59700` 实测 502，Gemini 必须走
   `MIDSCENE_MODEL_HTTP_PROXY=127.0.0.1:7890`。`cmd_midscene` 显式设置，`chain` 老链路沿用。
4. **Django `Path.mkdir` 与本机沙箱补丁冲突**：进程需带
   `PYTHONPATH=qa_framework/tools/envfix`，否则 `cookie_manager` 初始化就挂。
5. **UI 断言不能断言浏览器标签页标题**：视觉 Agent 只看截图。已在
   `build.py` 和 `gen.py` 双重拦截。

---

## 4. 验证证据

### 4.1 执行的命令

```bash
cd test-agent
PYTHONPATH=../qa_framework/tools/envfix ../.venv311/bin/python -m cli spec
```

### 4.2 六段结果（实际终端输出）

| 段 | 结果 |
| --- | --- |
| 1/6 build | `[PASS]` 读 1 个文件 5 条，生成 API 2 条 / UI 3 条 |
| 2/6 api | `[PASS]` pytest `tests/generated` |
| 3/6 ui | `[PASS]` pytest `ui/generated`，3 passed |
| 4/6 midscene | `[PASS]` 3/3，`gemini-3.5-flash-lite`，代理 7890 |
| 5/6 gate | `[PASS]` pytest `ai_gate`，3 passed |
| 6/6 report | `[PASS]` 5/5 通过，AC 覆盖 5/5 |

### 4.3 落盘数据（`qa/qa/artifacts/report/summary.json`）

```json
"totals": { "total": 5, "passed": 5, "failed": 0, "not_run": 0 },
"coverage": { "requirements": 1, "acceptance_total": 5, "acceptance_covered": 5 },
"uncovered": []
```

逐条执行记录数（`runs`）：

| 用例 | 类型 | 执行记录 |
| --- | --- | --- |
| REQ-001-01 | ui | 2（pytest + AI 门禁） |
| REQ-001-02 | ui | 2 |
| REQ-001-03 | ui | 2 |
| REQ-001-04 | api | 1 |
| REQ-001-05 | api | 1 |

Allure 原始结果共 8 个 `*-result.json`：5 条 pytest + 3 条 AI 门禁。

### 4.4 报告产物

- `qa/qa/artifacts/report/index.html`（统一追溯报告，含覆盖盲区面板）
- `qa/qa/artifacts/allure-report/index.html`（Allure 单文件版，5.1 MB）
- `qa/qa/artifacts/allure-report-normal/`（Allure 普通版）

---

## 5. 请 Codex 重点审计的点

按风险从高到低列出，**这些是待审项，不是已确认的缺陷**：

1. **`cmd_spec` 的退出码**：各执行段失败时打 `[WARN]` 后继续，函数最终 `return 0`。
   设计意图是"汇总全部层级结果"，但这意味着 CI 里 `cli spec` 永远成功，
   失败判定必须改读 `summary.json`。请判断这个取舍是否可接受，或应改为按结果返回非 0。
2. **生成物覆盖策略**：`build.py` 整文件覆盖三个生成目录，不保留人工修改。
   待测场景：有人在生成物里临时加了调试用例，下次 build 会静默丢失。
3. **UI 断言的 `.first` 定位**：`get_by_text(关键词).first` 在页面上有多个匹配时取第一个，
   可能选到隐藏元素或非目标元素。目前示例页面没触发，但复杂页面有假通过风险。
4. **`auth: none/user/admin/superuser` 四种映射**：只验证了 `none`。
   `user`/`admin`/`superuser` 三条 fixture 映射路径未跑过任何用例。
5. **API 用例只有 GET**：`POST`/`PATCH`/`DELETE` 的代码生成分支存在但没有任何用例覆盖，
   生成代码里的 `json`/`form` 参数处理未经执行验证。
6. **需求格式强约束**：`parse_requirement()` 只认 `# REQ-xxx` 和 `- [ ] AC-n`，
   需求文档格式稍有变化（如 AC 写成表格）就报错。是刻意"宁可报错不猜"，但需确认可用性。
7. **AI 门禁与原生 pytest 的状态优先级**：同一 id 有两条结果时，
   `summarize()` 优先取非 `ai_gate` 的那条。若原生 pytest 通过但 AI 视觉失败，
   报告主状态仍显示"通过"，AI 失败只在说明栏提示。请判断是否应改成"任一失败即失败"。

---

## 6. 未验证项（明确边界）

按项目规则，以下环节**没有证据，不声称通过**：

- **生产环境**：全程只在本地 `http://127.0.0.1:8000` 验证，未在测试/生产环境跑过。
- **多需求并发**：`spec/cases/` 下目前只有 `REQ-001.yaml`。多个需求文件同时存在时的
  id 冲突、AC 重名、报告分组未验证。
- **登录态页面**：所有 UI 用例 `needs_auth: false`；`run_cases.mjs` 的 `login()` 路径
  在本链路里未走到。
- **API 写操作**：只有 GET，未验证 POST/PATCH/DELETE 生成与执行。
- **CI 集成**：`.github/workflows/` 未接入 `cli spec`，退出码语义（见 5.1）未做任何 CI 侧适配。
- **模型额度耗尽 / 网络中断**：`_model_blocked()` 的分支本次没有真实触发过，
  只在代码层面确认了判定范围收窄到 midscene 段。
- **Allure 报告内的 AI 门禁附件**：8 条结果里 AI 门禁有失败截图附件的逻辑存在，
  但本次全通过，附件挂载路径未实际触发。

---

## 7. 复现步骤

```bash
# 服务需先起来（本机需要 envfix 绕过 Path.mkdir 补丁）
cd /Users/gaojie/Desktop/PycharmProjects/modeshift_django
PYTHONPATH=qa_framework/tools/envfix .venv311/bin/python manage.py runserver 8000 --noreload

# 一条命令跑全程
cd test-agent
PYTHONPATH=../qa_framework/tools/envfix ../.venv311/bin/python -m cli spec

# 单独跑某一段
../.venv311/bin/python -m cli build
../.venv311/bin/python -m cli report

# 重建 Allure 报告
cd .. && PYTHONPATH=qa_framework/tools/envfix .venv311/bin/python qa/tools/allure_build.py
```

审阅入口建议：先读 `test-agent/cli/build.py` 与 `test-agent/cli/report.py`，
再看 `test-agent/cli/__main__.py` 里的 `cmd_spec` / `_run_spec_api` / `_run_spec_ui`，
最后核对 `spec/cases/REQ-001.yaml` 与生成的两个 pytest 文件是否逐条对应。

---

## 8. 复审后的修复（2026-12-10）

Codex 复审给出「主链路已搭起来，完整闭环未完成」的结论，列出 5 项缺口。
当前处理结果如下，逐项给证据与边界。

### 8.1 已修复并有验证证据

| 复审项 | 修复 | 验证 |
| --- | --- | --- |
| 失败时退出码不可靠 | `cmd_spec` 末尾调用 `_gate_exit_code()`，读 `summary.json` 的 `gate` 字段；失败/未执行/AC 盲区返回 1 | 独立单测 3 个分支：全通过→0，AI 层失败→1，未执行→1，全部符合预期 |
| AI 失败不影响主状态 | `report.py` 新增 `_aggregate_status()`，三层（API/原生 pytest、AI 门禁、Midscene）任一失败即 `failed`，全通过才 `passed` | 单测 4 组：原生通过+AI 失败→failed、原生+门禁冲突→failed、全通过→passed、无记录→unknown |
| 摘要不能直接定位代码 | spec/cases YAML 增加 `source` / `generated_from` / `code_files`；`summary.json` 的每行都带这三个字段和 `layers` | 真跑后摘要里 UI 用例 `layers` 为 3 条（pytest + ai_gate + midscene），API 为 1 条，来源字段可见 |
| 需求到 AI 生成没串起来 | `cli gen --from-requirement <REQ_ID>`：读需求 Markdown 的 AC / 页面 / 接口清单，调模型写 `spec/cases/<id>.yaml`，强制注入需求 id、AC、来源字段 | 真跑 `gen --from-requirement REQ-001` 生成 5 条（API 2 / UI 3），AC 覆盖 5/5，来源 `ai:gemini-3.5-flash-lite` |
| 离线自测失败 | mock 在收到「请修正」回喂时返回修正版 YAML；同时修掉 `gen.py` 的 `validate()` 把 UI 字段当无条件必填的缺陷（该缺陷会把 API 用例全部误判失败） | `python test-agent/tools/offline_selftest.py` → gen 2/2、gate 判定 1 通过 1 失败，全部 `[PASS]` |

**注意**：`gen.py` 的 `validate()` 修复是这次的关键发现。此前三次重试都失败，
表面看是模型输出质量差，实际是校验器不认识 API 用例——修校验器后一次通过。

### 8.2 已人工 review 的一处 AI 输出

AI 生成的 `REQ-001-03` 断言原文是「页面上能看到"下载简历 PDF"这个词」，
Midscene 视觉 Agent 反复规划 20 次超限。人工改成「…按钮」后语义更明确。
这属于 `spec` 设计里的正常环节：AI 生成 → 人工 review → build → 执行。
用例头部标注了「已人工 review 调整断言措辞」。

### 8.3 本次仍未拿到真实通过证据的部分

- **AI 视觉段**：续跑时模型返回额度不足（`_model_blocked()` 判定成立），
  链路打 `[BLOCKED]` 后继续汇总，`cli spec` 最终按门禁返回 1。
  这是**正确的门禁行为**，但意味着本轮没有 AI 全绿的复验结果。
- **第 5 节原第 4 点（执行覆盖有限）**：API POST/PATCH/DELETE、
  user/admin/superuser、登录态 UI、CI 调用 —— 范围未变，仍无真实执行证据。
- **退出码的 CI 侧验证**：`_gate_exit_code()` 已单测，但尚未接入
  `.github/workflows/`，CI 中是否按预期阻断未验证。

### 8.4 当前落盘结果（受额度限制的一轮）

```json
"totals": { "total": 5, "passed": 2, "failed": 3, "not_run": 0 },
"gate": { "passed": false, "failed_cases": 3, "uncovered_acceptance": 0 }
```

API pytest 2/2、UI pytest 3/3 通过；3 条 UI 的 AI 门禁与 Midscene 失败。
`cli spec` 返回 1 —— 门禁按设计生效，没有把环境失败伪装成质量通过。
