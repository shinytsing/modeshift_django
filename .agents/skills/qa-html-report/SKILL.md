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
  --video-dir qa/artifacts/playwright-artifacts \
  --visual-report qa/artifacts/visual-integrity.json \
  --visual-report qa/midscene/results/visual-anomaly.json \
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
- `qa/artifacts/report-assets/` — 截图 + 录屏附件（相对路径引用，整目录可拷走）
- `qa/artifacts/report-pytest.html` — 原始 pytest-html 报告保留为证据
- `qa/artifacts/playwright-artifacts/` — pytest-playwright `--video=on` 的原始 webm / trace / 失败截图
- `qa/artifacts/visual-integrity.json` — 确定性视觉探针（DOM 几何 + 像素）结果，含 6 个场景与截图
- `qa/midscene/results/visual-anomaly.json` — Midscene 语义视觉检查结果（VLM 不可用时为 `skipped`）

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
6. **录屏按 ASCII 锚点关联**：pytest-playwright 把 webm 放在 `slugify(nodeid)` 目录，
   中文函数名会被转写、连接符不稳定。脚本只取 `test_ac8 → "ac8"` 这类锚点匹配用例名；
   同锚点的多条用例（如 AC-8 的两个分支）共享该目录的全部片段并在口径说明里标注，
   不伪造「某条用例专属录屏」。未匹配的片段进证据画廊，不丢证据。

## 报告里有什么（详细信息）

- Hero + 8 张 KPI：通过率、总数、通过、失败、xfail、跳过、累计耗时、AC 追溯覆盖
- 总览：每个测试集的环形通过率、状态分布条、模块分布、耗时 Top6、风险清单（默认前 6 条可展开）、口径说明
- 每个测试集 Tab：搜索、状态筛选、模块筛选、一键展开/收起
- 每条用例卡片：状态、耗时、优先级、AC 标签、源文件:行号、docstring、需求标题、
  测试步骤、断言点、期望结果、Allure 步骤、截图、页面 URL/标题、接口响应、stdout、
  失败/预期失败完整堆栈、源码片段（折叠）
- 证据 Tab：截图画廊 + 灯箱、**操作录屏画廊（`<video controls>` 可播放/拖动）**、文本/接口证据表
- 用例卡片内：截图 + 录屏内联播放器 + 文本证据，按用例聚合
- 视觉完整性 Tab：A 确定性探针（6 个场景卡片，逐条列出 `BLANK_SCREEN` /
  `HORIZONTAL_OVERFLOW` / `ELEMENT_OVERLAP` / `GROUP_GAP_UNEVEN` 等异常码、
  像素亮度统计、可点开的证据截图）+ B Midscene 语义检查（模型信息、
  6 条 `aiAssert`/`aiQuery` 断言表、每条的模型理由）。
  **B 层 `status=skipped` 时用醒目橙色横幅标「未验证」，不计入通过率。**
- 环境 Tab：数据批次来源表、coverage.py 行覆盖率与 Top 文件、运行环境元数据、口径说明

## UI 证据规范：截图时机与「肉眼可见的错误」

截图不是「点击后立刻拍」。规范在 `qa/ui/conftest.py` + 用例里，模板只负责呈现：

1. **语义就绪再拍**：用例先 `expect(locator).to_be_visible()` / `to_have_text()`，
   成功路径还要等 `animationContainer` 真正隐藏（`_wait_animation_end`，
   因为 `showResult()` 有 3s 动画延迟），最后才 `evidence.capture(label)`。
   `capture` 内部等 `document.fonts.ready` + 两帧 `requestAnimationFrame`，
   保证截到的是人眼所见的成品状态，不是半渲染中间态。
2. **附件名即状态说明**：每张图叫「状态截图 · 推荐结果渲染完成」「状态截图 · 接口失败终态」
   而不是笼统的「页面截图」，报告里一眼能看出这张证明什么。
3. **原生 alert 拍不到**：产品错误全是 `alert()`，浏览器对话框不属于页面 DOM，
   截图里是空白。conftest 用 `add_init_script` 包一层 `window.alert`，
   **保留原生调用**（dialog 断言与产品行为不变），额外注入全宽红色 DOM 镜像横幅，
   让错误文字在截图里可见。这是测试证据，报告口径里明确标注「非产品自带 UI」。
4. **缺陷在断言前可视化**：xfail 用例一旦 assert 抛出，后续截图不会执行。
   因此先用 `evidence.show_defect()` 把实际请求体 / 缺失字段渲染成全宽橙色横幅并截图，
   再执行断言 —— 报告里才有「肉眼可见的缺陷画面」而不只是一段堆栈。
5. **失败瞬间兜底**：`pytest_runtest_makereport` 在 `report.failed` 时补拍
   「失败瞬间的页面状态」，并附控制台 error、未捕获异常、失败请求、页面可见文本、
   错误横幅文本。成功用例也保留一张「用例结束时的最终状态」。

启用录屏：`qa/pytest.ini` 用 `--video=on --output=qa/artifacts/playwright-artifacts`。
不要用 `retain-on-failure` —— 本仓库 UI 批次常是「全绿 + xfail」，
0 个 `failed` 会让所有视频被删掉，报告里一段录屏都没有。

## Guardrails

- 脚本**不重跑测试、不起服务、不调模型**，可以离线对已有产物重放。
- 产物自包含：CSS/JS 内联，无 CDN、无外部请求；图片用相对路径，整目录拷走即可看。
- 主题默认跟随系统，可手动切换并记在 localStorage；打印时自动展开全部用例。
- 别把 `report-assets/` 单独删掉，否则报告里的截图会断链。
- 每次渲染会**清理 `report-assets/` 中本次未引用的历史附件**（截图/录屏文件名带随机
  hash，多次试跑会累积孤儿文件）。想保留多次运行的证据，请给每次运行不同的 `--assets`。
- `--video-dir` 指向的目录不存在时脚本静默跳过，不会让报告生成失败；
  视频以相对路径拷进 `report-assets/`，整目录拷走即可离线播放。
- `--visual-report` 可重复，识别 `engine=deterministic-playwright` 与
  `engine=midscene-ai-vision` 两种 JSON；截图无条件拷进 `report-assets/`，
  且 `_prune_assets()` 会把这些引用算进去，不会被当孤儿清掉。
  **Midscene 的 `skipped` 必须原样呈现为「未验证」，绝不能渲染成通过。**
- 改完模板后用 Chrome 无头渲染截图自检：检查 KPI 数、Tab 数、图片 `naturalWidth>0`、
  `<video>` 的 `readyState`/`duration`、console 无 error、无残留 `%%` 占位符。
