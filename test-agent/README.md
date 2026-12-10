# test-agent — 会做 UI 与接口自动化的测试 Agent

一个能落地的测试 Agent：**先探索、再设计、最后编码**，而不是拿到项目就开始写用例。

```
test-agent/
├── AGENTS.md                  # 第 0 轮：硬约束（禁止改业务代码等）
├── agents/                    # 角色定义
│   ├── orchestrator.md        #   编排者：驱动六轮，做闸门检查
│   ├── api-tester.md          #   接口自动化工程师
│   └── ui-tester.md           #   UI 自动化工程师
├── skills/                    # 可复用指令包（按六轮编号）
│   ├── 01-explore-system/     #   只读勘察，产出接口事实清单
│   ├── 02-design-cases/       #   判定表/等价类/迁移矩阵
│   ├── 03-api-automation/     #   接口用例实现
│   ├── 04-ui-automation/      #   Playwright UI 用例
│   └── 05-readiness-review/   #   五列评分表，决定「不测什么」
├── specs/
│   └── test-plan-template.md  #   测试计划模板
├── mcp/
│   └── playwright.json        #   Playwright MCP 配置
└── cli/                       # ★ 真正能跑的部分
    └── __main__.py
```

## 快速开始

```bash
cd test-agent

# 1. 环境自检（不过就别往下走）
../.venv311/bin/python -m cli doctor

# 2. 第 1 轮：只读扫描全部路由
../.venv311/bin/python -m cli explore

# 3. 看六轮走到哪了
../.venv311/bin/python -m cli status

# 4. 第 4 轮：跑接口 / UI
../.venv311/bin/python -m cli api -m smoke
../.venv311/bin/python -m cli ui --base-url http://127.0.0.1:8011
```

## 命令一览

| 命令 | 作用 | 轮次 |
| --- | --- | --- |
| `cli doctor` | 环境自检：解释器、补丁、Chrome、pytest | 0 |
| `cli explore` | 递归解析路由，产出 `docs/route-inventory.md` | 1 |
| `cli status` | 六轮进度，缺哪一轮一目了然 | - |
| `cli api [-m smoke] [-t 路径]` | 跑接口用例 | 4 |
| `cli ui [--base-url URL] [-t 路径]` | 跑 UI 用例 | 4 |
| `cli all` | doctor + explore + api | 0/1/4 |

## 六轮流程与闸门

```
第 0 轮  立规矩     →  AGENTS.md
第 1 轮  只读勘察   →  docs/01-系统探索.md        ← 闸门：必须有实测状态码
第 2 轮  业务梳理   →  docs/02-业务梳理.md        ← 闸门：权限矩阵 + 状态机
第 3 轮  用例设计   →  docs/03-用例设计.md        ← 闸门：每条用例能对应判定表一格
第 4 轮  实现与执行 →  tests/ + 真实 pytest 输出   ← 闸门：失败已归类
第 5 轮  就绪评估   →  五列评分表                  ← 闸门：写了「不测什么」
```

**不许跳轮。** 跳过第 1 轮的后果是只测自己看得懂的部分；
跳过第 3 轮的后果是 8 条用例全在测同一个等价类。

## 这个 Agent 和「让 AI 直接写用例」的区别

| 直接写用例 | 这个 Agent |
| --- | --- |
| 拿到项目就找 DRF 接口 | 先扫 886 条路由，发现 ViewSet 只占 3.5% |
| 认为代码里有 = 功能可用 | 查 `sqlite_master`，发现 8 个模型的表被删了 |
| 用例断言「返回 200」 | 断言状态码 + 响应值 + 数据库副作用 + 反向断言 |
| 红了就改业务代码 | 红了先归类，是业务 bug 就报缺陷，**不改业务代码** |
| 全量接口都写脚本 | 五列评分表，明确「仅手工」「暂缓」「不测」 |

## 实际战绩（在本项目上跑出来的）

- 接口用例：**36 passed, 15 xfailed**
- 发现缺陷：**10 个**（含 2 个高危：封禁账号可登录、管理接口接受任意状态值）
- 定位到一个整域功能不可用（content 域 8 个模型无表，全部 500）
- UI 用例：**39 passed**（真实 Chrome）

## 移植到别的项目

1. 复制 `test-agent/` 到新项目根目录
2. 改 `AGENTS.md` 里的「四个专属陷阱」（换成新项目的坑）
3. 改 `cli/__main__.py` 里的 `PY` / `ENVFIX` / 文档路径常量
4. 跑 `cli doctor` → `cli explore`，拿到路由清单后开始第 2 轮

`skills/` 里的方法论是通用的，不用改；
`agents/` 里的分工也是通用的，只需按项目调整「分工边界」表。

## 已知限制（如实标注）

| 限制 | 说明 |
| --- | --- |
| `cli ui` 需要服务已启动 | 不会自动拉服务；用 `qa_framework/tools/demo.sh` 或手动起 |
| `cli explore` 依赖测试 settings | 需要 `qafw_config.settings.test` 可 import |
| `cli status` 只查固定 5 个文件 | 新增轮次产物需同步改 `ROUNDS` 常量 |
| 未接入 CI | `ci/` 只有 qa_framework 的配置，test-agent 本身没有流水线 |
