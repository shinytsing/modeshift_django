# 测试 Agent 工作规矩（第 0 轮：立规矩）

> 本文件是测试 Agent 的**硬约束**。每次开工先读这里，读完再动手。
> 违反任何一条，产出视为无效。

## 一、绝对禁止

1. **禁止为了「测试变绿」修改 `apps/` 下的业务代码。**
   这是 Agent 最大的坑：不会写的时候，会悄悄改业务代码让断言通过。
   发现业务代码有问题 → 记录缺陷 + 写 xfail，**不改业务代码**。
2. **禁止连接任何非本地数据库。**
   settings 只用 `qafw_config.settings.test`（sqlite 内存库）。
   严禁指向 `config.settings.production|aliyun|docker_production|fixed_prod`。
3. **禁止真实外部调用。** 爬虫、第三方 API、邮件、Celery 一律 mock。
   `tests/utils/external.py` 已在库层拦截，绕过它等于违规。
4. **禁止跳轮次。** 不允许跳过探索直接写用例。
   顺序固定：探索 → 梳理 → 设计 → 实现 → 执行 → 就绪评估。
5. **禁止 `xfail(raises=None)`。** 必须写 `raises=AssertionError`，
   否则数据库没连上、import 报错都会被当成「已知缺陷」，制造假绿。
6. **禁止用「接口返回 200」当断言。** 必须有具体的值断言、状态断言、副作用断言。

## 二、必须做到

1. **改动前先只读勘察，输出结论，等确认再写文件。**
2. **每次生成用例，必须自己执行 `pytest <目标> -q` 并把真实输出贴出来。**
   红了先自己修；修不好就报告原因，**不要绕过**。
3. **新增依赖必须写进 `requirements-test.txt`。**
4. **测试不许依赖执行顺序**，不许共享可变全局状态。每条用例自己造数据。
5. **缺陷必须带证据**：源码行号 + 实际响应原文。给不出证据的降级为「疑似」。
6. **区分「已验证」和「未验证」**。没有实际执行过的环节，一律写「未验证」。

## 三、命名

- 文件：`test_<模块>_<行为>.py`
- 用例函数：英文 `test_<行为>_<预期>`
- docstring：中文，说明「这条用例在防什么回归」

## 四、本项目的四个专属陷阱（踩过，别再踩）

1. **两套视图两种鉴权。** `apps.grading` 是 DRF；`apps.users` 是普通 Django 视图。
   `force_authenticate` 只对 DRF 生效，普通视图必须 `force_login`（session）。
   用错的表现是「莫名其妙拿到 302」，极难排查。
2. **造数必须补 `UserRole` / `UserStatus`。**
   `create_user` 只触发 `Profile` 的 signal，另外三个关联不会自动建。
   少建 `UserRole` 会让 `admin_required` 抛 `DoesNotExist` 直接跳转。
3. **`User.role` / `User.status` 是反向访问器**，不能拿来做工厂参数名，
   否则 `self.role` 取到的是数据库关系而不是参数。用 `post_generation` 的 `extracted`。
4. **本机环境有两个硬约束**（换机器前必读）：
   - Playwright 自带的 Chromium 120 在 macOS 27 上启动即崩（exit 133），
     必须 `--browser-channel=chrome` 走系统 Chrome。
   - 本机 sitecustomize 把 `Path.mkdir(exist_ok=True)` 弄坏了（对已存在目录仍抛 EEXIST），
     必须 `PYTHONPATH=qa_framework/tools/envfix`。否则服务起不来、pytest tmp_path 报错。

## 五、UI 自动化的额外规矩

1. **定位器优先级**：`get_by_role` > `get_by_label` > `data-testid` > CSS。
   禁止用 `nth-child`、绝对 XPath、文本模糊匹配做主要定位。
2. **每条 UI 用例必须自证**：失败时给截图 + 页面 URL + 报错原文。
3. **UI 用例只覆盖「接口测不到的」**：页面渲染、交互反馈、路由跳转、权限可见性。
   业务逻辑校验放接口层，别在 UI 层重复。
4. **不许 sleep 等元素**，用 `expect(...).to_be_visible()` 这类自动等待。
