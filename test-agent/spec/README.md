# 用例规范（唯一真相源）

`spec/` 是整条链路的源头。所有用例都写在这里，其他产物全部由脚本从它生成：

```
spec/requirements/*.md   需求（人写，或 AI 从 PRD 提炼）
        │
        ▼
spec/cases/*.yaml        用例（人写或 AI 生成，唯一真相源）
        │
        ├── build ──▶ qa_framework/tests/generated/test_spec_api.py   API pytest 代码
        │            qa/ui/generated/test_spec_ui.py                  UI pytest 代码
        │            qa/midscene/generated/cases.yaml                Midscene AI 执行用例
        │
        └── run ────▶ qa/qa/artifacts/allure-results/                Allure 原始结果
                     qa/qa/artifacts/report/index.html              统一追溯报告
```

**原则：只改 YAML，不改生成物。** 生成物头部都有 `自动生成，请勿手改` 标记，`build` 会整目录覆盖。

---

## 一、需求文件 `spec/requirements/<需求id>.md`

文件名即需求 id，例如 `REQ-001.md`。固定小节：

```markdown
# REQ-001 3D 简历页展示

## 背景
一句话说明这个需求要解决什么。

## 验收标准
- [ ] AC-1 打开 /resume-3d/ 能看到姓名与职位
- [ ] AC-2 导航栏有经历、质量路径、能力栈、教育四个入口
- [ ] AC-3 有「下载简历 PDF」按钮

## 涉及接口
| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | /health/ | 健康检查 |

## 涉及页面
| 路径 | 说明 |
| --- | --- |
| /resume-3d/ | 3D 简历页 |

## 不测范围
说明本轮不覆盖什么，以及为什么。
```

验收标准里的 `AC-n` 编号会被用例引用，报告据此做「需求→用例→结果」追溯。

---

## 二、用例文件 `spec/cases/<需求id>.yaml`

一个需求一个文件，顶层是数组。字段固定，不允许自创。

### 公共字段

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 全局唯一，格式 `<需求id>-<序号>`，如 `REQ-001-01` |
| `title` | string | 是 | 说明测什么行为，不要写成「打开 xx 页面」 |
| `type` | string | 是 | `api` 或 `ui` |
| `priority` | string | 是 | `P0` / `P1` / `P2` |
| `requirement` | string | 是 | 对应的需求 id，如 `REQ-001` |
| `acceptance` | list | 是 | 覆盖的验收标准编号，如 `[AC-1, AC-2]` |
| `preconditions` | list | 否 | 前置条件，如 `用户已登录` |
| `tags` | list | 否 | 标签，如 `[smoke, contract]` |
| `source` | string | 否 | 用例来源：`manual` 或 `ai:<模型名>`。由 `gen --from-requirement` 自动写入 |
| `generated_from` | string | 否 | 来源需求文件，如 `spec/requirements/REQ-001.md` |
| `code_files` | object | 否 | 关联的代码产物路径，如 `{ui: ..., ai: ...}` 或 `{api: ...}` |

`source` / `generated_from` / `code_files` 会出现在追溯报告的摘要里。
它们证明「这条用例从哪个需求来、生成了哪些代码、对应哪些执行结果」，
不是装饰字段——没有它们，AI 生成的用例无法和需求 ID 建立可查的关联。

### API 用例额外字段

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `request` | object | 是 | `method` / `path` / `auth` / `json` / `form` / `params` |
| `expected` | object | 是 | `status` / `json` / `json_schema` / `contains` / `not_contains` |

`request.auth` 取值：
- `none` —— 未登录客户端
- `user` —— 普通登录用户
- `admin` —— 业务管理员
- `superuser` —— Django 超管

`expected` 各键含义：

| 键 | 说明 |
| --- | --- |
| `status` | 期望状态码，int 或 list（如 `[401, 403]`） |
| `json` | 字段精确匹配，点号路径，如 `{"count": 0}` |
| `json_schema` | JSON Schema 片段，校验结构 |
| `contains` | 响应文本必须包含的子串列表 |
| `not_contains` | 响应文本不得包含的子串列表（用于防泄露 ORM 原文、Traceback） |

### UI 用例额外字段

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `page` | string | 是 | 页面路径，原样照抄需求里的路径 |
| `steps` | list | 是 | 自然语言步骤，Playwright 用定位器执行，Midscene 用视觉执行 |
| `assertions` | list | 是 | 自然语言断言，必须是可判定真假的具体事实 |

UI 断言硬性约束（生成器会校验）：

1. 禁止描述 URL、状态码、「正常显示」这类必然成立的空话。
2. 禁止断言浏览器标签页标题 —— 视觉 Agent 看不到标签栏。
3. 禁止把可能换行/带分隔符的文字连成长句，写成「同时能看到 A 和 B」。

---

## 三、示例

见 `spec/cases/REQ-001.yaml` 与 `spec/requirements/REQ-001.md`。

---

## 四、为什么用 YAML 而不是直接写 pytest

| | 直接写 pytest | YAML 为源 |
| --- | --- | --- |
| 改一条断言 | 重跑 AI 或手改代码 | 改 1 行 YAML |
| 同一用例跑 API+UI | 写两份 | 一份 YAML，生成两份 |
| 追溯需求 | 靠命名约定，容易断 | `requirement`/`acceptance` 字段强制关联 |
| AI 生成 | 输出 200 行代码，容易出错 | 输出 20 行结构化数据，校验成本低 |

这个思路和 GitHub 上 `Api-Test-MCP`、`claude-test` 等项目一致：AI 只产出结构化数据，执行交给框架。
