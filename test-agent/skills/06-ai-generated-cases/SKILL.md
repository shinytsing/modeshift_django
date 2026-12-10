# Skill 06 · AI 生成用例 → AI 执行 → 门禁

> 一条从路由到门禁的自动化链路：`explore → scenarios → gen → midscene → gate`
>
> 定位：这不是替代手写用例，是**在没人手写的地方铺一层低成本覆盖**。
> 手写用例负责关键路径的精确断言；AI 用例负责广度和快速发现「页面打不开了」。

## 什么时候用

- 新功能上线前，想快速扫一遍所有页面有没有 500 / 白屏
- 改版后，想确认「大部分页面还在」
- 需要一批候选用例给测试同学当草稿

## 什么时候不要用

- 涉及支付、删除、权限边界 —— 必须手写精确断言
- 需要严格复现的回归 —— AI 执行有随机性，不适合当唯一门禁
- 模型额度不可用 —— 见下面「已知卡点」

## 五个环节

| 环节 | 命令 | 产物 | 是否调模型 |
|---|---|---|---|
| 1 扫路由 | `cli explore` | `test-agent/docs/route-inventory.md` | 否 |
| 2 筛场景 | `cli scenarios` | `qa/generated/scenarios/candidates.{json,md}` | 否 |
| 3 写用例 | `cli gen` | `qa/generated/cases/generated-ui.yaml` | 是（文本模型） |
| 4 执行 UI | `cli midscene` | `qa/midscene/results/midscene-results.json` | 是（视觉模型） |
| 5 卡门禁 | `cli gate` | pytest 结果 + Allure 附件 | 否 |

一键（需要服务已启动）：

```bash
cd test-agent
../.venv311/bin/python -m cli chain --limit 6
```

`chain` 会串跑 `scenarios → gen → midscene → gate`，每步失败立即停。
退出码有语义，别只看红绿：

| 退出码 | 含义 | 该做什么 |
|---|---|---|
| 0 | 链路跑通 | 看 Allure 报告 |
| 1 | 某一步真的失败 | 看该步产物，是产品问题还是接线问题 |
| 2 | 模型额度/凭据不可用 | **不是用例失败**，充值或换 key 后重跑 |

分开跑（调试单步时用）：

```bash
cd test-agent
../.venv311/bin/python -m cli explore
../.venv311/bin/python -m cli scenarios
../.venv311/bin/python -m cli gen --limit 6
../.venv311/bin/python -m cli midscene
../.venv311/bin/python -m cli gate
```

## 每一步的坑（都是实际踩过的）

### 2 筛场景：规则要持续收紧

初版只排除了 `api/`、`admin/`、静态资源，结果 `/health/`（返回 JSON）、
`/google-oauth-test/`（依赖外部）、`/modern-demo/`（当时 500）都混了进来。

收紧后额外排除：`.json`、`manifest.json`、`oauth`、调试页、运维探针。
**规则是活的**，每跑一轮看 `candidates.md` 里的「排除原因」表，不对就改。

### 3 写用例：必须喂真实页面内容

第一次生成时，提示词里我手写了「首页标题含测试字样」当上下文。
结果 LLM 照抄，而首页真实标题是 `ModeShift` —— 用例一跑就红，且红得毫无意义。

修法：`gen` 现在会**先抓每个页面的真实 `<title>` 和 `<h1>`** 再交给 LLM。
另外遇到重定向要**不跟随**，否则需要登录的页面会抓到首页标题，
`needs_auth` 判错、断言写歪（`/tools/` 就踩过这个坑）。

### 3 写用例：弱断言必须硬拦

LLM 很爱写「地址栏路径包含 xxx」。这种断言页面只要能打开就成立，等于没测。

`gen` 的校验器里有一条正则专门拦：`地址|URL|路径包含|状态码|正常显示|正常访问|无报错|加载成功`。
命中就判不合格、带着错误回喂重试。

### 3 写用例：不能断言「浏览器标签页标题」

**这是视觉 Agent 的原理限制，不是配置问题。**
Midscene 只看页面截图，看不到浏览器标签栏。断言「标签页标题包含 xxx」会随机通过或失败——
实测同一个用例、同一个页面，两轮跑出相反结果。

