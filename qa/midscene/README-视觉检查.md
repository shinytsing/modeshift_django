# Midscene 是什么，以及在本项目怎么落地

> 面向：`/tools/food_randomizer/` 的 UI 视觉异常检查（白屏 / 黑屏 / 坐标不齐 / 破图 / 报错）。
> 结论先行：**Midscene 不是 Playwright 的替代品，是跑在 Playwright 之上的 VLM 决策层**；
> 用户要查的「坐标不齐」恰恰是它的弱项，必须交给确定性几何探针。

## 一、GitHub 上的 Midscene 到底干啥用

仓库：<https://github.com/web-infra-dev/midscene>（字节 Web Infra，Rspack / Rsbuild 同团队）
官网：<https://www.midscenejs.com>

官方一句话定位：**"Use the UI like a user"** —— 视觉驱动的 E2E 测试 & GUI Agent，
覆盖 Web / Android / iOS / HarmonyOS / 桌面。

核心主张：真实用户看的是**屏幕**，不是 DOM。传统自动化（包括 Playwright MCP）
把意图翻译成选择器脚本，本质是 DOM 回放；Midscene 跳过翻译，用视觉模型
看截图 → 决定点哪里 → 再直接验证渲染出来的结果。

### 三层 API

| 类别 | API | 用途 |
|---|---|---|
| 自主目标 | `aiAct` | 多步流程，含滚动、分支、弹窗 |
| 精确单动作 | `aiTap` / `aiInput` / `aiHover` / `aiScroll` / `aiKeyboardPress` | 固定动作，更快更省更可预测 |
| 只读洞察 | `aiAssert` / `aiQuery` / `aiWaitFor` / `aiBoolean` / `aiString` / `aiNumber` | 视觉断言与结构化数据抽取 |

两种接入方式，都**和 Playwright 共存**：

```yaml
# Midscene Test（YAML 驱动）
cases:
  - name: 找 100 元以内的耳机
    steps:
      - aiAct: 搜索耳机并筛选价格低于 100
      - aiWaitFor: 筛选结果已显示
      - aiAssert: 结果里有商品，且每个都低于 100
```

```js
// 直接在 Playwright Test 里混用
import { PlaywrightAgent } from '@midscene/web/playwright';
const agent = new PlaywrightAgent(page);
await page.goto(url);                       // ← Playwright 负责导航/驱动
await expect(page.locator('#btn')).toBeVisible();  // ← Playwright 负责确定性断言
await agent.aiAct('搜索耳机并筛选价格');   // ← Midscene 负责视觉决策
await agent.aiAssert('结果里每个商品都低于 100');
```

工程能力：自带交互式 HTML 回放报告（Plan / Locate / 逐步截图）、缓存
（`cache: {id, strategy}` 可回放定位结果省 token）、`summary.json` / `result.md`、
官方 `midscene-action` CI 深链、`@midscene/test` 独立框架（YAML + TypeScript Nodes、
并发隔离、生命周期清理、重试）。

模型配置四件套（OpenAI 兼容协议）：

```
MIDSCENE_MODEL_BASE_URL=
MIDSCENE_MODEL_API_KEY=
MIDSCENE_MODEL_NAME=
MIDSCENE_MODEL_FAMILY=     # qwen3-vl / doubao-vision / glm-v / vlm-ui-tars / gemini / doubao-seed ...
```

## 二、能力边界：什么该交给它，什么不该

这是本次落地最关键的技术判断。官方与行业实践（Google SET、阿里云/腾讯云开发者社区
的多篇 aiAssert 实战）结论一致：

| 检查类型 | 推荐方案 | 原因 |
|---|---|---|
| 元素存在 / 文案语义 / 渲染成功态 | `aiAssert` | 自然语言描述自然，模型准确率高 |
| **坐标是否对齐 / 空间关系 / 元素重叠** | **DOM 几何断言或像素基线** | **模型对空间关系判断模糊，会"看起来对"** |
| 数量、顺序、文本精确匹配 | Playwright 原生断言 | 模型数数、排顺序不可靠 |
| 白屏 / 黑屏 / 破图 / 横向溢出 | 确定性 DOM + 像素统计 | 客观信号，零误判、零 token |
| 视觉还原度 / 设计稿比对 | `toHaveScreenshot` + mask | 语义断言覆盖不到视觉细节 |
| 强视觉依赖的 canvas / 图标 | 小范围像素基线 | 模型只能粗判 |

