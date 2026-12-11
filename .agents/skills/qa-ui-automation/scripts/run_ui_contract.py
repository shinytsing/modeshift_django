"""ui-test 工具模块执行器：契约驱动的 UI 验收（薄壳）。

执行逻辑在 `.agents/qa-tools/qa_engine/executors/ui.py`，与 pytest 套件
（qa/contract/test_contract_ui.py）共用同一份实现：一次真实渲染 → 六类确定性检查。
本文件只负责开浏览器、调引擎、写 ui-results.json。

主容器优先读 `assets/profiles/<slug>.yaml`：契约自动发现常选中背景层，
拿它判断「是否白屏」等于没判。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
_TOOLS = ROOT / ".agents" / "qa-tools"
sys.path.insert(0, str(_TOOLS / "page-test-orchestrator" / "scripts"))
sys.path.insert(0, str(_TOOLS))

from common import (  # noqa: E402
    BASE_URL,
    cookie_for,
    login,
    now,
    out_dir,
    slugify,
    write_json,
)
from qa_engine import loader  # noqa: E402
from qa_engine.executors import ui as ui_exec  # noqa: E402
from qa_engine.models import VERDICT_FAIL  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True)
    parser.add_argument("--name", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    slug = args.name or slugify(args.page)
    directory = out_dir(slug, args.out or None)
    shots = directory / "shots"
    shots.mkdir(parents=True, exist_ok=True)

    cases = loader.load_ui_cases(directory)
    entries = [c.entry for c in cases]
    profile, profile_source = ui_exec.build_profile(
        slug, args.page, loader.load_main_selector(directory)
    )

    sessionid, _ = login()
    diagnostics: dict[str, list[str]] = {"console": [], "pageerror": [], "requestfailed": []}
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        context.add_cookies([cookie_for(BASE_URL, sessionid)])
        page = context.new_page()
        page.on(
            "console",
            lambda m: diagnostics["console"].append(m.text) if m.type == "error" else None,
        )
        page.on("pageerror", lambda e: diagnostics["pageerror"].append(str(e)))
        page.on(
            "requestfailed",
            lambda r: diagnostics["requestfailed"].append(f"{r.url} {r.failure}"),
        )
        state = ui_exec.ProbeState.run(
            page=page,
            context=context,
            base_url=BASE_URL,
            page_path=args.page,
            entries=entries,
            shots=shots,
            profile=profile,
            profile_source=profile_source,
            diagnostics=diagnostics,
        )
        browser.close()

    results = [state.evaluate(entry) for entry in entries]
    summary = {
        "total": len(results),
        "passed": sum(1 for c in results if c["verdict"] == "PASS"),
        "warned": sum(1 for c in results if c["verdict"] == "WARN"),
        "failed": sum(1 for c in results if c["verdict"] == VERDICT_FAIL),
        "invalid_skipped": 0,
    }
    doc = {
        "engine": "contract-probe + deterministic-playwright",
        "generated_at": now(),
        "page": args.page,
        "scope": "本地 Chrome 1440x1000 真实渲染；VLM 未参与",
        "profile_source": profile_source,
        "cases": results,
        "probe_findings": state.probe_findings,
        "snapshot": {
            "discoveredGroupCount": (state.probe_doc.get("snapshot") or {}).get(
                "discoveredGroupCount"
            ),
            "clippedText": state.clipped,
        },
        "selector_checks": state.selector_checks,
        "title_clipping_check": state.title_clipping,
        "layout_stability": {
            "stable": state.layout_stable,
            "signature": state.layout_signature,
            "samples": state.layout_samples,
            "rule": "标题类元素宽度连续 3 次不变（间隔 250ms，最多 14 次）才截图",
        },
        "interaction": state.interaction,
        "screenshot": state.probe_doc.get("screenshot") or "",
        "summary": summary,
    }
    write_json(directory / "ui-results.json", doc)

    print(f"[ui-test] 派生并执行 {summary['total']} 条 UI 契约用例（profile={profile_source}）")
    print(
        f"[ui-test] PASS {summary['passed']} / WARN {summary['warned']} / FAIL {summary['failed']}"
    )
    for case in results:
        if case["verdict"] != "PASS":
            print(f"[ui-test]   {case['verdict']} {case['name']} -> {case['detail']}")
    print(f"[ui-test] 终态截图 {doc['screenshot']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