这类断言比不写更糟：它让门禁变成掷骰子。

`gen` 现在两道拦：
1. 提示词里明确禁止
2. `validate()` 用正则 `标签页标题|标签栏|浏览器标题|browser title|tab title` 硬拦

正确写法是断言**页面上可见的文字**，例如「页面上能看到包含 ModeShift 的文字」。

### 3 写用例：断言措辞要容忍排版换行

实测踩过：`/resume-3d/` 页面上「高杰」和「测试开发工程师」是两行大字，
LLM 写成「页面上能看到大标题 高杰测试开发工程师」（连在一起），AI 判定失败。

页面没问题，是断言太严。写断言时对会被 CSS 拆行的文本要放宽，
比如断言「页面上能看到 高杰」而不是拼接后的整串。

### 4 执行：每条用例独立上下文

共用 page 时，前一条用例的弹窗、登录态会渗到后一条，
表现是「单跑能过、连跑就挂」—— 这种假失败比没测试更糟。

所以 `run_cases.mjs` 每条用例 `newContext()`，用完 `close()`。

### 5 门禁：放在 `ai_gate/` 而不是 `ui/`

`ui/conftest.py` 有 autouse fixture 会为**每个** ui 用例启动浏览器。
门禁用例只读 JSON，放进 `ui/` 会白启动浏览器，还会在浏览器起不来时假红。

## 已知卡点

**模型额度**。DeepSeek 余额耗尽时会报 `402 Insufficient Balance`。
**现在默认走 Gemini**（`gemini-3.5-flash-lite`），key 在 `.env` 的 `GEMINI_API_KEY`。

### 代理是这台机器的坑（重要）

本机有两个代理端口：

| 端口 | 状态 |
|---|---|
| `127.0.0.1:59700` | **坏**，返回 502。它被写进了 `HTTPS_PROXY` 环境变量 |
| `127.0.0.1:7890` | **好**，Clash 默认端口，Google/OpenAI 都通 |

排查时如果直接继承环境变量，会连到 59700 然后报「模型不可用」，
**极易误判成「网络被墙」或「key 失效」**。实际只是代理指错了。

因此 `cli midscene` 显式设 `MIDSCENE_MODEL_HTTP_PROXY`（Midscene 自己的变量，
由 openai SDK 直接消费，比改 `HTTPS_PROXY` 可靠），默认 `http://127.0.0.1:7890`。

### Gemini 的 OpenAI 兼容端点

Midscene 内部用 openai SDK 发请求，所以 base_url 必须是兼容端点：

```
https://generativelanguage.googleapis.com/v1beta/openai
```

不是 `/v1beta`——后者是原生 REST 格式，openai SDK 打过去会超时。

### 模型名会下线

`gemini-3.8-flash` 和 `gemini-2.5-flash` 都已下线（后者提示 "no longer available to new users"）。
现在用 `gemini-3.5-flash-lite`。

**项目里模型名已集中到 `settings.GEMINI_MODEL`**（`config/settings/base.py`），
4 个 service 都从这里取，不要再各自硬编码。改模型只改一处或改 `.env` 的 `GEMINI_MODEL`。

### 额度不可用时的验证办法

`test-agent/tools/offline_selftest.py` 用本地 mock 模型跑通 `gen` 与 `gate` 的接线，
证明「管道没接错」。它**不验证**模型质量，只验证链路本身：

```bash
.venv311/bin/python test-agent/tools/offline_selftest.py
```

## 门禁实现里的一个坑

`allure.attachment_type` 没有 `JPEG`，只有 `JPG`。写 `JPEG` 会在**失败分支**里抛
`AttributeError`，把「用例失败」变成「用例报错」，真实失败原因被盖掉。
这个 bug 只在失败路径触发，所以通过时永远发现不了。

## 产物怎么 review

`gen` 出来的 YAML 是**草稿**，不是成品。合并进主用例前至少看三件事：

1. `needs_auth` 对不对（错了会整条跑歪）
2. 断言是不是描述具体内容（不是 URL、不是「正常」）
3. `page` 路径是否真实存在

满意的手写用例留在 `qa/ui/`，AI 草稿留在 `qa/generated/`，两者不要混。
