"""UI 证据采集：错误态可见化 + 语义化截图时机 + 失败诊断。

## 为什么这样改

1. **错误在截图里看不见**。页面所有错误都走原生 ``alert()``
   （``templates/tools/food_randomizer.html`` 的 1672/1686/1691/1737/1742/1751/
   1958/1983/1987 行）。原生对话框属于浏览器 UI，不属于页面 DOM，
   ``page.screenshot()`` 永远拍不到它 —— 于是报告里"点了按钮但看不出错"。
   这里在测试期注入一个 DOM 镜像横幅：``window.alert`` 被包一层，
   **保留原生 alert 调用**（产品行为与用例的 dialog 断言都不变），
   额外把错误文字写进页面内可见的红色横幅，供截图取证。
   镜像是测试证据，不是产品自带的错误提示，报告里会标注。

2. **截图时机**。原来只在 ``pytest_runtest_makereport(call)`` 结束时补拍一张，
   是"用例跑完后的残影"，且 69 张都叫「页面截图」。现在提供
   ``evidence.capture(label)``：用例先用 ``expect(...).to_be_visible()``
   等到状态语义就绪，再截图；``capture`` 内部等字体加载 + 两帧绘制，
   避免"点击后立刻拍"拍到半渲染 / 动画中间态。

3. **失败瞬间证据**。失败时额外附上控制台错误、失败请求、页面可见文本、
   错误横幅文本，让"肉眼可见的错误"有文字佐证。
"""

from __future__ import annotations

import allure
import pytest
from playwright.sync_api import Page

# JPEG 质量。55 在报告里看文字和布局足够，体积约为 PNG 的 1/8~1/12。
_JPEG_QUALITY = 55

# 在页面里镜像原生 alert，保留原生调用。仅测试期注入，不改产品代码。
_ALERT_MIRROR_JS = r"""
(() => {
  if (window.__qaAlertMirrorInstalled) return;
  window.__qaAlertMirrorInstalled = true;
  const nativeAlert = window.alert;
  window.__qaAlerts = [];
  const show = (msg) => {
    try {
      let el = document.getElementById('qa-error-mirror');
      if (!el) {
        el = document.createElement('div');
        el.id = 'qa-error-mirror';
        el.setAttribute('role', 'alert');
        el.style.cssText = [
          'position:fixed', 'top:0', 'left:0', 'right:0', 'width:100%',
          'box-sizing:border-box', 'z-index:2147483647',
          'padding:14px 22px', 'background:#b42318', 'color:#ffffff',
          'border-bottom:5px solid #7a271a',
          'font:700 21px/1.45 -apple-system,BlinkMacSystemFont,PingFang SC,sans-serif',
          'box-shadow:0 8px 26px rgba(0,0,0,.4)', 'white-space:pre-wrap',
          'text-align:center', 'letter-spacing:.5px'
        ].join(';');
        (document.body || document.documentElement).appendChild(el);
      }
      el.textContent = '【测试证据 · 页面错误】' + String(msg);
      el.style.display = 'block';
    } catch (e) {}
  };
  window.__qaShowMirror = show;
  window.alert = function (msg) {
    window.__qaAlerts.push(String(msg));
    show(msg);
    return nativeAlert ? nativeAlert.call(window, msg) : undefined;
  };
})();
"""

# 等字体与两帧绘制，保证截到的是"肉眼所见"的成品状态而不是半渲染中间态。
_SETTLE_JS = r"""
() => new Promise((resolve) => {
  const done = () => requestAnimationFrame(() => requestAnimationFrame(resolve));
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(done, done);
  } else {
    done();
  }
})
"""


class Evidence:
    """绑定到当前 page 的证据采集器，用例通过 ``evidence`` fixture 使用。"""

    def __init__(self, page: Page):
        self.page = page

    def settle(self) -> None:
        try:
            self.page.evaluate(_SETTLE_JS)
        except Exception:  # 页面已关闭 / 正在导航时不要掩盖真实失败
            pass

    def capture(self, label: str, *, full_page: bool = True) -> None:
        """在**状态已经可见之后**截图，命名说明这张图拍到了什么。

        调用方必须先 ``expect(locator).to_be_visible()`` 或等价等待，
        不要在 click 之后直接调用 —— 那正是"时机不对"的做法。
        """
        self.settle()
        try:
            allure.attach(
                self.page.screenshot(full_page=full_page, type="jpeg", quality=_JPEG_QUALITY),
                name=f"状态截图 · {label}",
                attachment_type=allure.attachment_type.JPG,
            )
        except Exception:
            pass

    def error_banner(self):
        """页面内可见的错误镜像横幅（测试期注入，非产品 UI）。"""
        return self.page.locator("#qa-error-mirror")

    def alerts(self) -> list[str]:
        try:
            return list(self.page.evaluate("window.__qaAlerts || []"))
        except Exception:
            return []

    def show_defect(self, text: str, heading: str = "缺陷证据") -> None:
        """把断言/偏差结论渲染成页面内可见横幅，让缺陷在截图里肉眼可见。

        用于 xfail / 预期失败用例：在 assert 之前调用，否则断言抛出后
        后续截图根本不会执行，报告里就只有堆栈没有画面。
        """
        try:
            self.page.evaluate(
                """([heading, text]) => {
                    let el = document.getElementById('qa-defect-mirror');
                    if (!el) {
                      el = document.createElement('div');
                      el.id = 'qa-defect-mirror';
                      el.style.cssText = [
                        'position:fixed','bottom:0','left:0','right:0','width:100%',
                        'box-sizing:border-box','z-index:2147483646',
                        'padding:14px 20px','background:#ff8a3d','color:#3b1d05',
                        'border-top:5px solid #9a3412',
                        'font:700 16px/1.5 -apple-system,BlinkMacSystemFont,PingFang SC,monospace',
                        'box-shadow:0 -8px 26px rgba(0,0,0,.35)',
                        'white-space:pre-wrap','text-align:left'
                      ].join(';');
                      document.body.appendChild(el);
                    }
                    el.textContent = heading + '：' + text;
                    el.style.display = 'block';
                }""",
                [heading, text],
            )
        except Exception:
            pass


