# 测试框架协作规则（Agent 必读）

本目录是 `modeshift_django` 的接口测试框架，独立于被测代码。
Agent 在本目录工作时，遵守以下硬约束。违反任何一条，视为本次产出无效。

## 0. 边界

- **禁止修改 `../apps/`、`../config/`、`../urls.py`、`../views.py` 的任何内容。**
  业务代码有 bug 时，写用例暴露它，或在 `docs/api-inventory.md` 的「已知缺陷」里登记；
  不允许为了让测试变绿而改业务逻辑。
- 只允许改 `qa_framework/` 下的文件。
- 不新增依赖而不写进 `requirements-test.txt`。

## 1. 每轮的纪律

1. 动手前先只读勘察，输出结论，等确认再写文件。
2. 每写完一批用例，必须自己执行 `../.venv311/bin/python -m pytest --rootdir=. tests -q`，
   并把**真实输出**贴出来。红了先修，修不好就报告原因，不许 `skip` / `xfail` 掩盖。
3. 一次只扩 5 个接口，跑绿再下一批。

## 2. 断言标准（三层，缺一不可）

| 层 | 内容 | 反例 |
| --- | --- | --- |
| HTTP | 状态码 | 只断言 `== 200` |
| 结构 | jsonschema 校验必含字段与类型 | 断言整个 body 全等（改个字段就红） |
| 业务 | 关键字段值 / 数据库状态变化 / 隔离性 | 「页面正常显示」 |

- 失败必须能给出：实际状态码、实际 body、期望值、以及指向证据（文件:行号）。
- 给不出证据的，标为「疑似」，不许写成「已确认 bug」。

## 3. 测试写法规范

- 文件：`test_<模块>_<关注点>.py`；函数名用中文描述行为（可读性优先于英文）。
- 每个用例自己造数据，**不允许依赖执行顺序**，不允许模块级可变全局状态。
- 造数只用 `tests/factories`，禁止在用例里写死手机号 / 密码 / task_id。
- 所有外部调用必须被 `tests/utils/external.py` 拦截；发现漏网，补拦截点，不要在用例里逐个 mock 业务函数。
- 路径集中写在 `tests/endpoints.py`，禁止在用例里散落硬编码 URL。

## 4. 何时可以用 xfail

只有一种情况：**已定位到源码行、已登记进 `docs/04-执行与缺陷.md` 缺陷表**的真实缺陷。

必须同时满足：
- `strict=True` —— 缺陷修好后自动 XPASS 变红，逼我们回来删标记；
- `raises=AssertionError` —— **不许写 `raises=None`**。
  `None` 会把任何异常都当成预期失败，包括「数据库没连上」「import 报错」，
  结果是缺陷存在时绿、缺陷修好时也绿，xfail 变成假绿的遮羞布。

「跑不过就先 xfail」一律不接受。

## 5. 环境

- 解释器：`../.venv311/bin/python`（3.11，已装 pytest 8.3.5 + pytest-django + factory-boy）。
- settings：`qafw_config.settings.test`，**不要**指向 `config.settings.production|aliyun|docker_production`。
- 禁止连接任何非本地数据库；`qafw_config/settings/test.py` 已把 DATABASES 锁死为 sqlite 内存库，
  不要为了让某个用例过而放开它。

## 5.1 这个项目的四个陷阱（踩过，别再踩）

1. **两套视图，两种鉴权**。`apps.grading` 是 DRF，`apps.users`/`apps.content` 是普通 Django 视图。
   `force_authenticate` 只对 DRF 生效；普通视图必须用 `force_login`（session）。
   用错了表现是「莫名其妙拿到 302」，很难查。
2. **造数必须补 `UserRole`/`UserStatus`**。`create_user` 只触发 `Profile` 的 signal，
   少建 `UserRole` 会让 `admin_required` 抛 `DoesNotExist` 直接跳转。
3. **`User.role` / `User.status` 是反向访问器**，不能拿来做工厂参数名，
   否则 `self.role` 取到的是数据库关系而不是参数。工厂参数用 `post_generation` 的 `extracted`。
4. **`content` 域的表已被迁移 0009 删除**，任何查询都会 `no such table`。
   不要为它写用例（见 `docs/04-执行与缺陷.md` F7）。

## 5.2 动手前必须先看 docs

**不允许跳过探索直接写用例。** 顺序固定：

```
docs/01-系统探索.md → 02-业务梳理.md → 03-用例设计.md → 写代码 → 04-执行与缺陷.md
```

新接一个业务域时，先补 01/02/03，再动 `tests/`。没有 03 里的判定表/等价类，
写出来的用例就是「接口返回 200」这种没有信息量的东西。

## 6. 报告格式

每批完成后按下面格式汇报，不写散文：

```
批次：<接口名>
命令：pytest ... -q
结果：X passed, Y failed, Z xfailed（耗时 Ns）
变更：<新增/修改的文件列表>
未解决：<缺陷 ID + 一句话>
```