另外三条硬边界：

1. **成本与延迟**：每步都要截图 + 调模型，10 步用例约 10 次调用；不适合高频 CI 门禁。
2. **幻觉**：`aiAssert('订单创建成功')` 可能"看起来像成功就确认成功"，关键结论要
   用客观信号（`expect` / 接口状态 / DB）双保险。
3. **数据出域**：截图要发给模型服务商，合规/离线场景需自托管 VLM。

> 所以用户提的「坐标不齐」**不能**直接写 `aiAssert('布局对齐')`。
> 我们把精确几何交给确定性探针，Midscene 只做粗粒度语义补充。

## 三、本项目的落地方式：双通道

```
                    ┌──────────────────────────────────────┐
  /tools/food_      │  A 确定性探针（默认跑、零 VLM）       │
  randomizer/  ───► │  qa/ui/visual_integrity.py            │
  Playwright page   │  DOM 矩形 + Pillow 像素统计           │
                    │  白屏/黑屏·横向溢出·重叠·坐标不齐·破图│
                    └────────────────┬─────────────────────┘
                                     │ visual-integrity.json
                    ┌────────────────▼─────────────────────┐
                    │  B Midscene 语义层（VLM 可用时跑）    │
                    │  qa/midscene/run_visual_check.mjs     │
                    │  aiAssert/aiQuery 看整体观感与遮挡    │
                    └────────────────┬─────────────────────┘
                                     │ visual-anomaly.json
                    ┌────────────────▼─────────────────────┐
                    │  HTML 报告「视觉完整性」Tab           │
                    │  .agents/skills/qa-html-report/       │
                    └──────────────────────────────────────┘
```

### 通道 A：确定性探针（已实跑）

`qa/ui/visual_integrity.py` + `qa/ui/test_visual_integrity_ui.py`

| 异常码 | 判据 | 严重度 |
|---|---|---|
| `BLANK_SCREEN` | 截图近乎纯色（亮度标准差 <9、主色 >90%）**且**可见文本 <60 字 | critical |
| `EMPTY_DOM` | 可见文本 <20 字且可见元素 <5 | critical |
| `HORIZONTAL_OVERFLOW` | `scrollWidth - clientWidth > 4px` | critical |
| `ELEMENT_OVERLAP` | 同组卡片两两 rect 交集 >4×4px | critical |
| `GROUP_SIZE_INCONSISTENT` | 同组卡片宽/高极差 >6px | warning |
| `ROW_TOP_MISALIGNED` | 同一视觉行 top 偏差 >8px | warning |
| `GROUP_GAP_UNEVEN` | 相邻卡片水平间距极差 >10px | warning |
| `ELEMENT_OUT_OF_BOUNDS` | 关键元素超出父容器或视口 | warning |
| `TEXT_CLIPPED` | `scrollWidth > clientWidth` 且 overflow 非 visible | warning |
| `BROKEN_IMAGE` | `img.complete && naturalWidth === 0` | critical |
| `JS_UNCAUGHT` / `JS_CONSOLE_ERROR` / `REQUEST_FAILED` | 浏览器诊断事件 | critical / warning |

**反向自验收**：用例故意注入白屏、黑屏、卡片错位、5000px 溢出元素、坏图，
断言探针必须报出对应异常码。探针若恒返回"正常"，这些用例会红。
排除 `qa-error-mirror` / `qa-defect-mirror` 两个测试证据层，避免误报重叠。

### 通道 B：Midscene 语义检查（写好、待 VLM 启用）

`qa/midscene/visual-anomaly-cases.yaml` + `qa/midscene/run_visual_check.mjs`

6 条断言：`VIS-01` 主体已渲染（非白屏/黑屏/纯动画）、`VIS-02` 无可见报错堆栈、
`VIS-03` 关键控件未被遮挡、`VIS-04` 无破图占位、`VIS-05` 整体布局无明显错乱、
`VIS-Q01` `aiQuery` 抽取筛选分组标题。断言写成**具体肯定句**，避免"页面看起来正常"。

