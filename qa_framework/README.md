# qa_framework — Django 接口测试框架

被测项目：`modeshift_django`（Django 4.2 + DRF）。本目录独立于被测代码，**不改一行业务代码**。

## 这套框架是怎么来的（按顺序，不能跳）

```
01 系统探索  →  02 业务梳理  →  03 用例设计  →  04 执行与缺陷
   ↓               ↓                ↓                ↓
886 路由分域      权限矩阵         判定表/等价类      36 passed
存活状态实测      状态机           迁移矩阵          15 xfailed
表结构核对        异常态清单       故意不测什么      10 个缺陷
```

每一步的产物都在 `docs/`，都可以单独拿出去讲。**先探索再动手**，不是拿到项目就写用例。

| 文档 | 内容 | 一句话 |
| --- | --- | --- |
| `01-系统探索.md` | 886 路由分域、存活状态实测、DB 与代码一致性核对 | 把「代码里有什么」变成「线上能用什么」 |
| `02-业务梳理.md` | 权限矩阵、账号状态机、主流程与异常态 | 从「有哪些接口」升级到「业务怎么流转」 |
| `03-用例设计.md` | 判定表、等价类、迁移矩阵、故意不测什么 | 每条用例都要有明确断言 |
| `04-执行与缺陷.md` | 失败归类、10 个缺陷及证据、修复优先级 | 失败必须归类，不能笼统报「挂了」 |
| `05-grading接口清单.md` | grading 域字段级事实（附录） | serializer 必填项、分页、错误信封 |

## 跑起来

```bash
cd qa_framework
./run.sh                 # 全量（进程内 sqlite，不需要起服务）
./run.sh -m smoke        # 只跑金路径
./run.sh --cov           # 带覆盖率 + junit 报告
./run.sh tests/api/test_users_login_state.py   # 单文件

# 起服务 + 三套测试（演示用）
./tools/demo.sh 8011
```

当前基线：**36 passed, 15 xfailed**，约 28s，不联网、不连数据库。

> 15 条 xfailed 全部是 `strict=True, raises=AssertionError`：
> 缺陷在 → xfail 不阻塞 CI；缺陷修好 → **XPASS 变红**，强制回来删标记。
> 用 `--runxfail` 可以逐条看到真实的断言失败消息。

## 目录

```
qa_framework/
├── AGENTS.md                  # Agent 协作硬约束
├── pytest.ini                 # rootdir / settings / markers 唯一入口
├── run.sh                     # 统一执行入口
├── requirements-test.txt      # 测试依赖（与被测项目 requirements.txt 分离）
├── qafw_config/settings/
│   └── test.py                # sqlite 内存库 + locmem + eager celery + 临时 BASE_DIR
├── docs/                      # ★ 四个阶段的产物，本框架的核心
├── ci/github-actions.yml      # CI 配置
├── tools/
│   ├── demo.sh                # 一键：起服务 + 三套测试
│   ├── dev_server.py          # 带环境补丁的 runserver
│   └── envfix/sitecustomize.py# 修复本机 Path.mkdir(exist_ok) 缺陷
└── tests/
    ├── conftest.py            # 三种身份 fixture（user / admin / superuser）
    ├── endpoints.py           # 路径集中管理
    ├── factories/             # 造数（自动补齐 UserRole/UserStatus）
    ├── utils/
    │   ├── client.py          # AuthClient：force_login + JSON/form 双通道
    │   ├── schema.py          # jsonschema + 错误信封断言
    │   ├── external.py        # 库层网络拦截
    │   └── bootstrap.py       # 绕开 import 期落盘
    └── api/
        ├── test_users_login_state.py       # 登录判定表（6 格）
        ├── test_users_admin_status.py      # 状态等价类 + 迁移矩阵 + 时间边界
        ├── test_users_permission.py        # 权限判定表（4 种身份）
        ├── test_users_error_contract.py    # 错误码 + 内部信息泄露
        ├── test_grading_list_contract.py   # grading 只读契约
        ├── test_grading_upload_validation.py
        ├── test_grading_permission.py
        ├── test_grading_status_flow.py
        └── test_grading_known_defect_404.py
```

## 探索阶段挖出来的东西（这才是重点）

不做探索直接写用例，永远发现不了这些：

