"""视觉完整性 UI 检查：确定性探针 + 反向注入自验收。

前 1 条检查真实页面；后 5 条**故意注入已知的坏状态**，断言探针必须报出
对应异常码。这是自我验收：如果探针永远返回「一切正常」，这些用例会红。

证据同时挂到 Allure（截图 + 结构化 JSON），并汇总成
``qa/artifacts/visual-integrity.json`` 供 HTML 报告的「视觉完整性」Tab 消费。
"""

from __future__ import annotations

import json
from pathlib import Path

import allure
import pytest
from playwright.sync_api import Page

from test_food_randomizer_ui import ui_page  # noqa: F401 - pytest 复用登录态 fixture
from visual_integrity import VisualReport, inject, probe, write_json

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = PROJECT_ROOT / "qa" / "artifacts"
SHOT_DIR = ARTIFACTS / "visual-integrity"
OUTPUT_JSON = ARTIFACTS / "visual-integrity.json"

_REPORTS: list[VisualReport] = []
_EXPECTED_CODES: dict[str, str] = {}


@pytest.fixture(scope="module", autouse=True)
def _flush_visual_json():
    _REPORTS.clear()
    _EXPECTED_CODES.clear()
    yield
    if _REPORTS:
        write_json(_REPORTS, OUTPUT_JSON)


def _run_probe(
    page: Page,
    request,
    scenario: str,
    *,
    expected: str | None = None,
    include_diagnostics: bool = False,
) -> VisualReport:
    # 反向注入场景必然会制造 404 / console error（例如注入坏图），那是注入的
    # 预期副作用，不是页面缺陷。诊断信号只在「正常页面」场景计入，避免噪声
    # 掩盖真正要验收的几何/像素结论。
    diag = (getattr(request.node, "qa_diagnostics", {}) or {}) if include_diagnostics else {}
    shot = SHOT_DIR / f"{scenario}.png"
    report = probe(page, diag, screenshot_path=shot)

    # 结构化结果进 Allure，报告里可逐条展开
    allure.attach(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
        name=f"视觉完整性 · {scenario}",
        attachment_type=allure.attachment_type.JSON,
    )
    try:
        allure.attach.file(
            str(shot),
            name=f"视觉证据 · {scenario}",
            attachment_type=allure.attachment_type.PNG,
        )
    except Exception:
        pass

    summary = "；".join(f"[{f.severity}] {f.code} {f.title}" for f in report.findings)
    allure.attach(
        f"场景: {scenario}\nURL: {report.url}\n像素: {report.pixel}\n"
        f"发现 {len(report.findings)} 项（critical {len(report.critical)}）\n{summary}",
        name=f"视觉检查结论 · {scenario}",
        attachment_type=allure.attachment_type.TEXT,
    )

    _REPORTS.append(report)
    if expected:
        _EXPECTED_CODES[scenario] = expected
    return report


@pytest.mark.ui
@pytest.mark.smoke
def test_视觉完整性_正常页面无致命异常(ui_page: Page, request):
    """真实页面：白屏/黑屏、重叠、溢出、破图、JS 异常都不应出现。

    几何类的 warning（间距/尺寸微差）允许存在，但会写进报告供人工看。
    """
    report = _run_probe(ui_page, request, "normal-page", include_diagnostics=True)
    criticals = [f for f in report.findings if f.severity == "critical"]
    assert not criticals, "检测到致命视觉异常：\n" + "\n".join(f"- {f.code} {f.title}: {f.detail}" for f in criticals)
    assert report.snapshot.get("bodyTextLength", 0) > 100, "页面可见内容过少"


@pytest.mark.ui
def test_视觉完整性_反向注入白屏能被抓到(ui_page: Page, request):
    """把 body 清空成纯白，探针必须报 BLANK_SCREEN。"""
    try:
        inject(ui_page, "blank")
        report = _run_probe(ui_page, request, "injected-blank", expected="BLANK_SCREEN")
        codes = {f.code for f in report.findings}
        assert "BLANK_SCREEN" in codes, f"未抓到白屏，实际: {codes}"
    finally:
        ui_page.reload(wait_until="domcontentloaded")


@pytest.mark.ui
def test_视觉完整性_反向注入黑屏能被抓到(ui_page: Page, request):
    """把 body 清空成纯黑，探针必须报 BLANK_SCREEN（黑屏）。"""
    try:
        inject(ui_page, "black")
        report = _run_probe(ui_page, request, "injected-black", expected="BLANK_SCREEN")
        blank = next((f for f in report.findings if f.code == "BLANK_SCREEN"), None)
        assert blank is not None, "未抓到黑屏"
        assert "黑屏" in blank.title, f"未识别为黑屏: {blank.title}"
    finally:
        ui_page.reload(wait_until="domcontentloaded")


@pytest.mark.ui
def test_视觉完整性_反向注入坐标不齐能被抓到(ui_page: Page, request):
    """打乱菜系卡片位置与宽度，探针必须报几何类异常。

    这正是「坐标不齐」——VLM 判断模糊、但确定性几何可以精确抓到的问题。
    """
    try:
        inject(ui_page, "misalign")
        report = _run_probe(ui_page, request, "injected-misalign")
        codes = {f.code for f in report.findings}
        geo = {
            "GROUP_SIZE_INCONSISTENT",
            "ROW_TOP_MISALIGNED",
            "GROUP_GAP_UNEVEN",
            "ELEMENT_OVERLAP",
            "ELEMENT_OUT_OF_BOUNDS",
        }
        assert codes & geo, f"未抓到坐标不齐，实际: {codes}"
    finally:
        ui_page.reload(wait_until="domcontentloaded")


@pytest.mark.ui
def test_视觉完整性_反向注入横向溢出能被抓到(ui_page: Page, request):
    try:
        inject(ui_page, "overflow")
        report = _run_probe(ui_page, request, "injected-overflow")
        codes = {f.code for f in report.findings}
        assert "HORIZONTAL_OVERFLOW" in codes, f"未抓到横向溢出，实际: {codes}"
    finally:
        ui_page.reload(wait_until="domcontentloaded")


@pytest.mark.ui
def test_视觉完整性_反向注入破图能被抓到(ui_page: Page, request):
    try:
        inject(ui_page, "broken_image")
        report = _run_probe(ui_page, request, "injected-broken-image")
        codes = {f.code for f in report.findings}
        assert "BROKEN_IMAGE" in codes, f"未抓到破图，实际: {codes}"
    finally:
        ui_page.reload(wait_until="domcontentloaded")
