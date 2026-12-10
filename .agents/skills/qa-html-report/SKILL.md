---
name: qa-html-report
description: Generate a self-contained, detailed and visually polished HTML QA report from pytest JUnit results, Allure evidence, requirement specs and test source. Use when the existing pytest-html report is too plain, when API and UI results need separate/combined reports, or when a report template must be reused across runs and CI in this repository.
---

# QAToolBox 美观测试报告（可复用模板）

主报告不再是 pytest-html 的默认灰字表格。本 skill 提供**模板 + 渲染脚本**两件套：

| 文件 | 职责 |
| --- | --- |
| `scripts/template.html` | 版式：CSS 变量、明暗主题、KPI 卡、Tab、筛选、证据画廊、灯箱、打印样式。`%%DATA_JSON%%` / `%%DOC_TITLE%%` 是仅有的两个占位符。 |
| `scripts/render_report.py` | 只读渲染：解析 junit.xml、Allure 结果、需求 YAML、测试源码 AST、coverage.xml，产出 JSON 并注入模板。标准库即可运行（PyYAML 可选）。 |
| `SKILL.md` | 本文件。改样式改模板，改数据改脚本，互不干扰。 |

## 何时用

- 用户嫌 `qa/artifacts/report.html` 丑、信息太少。
- 需要 API 与 UI 各自一份详细报告，外加一份合并总览。
- 需要把报告接进 `run_suite.py` / CI，每次跑完自动出新版式报告。
- 需要换项目配色、加字段、改分组——直接改 `template.html` 的 CSS 变量或 `caseCard()`。

## 快速使用（在本仓库根目录执行）

```bash
.venv311/bin/python .agents/skills/qa-html-report/scripts/render_report.py \
  --project "ModeShift · 质量看板" \
  --title "食物随机选择器 · API / UI 测试报告" \
  --suite "API 接口自动化::api::qa_framework/reports/junit.xml" \
  --suite "UI 浏览器自动化::ui::qa/artifacts/junit.xml" \
  --allure-results qa/artifacts/allure-results \
  --spec test-agent/spec/cases/REQ-001.yaml \
  --spec test-agent/spec/cases/REQ-002.yaml \
  --source-root qa --source-root qa_framework \
  --coverage qa_framework/reports/coverage.xml \
  --meta "BASE_URL=http://127.0.0.1:8000" \
  --out qa/artifacts/report.html \
  --assets qa/artifacts/report-assets \
  --split
```

产物：

- `qa/artifacts/report.html` — 合并总览（覆盖原 pytest-html 报告）
- `qa/artifacts/report-api.html` / `report-ui.html` — 分测试集独立报告
- `qa/artifacts/report-assets/` — 截图附件（相对路径引用，整目录可拷走）
- `qa/artifacts/report-pytest.html` — 原始 pytest-html 报告保留为证据

## 运行链路已接入

`qa/scripts/run_suite.py` 在 pytest + Allure 之后自动调用本脚本：

```python
generate_allure_report()
generate_html_report()   # 新增
```

`qa/pytest.ini` 把 pytest-html 的输出改为 `report-pytest.html`，避免覆盖新版报告。
`run_suite.py` 使用 `--split-by-classname`：全量运行时 junit 里 API/UI 混杂，脚本按 classname
自动拆成两个测试集，再各自出分报告。CI 里无需额外依赖。

## 数据契约与匹配规则（改脚本前必读）

1. **JUnit 是唯一结果源**：每个测试集记录自己的 junit 路径、批次时间、主机名。
   不同批次不伪装成同一次运行，总览里逐条列出口径。
2. **Allure 证据按「junit 批次时间窗口 + 用例名」匹配**：窗口为
   `[timestamp, timestamp + suite_duration + 60s]`，同名的多条结果取时间最新的一条。
   窗口外的历史运行截图**不会**被挂到本次结果上（仓库里常有多次试跑的残留结果）。
3. **需求规格关联优先级**：doc/name 里的精确 `REQ-xxx-xx`（且 AC 相符）→ 同需求内 AC 精确/交集匹配
   → name 里的 `REQ_001_04` 下划线 id → 全局兜底。AC 匹配不上就留空，
   不把别的用例的验收标准贴过来。
4. **源码用 AST 提取**：按 classname 反查文件（`ui.test_x` + root `qa` → `qa/ui/test_x.py`），
   抽出 docstring、源码片段、行号、`pytest.mark.*` 标记。
5. **验收标准覆盖**是「规格 AC 被本次用例关联」的追溯指标，**不是**需求验收完成度，也不是代码覆盖率。

## 报告里有什么（详细信息）

- Hero + 8 张 KPI：通过率、总数、通过、失败、xfail、跳过、累计耗时、AC 追溯覆盖
- 总览：每个测试集的环形通过率、状态分布条、模块分布、耗时 Top6、风险清单（默认前 6 条可展开）、口径说明
- 每个测试集 Tab：搜索、状态筛选、模块筛选、一键展开/收起
- 每条用例卡片：状态、耗时、优先级、AC 标签、源文件:行号、docstring、需求标题、
  测试步骤、断言点、期望结果、Allure 步骤、截图、页面 URL/标题、接口响应、stdout、
  失败/预期失败完整堆栈、源码片段（折叠）
- 证据 Tab：截图画廊 + 灯箱、文本/接口证据表
- 环境 Tab：数据批次来源表、coverage.py 行覆盖率与 Top 文件、运行环境元数据、口径说明

## Guardrails

- 脚本**不重跑测试、不起服务、不调模型**，可以离线对已有产物重放。
- 产物自包含：CSS/JS 内联，无 CDN、无外部请求；图片用相对路径，整目录拷走即可看。
- 主题默认跟随系统，可手动切换并记在 localStorage；打印时自动展开全部用例。
- 别把 `report-assets/` 单独删掉，否则报告里的截图会断链。
- 改完模板后用 Chrome 无头渲染截图自检：检查 KPI 数、Tab 数、图片 `naturalWidth>0`、
  console 无 error、无残留 `%%` 占位符。