**门禁口径**：缺 `MIDSCENE_MODEL_*` 时输出 `status=skipped`，6 条全部登记
「未验证」，**不调用模型、不伪造通过、不阻塞 CI**。报告里用醒目橙色横幅标注。

### 接入与命令

```bash
# 1) 确定性探针（真跑）
PYTHONPATH=qa_framework/tools/envfix BASE_URL=http://127.0.0.1:8000 \
  .venv311/bin/python -m pytest -c qa/pytest.ini \
  qa/ui/test_visual_integrity_ui.py --browser-channel chrome -q

# 2) Midscene 语义检查（当前无 VLM → skipped）
cd qa/midscene && node run_visual_check.mjs

# 3) 生成含「视觉完整性」Tab 的报告
.venv311/bin/python .agents/skills/qa-html-report/scripts/render_report.py \
  --suite "UI::ui::qa/artifacts/junit.xml" \
  --allure-results qa/artifacts/allure-results \
  --visual-report qa/artifacts/visual-integrity.json \
  --visual-report qa/midscene/results/visual-anomaly.json \
  --out qa/artifacts/report.html --assets qa/artifacts/report-assets --split
```

`qa/scripts/run_suite.py` 已自动带上两个 `--visual-report`。

## 四、当前 VLM 状态（2026-12-10 实测）

| 通道 | 结果 | 证据 |
|---|---|---|
| Gemini（经 7890 代理） | ❌ 400 | `User location is not supported for the API use.` |
| DeepSeek `deepseek-flash` | ❌ 402 | `/v1/models` 返回 200 且声明 `input_modalities=['text','image']`，但 chat/completions 返回 `Insufficient Balance` |
| 本地 Ollama `:11434` | ❌ 纯文本 | 仅 `qwen2.5:7b`，无视觉能力 |
| 平台内置 VLM | ❌ 401 | `127.0.0.1:59355/skills/vlm/chat` 会话绑定，非项目可用凭据 |
| `MIDSCENE_MODEL_API_KEY` | 未配置 | 环境 / `.env` 均无 |

**所以 Midscene 目前无法真实调用模型**，这是硬阻塞，不是代码问题。
之前 `cli spec` 里 AI 视觉 0/3 也是这个根因（Gemini 400），不是用例写错。

### 启用步骤

1. 申请一个国内可用 VLM 的 API Key（火山 Doubao-Seed / 阿里 Qwen3-VL /
   智谱 GLM-5V / 自托管 UI-TARS），拿到 OpenAI 兼容 `base_url`。
2. 写入环境变量（**不要把密钥提交进仓库**）：
   ```
   MIDSCENE_MODEL_BASE_URL=https://ark.cn-beijing.volces.com/api/v3
   MIDSCENE_MODEL_API_KEY=...
   MIDSCENE_MODEL_NAME=doubao-seed-2-1-turbo-...
   MIDSCENE_MODEL_FAMILY=doubao-seed
   ```
3. 需要登录态时给 `QA_SESSIONID`（与本仓库 Playwright 用例一致，用
   `Client.force_login` 生成，避免脚本里塞密码）。
4. `cd qa/midscene && node run_visual_check.mjs`，确认 JSON `status=passed`。
5. 定位为**夜间探针 / 改版期探索**，不要放进 PR 的确定性门禁：模型判定有
   非确定性，业界数据里 flaky 是绿→红的首要来源；关键结论仍需客观信号兜底。

## 五、和大厂做法的对应

Google《Software Engineering at Google》：测试金字塔单元 80% / 集成 15% / E2E 5%，
小型测试禁网络、磁盘 I/O 和 sleep；公开数据 16% 用例存在 flaky、单次 1.5%，
84% 的「绿→红」由 flaky 导致，做法是自动检出 → quarantine 隔离 → 限期修复。

对应到本项目：

- 确定性探针 = 廉价、可重复、可进门禁的那一层（本方案默认跑）
- Midscene = 辅助位，做生成/维护用例、探索性验收、跨端；**不进确定性门禁**
- 视觉正确性用 `toHaveScreenshot` + mask 的像素基线，baseline 变更过 PR 审查，
  不能因为红了就 `--update-snapshots`
- 失败保留 trace / 截图 / 录屏，报告统一入口（已由 `qa-html-report` 承担）