def _capture(page: Page, label: str) -> None:
    """hook 用的兜底截图：成功/失败都保底有一张最终状态。"""
    try:
        page.evaluate(_SETTLE_JS)
    except Exception:
        pass
    try:
        allure.attach(
            page.screenshot(full_page=True, type="jpeg", quality=_JPEG_QUALITY),
            name=f"状态截图 · {label}",
            attachment_type=allure.attachment_type.JPG,
        )
        allure.attach(
            f"URL: {page.url}\nTitle: {page.title()}",
            name="页面位置",
            attachment_type=allure.attachment_type.TEXT,
        )
    except Exception:  # 页面已关闭 / 浏览器崩溃时不要再抛，否则掩盖真实失败
        pass


def _attach_diagnostics(page: Page, diag: dict) -> None:
    """失败时把"肉眼可见的错误"补上文字佐证。"""
    chunks: list[str] = []
    try:
        banner = page.locator("#qa-error-mirror")
        if banner.count() and banner.first.is_visible():
            chunks.append("页面内可见错误横幅（测试镜像）:\n" + banner.first.inner_text())
        defect = page.locator("#qa-defect-mirror")
        if defect.count() and defect.first.is_visible():
            chunks.append("页面内可见缺陷横幅（测试注入）:\n" + defect.first.inner_text())
        chunks.append("alert 记录:\n" + "\n".join(page.evaluate("window.__qaAlerts || []")))
        chunks.append(
            "页面可见文本(前 1500 字):\n" + page.evaluate("document.body ? document.body.innerText.slice(0,1500) : ''")
        )
    except Exception:
        pass
    if diag.get("console"):
        chunks.append("控制台 error:\n" + "\n".join(diag["console"][:20]))
    if diag.get("pageerror"):
        chunks.append("未捕获页面异常:\n" + "\n".join(diag["pageerror"][:20]))
    if diag.get("requestfailed"):
        chunks.append("失败请求:\n" + "\n".join(diag["requestfailed"][:20]))
    if chunks:
        allure.attach(
            "\n\n".join(chunks),
            name="失败时页面诊断",
            attachment_type=allure.attachment_type.TEXT,
        )


@pytest.fixture
def evidence(page: Page) -> Evidence:
    return Evidence(page)


@pytest.fixture(autouse=True)
def expose_page_for_allure_evidence(page: Page, request: pytest.FixtureRequest):
    """安装错误镜像 + 采集诊断，并把 live page 交给 makereport hook。"""
    page.add_init_script(_ALERT_MIRROR_JS)
    diag: dict[str, list[str]] = {"console": [], "pageerror": [], "requestfailed": []}
    page.on(
        "console",
        lambda m: diag["console"].append(m.text) if m.type == "error" else None,
    )
    page.on("pageerror", lambda e: diag["pageerror"].append(str(e)))
    page.on(
        "requestfailed",
        lambda r: diag["requestfailed"].append(f"{r.url} :: {r.failure}"),
    )
    request.node.qa_page = page
    request.node.qa_diagnostics = diag
    yield


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    """成功和失败都挂证据 —— 失败时截图与诊断才是排查的命根子。"""
    outcome = yield
    report = outcome.get_result()
    if report.when != "call":
        return

    page = getattr(item, "qa_page", None)
    if page is None:
        return

    if report.passed:
        _capture(page, "用例结束时的最终状态")
    elif report.failed:
        allure.attach(
            str(report.longrepr),
            name="失败详情",
            attachment_type=allure.attachment_type.TEXT,
        )
        _attach_diagnostics(page, getattr(item, "qa_diagnostics", {}))
        _capture(page, "失败瞬间的页面状态（错误可见）")
