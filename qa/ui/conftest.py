"""把浏览器证据挂到 Allure，成功和失败都要有。

## 改了什么、为什么

原实现有三个问题：

1. **只在 `report.passed` 时挂截图** —— 失败恰恰是最需要截图的时候，
   结果最该有证据的场景反而没有。
2. **用 PNG 全页截图** —— 一个长页面 PNG 能到 2~5MB，
   39 条用例跑几次就把 `allure-results` 撑到几百 MB，
   生成的单文件报告直接 600MB+，浏览器打不开。
3. **没有记录页面 URL 和标题** —— 光有图，不知道停在哪个页面。

现在：JPEG（quality 55）+ 成功失败都挂 + 附 URL/标题文本。
体积降到原来的 1/10 左右，证据反而更全。
"""

from __future__ import annotations

import allure
import pytest
from playwright.sync_api import Page

# JPEG 质量。55 在报告里看文字和布局足够，体积约为 PNG 的 1/8~1/12。
_JPEG_QUALITY = 55


def _capture(page: Page) -> None:
    """截当前页并附上定位信息。任何异常都不该让用例本身失败。"""
    try:
        allure.attach(
            page.screenshot(full_page=True, type="jpeg", quality=_JPEG_QUALITY),
            name="页面截图",
            attachment_type=allure.attachment_type.JPG,
        )
        allure.attach(
            f"URL: {page.url}\nTitle: {page.title()}",
            name="页面位置",
            attachment_type=allure.attachment_type.TEXT,
        )
    except Exception:  # 页面已关闭 / 浏览器崩溃时不要再抛，否则掩盖真实失败
        pass


@pytest.fixture(autouse=True)
def expose_page_for_allure_evidence(page: Page, request: pytest.FixtureRequest):
    """Keep the live Playwright page available to the test-result hook."""
    request.node.qa_page = page
    yield


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    """成功和失败都挂证据 —— 失败时截图才是排查的命根子。"""
    outcome = yield
    report = outcome.get_result()
    if report.when != "call":
        return

    page = getattr(item, "qa_page", None)
    if page is None:
        return

    if report.passed:
        _capture(page)
    elif report.failed:
        # 失败时额外记一条失败原因，方便在报告里直接看到断言消息
        allure.attach(
            str(report.longrepr),
            name="失败详情",
            attachment_type=allure.attachment_type.TEXT,
        )
        _capture(page)
