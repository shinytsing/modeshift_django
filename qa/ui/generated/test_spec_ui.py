"""spec 生成的 UI 用例

自动生成，请勿手改。改 spec/cases/REQ-001.yaml 后重新跑：
    python -m cli build

来源：spec/cases/REQ-001.yaml
生成条数：3
"""

from __future__ import annotations

import pytest


from playwright.sync_api import Page, expect


# REQ-001 ['AC-1']
@pytest.mark.parametrize("_", [None], ids=["REQ-001-01"])
def test_REQ_001_01(page: Page, base_url: str, _):
    """REQ-001-01 3D简历页展示高杰与测试开发工程师"""
    page.goto(f"{base_url}/resume-3d/", wait_until="domcontentloaded")
    page.wait_for_timeout(2000)  # 给前端渲染留时间

    expect(page.get_by_text('高杰', exact=False).first).to_be_visible(timeout=15000)
    expect(page.get_by_text('测试开发工程师', exact=False).first).to_be_visible(timeout=15000)

# REQ-001 ['AC-2']
@pytest.mark.parametrize("_", [None], ids=["REQ-001-02"])
def test_REQ_001_02(page: Page, base_url: str, _):
    """REQ-001-02 3D简历页导航栏包含四个入口"""
    page.goto(f"{base_url}/resume-3d/", wait_until="domcontentloaded")
    page.wait_for_timeout(2000)  # 给前端渲染留时间

    expect(page.get_by_text('经历', exact=False).first).to_be_visible(timeout=15000)
    expect(page.get_by_text('质量路径', exact=False).first).to_be_visible(timeout=15000)
    expect(page.get_by_text('能力栈', exact=False).first).to_be_visible(timeout=15000)
    expect(page.get_by_text('教育', exact=False).first).to_be_visible(timeout=15000)

# REQ-001 ['AC-3']
@pytest.mark.parametrize("_", [None], ids=["REQ-001-03"])
def test_REQ_001_03(page: Page, base_url: str, _):
    """REQ-001-03 3D简历页包含下载简历PDF按钮"""
    page.goto(f"{base_url}/resume-3d/", wait_until="domcontentloaded")
    page.wait_for_timeout(2000)  # 给前端渲染留时间

    expect(page.get_by_text('下载简历 PDF', exact=False).first).to_be_visible(timeout=15000)

