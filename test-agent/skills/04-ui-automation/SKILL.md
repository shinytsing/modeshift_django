# Skill 04 · UI 自动化实现

> 对应第 4 轮的 UI 分支。基于 `qa/ui/`（Playwright + pytest-playwright + allure）。
> 前置：接口层已经覆盖了业务逻辑，UI 只补「接口测不到的」。

## 环境（本机两个硬约束，绕不过去）

```bash
# 1. 必须用系统 Chrome
#    Playwright 1.40 自带的 Chromium 120 在 macOS 27 上启动即崩（exit 133）
pytest ui -q --browser-channel=chrome

# 2. 必须带环境补丁
#    本机 sitecustomize 把 Path.mkdir(exist_ok=True) 弄坏了（已存在目录仍抛 EEXIST），
#    被测项目 import 阶段就调它，导致服务起不来、pytest tmp_path 报错
PYTHONPATH=qa_framework/tools/envfix
```

一键：

```bash
cd test-agent
python -m cli ui --base-url http://127.0.0.1:8011
```

## 分工边界（先想清楚再写）

写 UI 用例前先问自己：**这条用例不用浏览器能不能测？**

能 → 放接口层，别放 UI 层。UI 慢、脆、维护成本高。

| 该 UI 测 | 该接口测 |
| --- | --- |
| 页面能渲染（无 500、无模板报错） | 字段校验规则 |
| 按钮点击后的可见反馈 | 数据是否落库 |
| 不同角色的菜单可见性 | 权限判定逻辑 |
| 表单前端校验提示 | 接口错误体结构 |
| 关键旅程能否走通 | 状态机流转 |

## 定位器纪律

优先级从高到低，**不许越级**：

```python
# 1. 角色 + 可访问名称（最稳，跟视觉改版解耦）
page.get_by_role("button", name="提交").click()

# 2. 表单标签
page.get_by_label("用户名").fill("qafw_user_1")

# 3. data-testid（需要前端配合加）
page.get_by_test_id("submit-btn").click()

# 4. CSS（仅当上面都不行，且必须写注释说明为什么）
page.locator("#login-form .btn-primary").click()
```

**禁止**：
- `nth-child(3)` —— 加一个元素就全错位
- 绝对 XPath `/html/body/div[2]/div[1]/...`
- `text=` 做主要定位 —— 文案一改就崩（文案变更频率远高于结构）

## 等待纪律

```python
# 禁止
time.sleep(2)

# 用自动等待 + 具体状态
expect(page.get_by_role("alert")).to_be_visible(timeout=5000)
expect(page).to_have_url(re.compile(r"/dashboard"))
```

点完按钮要等**具体状态**（元素出现/消失、URL 变化），不是等固定秒数。

## 失败必须自证

UI 用例失败时，报告必须有三样，缺一样视为无效：

```
1. 截图（full_page=True）
2. 当前 URL + 页面标题
3. 报错原文（含定位器表达式 + 超时时间）
```

`qa/ui/conftest.py` 已经在测试通过时自动挂截图到 allure。
失败时用 `--screenshot=only-on-failure --tracing=retain-on-failure`。

## 一条合格 UI 用例的样板

```python
def test_未登录访问个人中心会跳登录页(page: Page, base_url: str):
    """防回归：登录态失效后不应白屏，应跳到登录页并带 next 回跳参数。"""
    page.goto(f"{base_url}/users/profile/")

    # 等待跳转完成，而不是 sleep
    expect(page).to_have_url(re.compile(r"/users/login"))
    # 断言回跳参数存在（这是接口层测不到的）
    assert "next=" in page.url
    # 断言页面关键元素可见（证明真的渲染了，不是 500 空页）
    expect(page.get_by_role("heading", name=re.compile("登录"))).to_be_visible()
```

三个断言各管一件事：跳转、参数、渲染。少一个就可能漏问题。

## 遇到元素找不到时的排查顺序

1. **先怀疑自己的定位器**（90% 是这个问题）：是不是文案变了？是不是在 iframe 里？
2. 再怀疑时序：是不是没等加载完？
3. 最后才怀疑页面有 bug。

直接说「页面有 bug」之前，必须给出截图和 DOM 片段作证据。

## 你不做的事

- 不写「打开页面不报错」这种没有断言的冒烟。
- 不用 UI 测接口返回的字段值。
- 不在 UI 层造复杂数据（用工厂或接口准备，UI 只负责验证展示）。
