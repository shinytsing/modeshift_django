"""把 Midscene 的 AI 执行结果转成 pytest 门禁用例。

## 为什么放在 ai_gate/ 而不是 ui/

`ui/conftest.py` 里有个 autouse fixture，会给**每个** ui 用例启动浏览器。
但这个门禁用例只读 JSON、不操作浏览器——放进 ui/ 会白白启动浏览器，
既拖慢速度，又会在浏览器起不来时让门禁假红。

独立目录 = 不继承那套 Playwright fixture。

## 为什么要这一层

Midscene 自己会出报告，但那份报告是「给人看的」，不是「给 CI 卡门禁的」：
它不参与 `pytest` 退出码，也不能和已有用例一起统计。

所以这里把 `midscene-results.json` 里的每条结果投影成一条 pytest 用例：

- AI 判定通过 → 用例通过
- AI 判定失败 → 用例失败，并把**失败的断言原文**与截图一起挂到 Allure 上

## 结果文件不存在时怎么办

`pytest.skip` 而不是 fail。因为这份文件来自「AI 执行」这一可选环节，
在没配模型额度、或本地不想跑 AI 的机器上，不该让整个门禁变红。
但报告里会明确显示为 skipped，不会假装通过。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

RESULTS = Path(__file__).resolve().parents[1] / "midscene" / "results" / "midscene-results.json"


def _load_results() -> dict:
    if not RESULTS.exists():
        pytest.skip(
            f"没有 AI 执行结果，先跑：cd qa/midscene && node run_cases.mjs"
            f"（找不到 {RESULTS}）",
            allow_module_level=True,
        )
    return json.loads(RESULTS.read_text(encoding="utf-8"))


_DATA = _load_results()
_CASES = _DATA.get("results", [])


def _allure():
    try:
        import allure

        return allure
    except ImportError:  # allure 不是硬依赖，没装就不挂附件
        return None


def pytest_generate_tests(metafunc):
    """按结果文件动态生成参数。用例数由 YAML 决定，不写死。"""
    if "ai_case" in metafunc.fixturenames:
        metafunc.parametrize(
            "ai_case",
            _CASES,
            ids=[c.get("id", f"case{i}") for i, c in enumerate(_CASES)],
        )


@pytest.mark.ui
@pytest.mark.ai_generated
def test_midscene_case(ai_case: dict) -> None:
    """单条 AI 用例的判定结果。"""
    allure = _allure()
    if allure:
        allure.dynamic.title(f"{ai_case.get('id')} {ai_case.get('title', '')}")
        allure.dynamic.description(
            f"页面：`/{ai_case.get('page') or ''}`\n\n"
            f"需登录：{ai_case.get('needs_auth')}\n\n"
            f"耗时：{ai_case.get('duration_ms')} ms"
        )
        allure.dynamic.label("layer", "ui")
        allure.dynamic.label("framework", "Midscene")

    # 失败时先把证据挂上去，再断言；否则 pytest 抛错后就没有机会挂了
    if not ai_case.get("passed"):
        failed_assertion = ai_case.get("failed_assertion") or "（未记录到具体断言）"
        error = ai_case.get("error") or "AI 判定失败"

        if allure:
            allure.attach(
                f"失败断言：{failed_assertion}\n错误：{error}",
                name="失败详情",
                attachment_type=allure.attachment_type.TEXT,
            )
            shot = ai_case.get("screenshot")
            if shot:
                shot_path = RESULTS.parent / shot
                if shot_path.exists():
                    allure.attach.file(
                        str(shot_path),
                        name="失败截图",
                        attachment_type=allure.attachment_type.JPG,
                    )

        pytest.fail(
            f"AI 断言未通过：{failed_assertion}\n{error}",
            pytrace=False,
        )