| 发现 | 怎么发现的 |
| --- | --- |
| `content` 域全部接口 500，8 个模型的表被迁移 0009 删了，但代码还在用 | 只读查 `db.sqlite3` 的 `sqlite_master`，发现 `content_*` 一张表都没有 |
| 封禁账号能正常登录 | 读 `user_login_api` 发现只调 `authenticate()`，再用三种状态实测确认 |
| 管理接口接受任意 status 字符串并入库 | 读代码发现直接赋值，实测写入 `totally_invalid_value` |
| `is_superuser=True` 进不了业务后台 | 读 `admin_required` 发现只认 `UserRole`，再实测超管拿到 302 |
| 越权返回 302 HTML 而不是 403 JSON | 实测普通用户调管理 API，看 `Location` 头 |
| 暂停到期后 `status` 与 `is_active` 自相矛盾 | 读 `models.py:56-62`，再构造过期数据验证 |

## 几个必须能讲清楚的技术决策

### 1. 为什么用 `force_login` 而不是 `force_authenticate`

项目里有两套视图：`apps.grading` 是 DRF，`apps.users`/`apps.content` 是普通 Django 视图。
`force_authenticate` 只设 `request._force_auth_user`，**只有 DRF 认证类读它**；
普通视图的 `request.user` 来自 session，会拿到 AnonymousUser，用例莫名其妙变 302。
`force_login` 走真实 session，两种都认。

### 2. 为什么造数必须补 `UserRole` / `UserStatus`

注册 API 会建这三个关联，但 `User.objects.create_user()` 只触发 `Profile` 的 signal。
少建 `UserRole` 会让 `admin_required` 抛 `DoesNotExist` 直接跳转，
用例会因为「造数不完整」假红，而且极难排查。

### 3. 为什么 `xfail` 必须写 `raises=AssertionError`

`raises=None` 会把**任何**异常都当成预期失败——包括「数据库没连上」「import 报错」。
结果就是：缺陷存在时绿，缺陷修好时也绿，xfail 变成了假绿的遮羞布。

### 4. 为什么不给 `content` 域写用例

它不是「没测」，是**功能不可用**。写用例只能二选一：断言 500（锁死错误行为）
或断言 200（永远红）。正确动作是报缺陷（F7）等修复。

### 5. 本地跑 UI 的两个硬约束

1. **必须用系统 Chrome**：`--browser-channel=chrome`。
   Playwright 1.40 自带的 Chromium 120 在 macOS 27 上启动即崩（exit 133）。
2. **必须先修 `Path.mkdir`**：`PYTHONPATH=qa_framework/tools/envfix`。
   本机 sitecustomize 把 `Path.mkdir(exist_ok=True)` 弄坏了（对已存在目录仍抛 EEXIST），
   被测项目 import 阶段就调它，导致服务起不来、pytest tmp_path 报错。

`tools/demo.sh` 已封装这两条。

## 与原始六轮规格的偏差

| 规格写法 | 实际做法 | 原因 |
| --- | --- | --- |
| `config/settings/test.py` | `qafw_config/settings/test.py` | 根目录已有 `config` 包，同名包会互相遮蔽（实测被合并成命名空间包） |
| `api_client` / `mock_external` | `client_anon` / `auth_client` / `admin_client` / `superuser_client` / `guard` | 身份要具名才看得懂；`guard` 能反向断言「确实没联网」 |
| 一个 `test_smoke.py` 放 4 条 | 按业务域和关注点拆成 9 个文件 | 失败原因不同，分开后报错能直接定位环节 |
| `--cov=apps` | `--cov=apps/grading` | `apps` 下 173 个 model，全量统计撑爆分母、掩盖真实覆盖率 |

## 已验证 / 未验证

| 项 | 状态 |
| --- | --- |
| 36 passed, 15 xfailed | ✅ 已验证（`.venv311`） |
| 文件顺序倒置后仍全绿 | ✅ 已验证（防「依赖执行顺序」） |
| 不联网 | ✅ 已验证（库层拦截，全量无外呼） |
| 真实服务可启动 | ✅ 已验证（`/health/` 200；`/content/` 500 已定位） |
| `--cov` + junit 报告 | ✅ 已验证 |
| `pytest -n 4` 并行 | ⚠️ 未实测（本机 xdist 会撞同一个 `Path.mkdir` 缺陷） |
| GitHub Actions | ⚠️ 配置已写，未在真实 runner 跑过 |
