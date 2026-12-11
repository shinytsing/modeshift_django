"""api-test 工具模块执行器：契约驱动的 API 探测（薄壳）。

真正执行的逻辑在 `.agents/qa-tools/qa_engine/executors/api.py`，
与 pytest 套件（qa/contract/test_contract_api.py）共用同一份实现，
本文件只负责：读产物目录 → 建客户端 → 循环 → 写 api-results.json / junit-api.xml。

派生规则（契约里就有，不从代码里再猜一遍）：
  multipart 端点按 probe.fields + type_candidates 逐条派生；
  其余按 probe.mutations 逐条派生参数变异。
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
    login,
    now,
    out_dir,
    read_json,
    setup_django,
    slugify,
    write_json,
    write_junit,
)
from qa_engine import loader  # noqa: E402
from qa_engine.executors import api as api_exec  # noqa: E402
from qa_engine.models import VERDICT_DEFECT, VERDICT_FAIL  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True)
    parser.add_argument("--name", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    slug = args.name or slugify(args.page)
    directory = out_dir(slug, args.out or None)
    validation = read_json(directory / "contract-validation.json") or {}

    setup_django()
    from django.test import Client

    sessionid, _ = login()
    client = Client()
    client.cookies["sessionid"] = sessionid

    cases: list[dict] = []
    mutation_cases: list[dict] = []
    for case in loader.load_api_cases(directory):
        result = api_exec.execute(client, case)
        (mutation_cases if case.kind == "mutation" else cases).append(result)

    defects = [c for c in mutation_cases if c["verdict"] == VERDICT_DEFECT]
    dependency_findings = [
        {"case": c.get("name", ""), **c["dependency_finding"]} for c in cases if c.get("dependency_finding")
    ]
    summary = {
        "total": len(cases),
        "passed": sum(1 for c in cases if c["verdict"] == "PASS"),
        "failed": sum(1 for c in cases if c["verdict"] == VERDICT_FAIL),
        "invalid_skipped": len(validation.get("invalid_details") or []),
        "contract_valid": len({c["contract_id"] for c in cases + mutation_cases}),
        "mutation_cases": len(mutation_cases),
        "defects": len(defects),
        "silent_accepts": sum(1 for c in mutation_cases if c.get("code") == "SILENT_ACCEPT"),
    }
    doc = {
        "engine": "contract-probe + source-derived-mutations",
        "generated_at": now(),
        "page": args.page,
        "scope": "本地 Django test Client 探测（走完整 WSGI 栈，非真实网络/非生产）；变异探测在事务中强制回滚",
        "cases": cases,
        "mutation_cases": mutation_cases,
        "defects": defects,
        "dependency_findings": dependency_findings,
        "invalid_contract_ids": [e["id"] for e in (validation.get("invalid_details") or [])],
        "summary": summary,
    }
    write_json(directory / "api-results.json", doc)

    junit_rows = [
        {
            "name": c["name"],
            "status": c["verdict"] if c["verdict"] in ("PASS", "FAIL", "SKIP") else "PASS",
            "detail": c["detail"] + " | " + c["response_excerpt"][:120],
            "time": 0.0,
        }
        for c in cases
    ] + [
        {
            "name": c["name"],
            # DEFECT 映射为 FAIL 让 CI 感知；WARN 记 PASS 但 detail 保留疑点
            "status": "FAIL" if c["verdict"] in (VERDICT_DEFECT, VERDICT_FAIL) else "PASS",
            "detail": f"[{c['code']}] {c['detail']} | {c['response_excerpt'][:120]}",
            "time": 0.0,
        }
        for c in mutation_cases
    ]
    write_junit(junit_rows, directory / "junit-api.xml", suite="api-test")

    print(f"[api-test] 派生并执行 {summary['total']} 条契约用例（来自 {summary['contract_valid']} 条 VALID 契约）")
    print(f"[api-test] PASS {summary['passed']} / FAIL {summary['failed']}；INVALID 跳过 {summary['invalid_skipped']} 条")
    print(
        f"[api-test] 参数变异 {summary['mutation_cases']} 条，发现缺陷 {summary['defects']} 条 / 可疑静默接受 {summary['silent_accepts']} 条"
    )
    for case in cases:
        if case["verdict"] == VERDICT_FAIL:
            print(f"[api-test]   FAIL {case['name']} -> HTTP {case['status_code']}")
    for case in defects:
        print(f"[api-test]   DEFECT {case['code']} {case['name']} -> HTTP {case['status_code']}")
        print(f"[api-test]          修复：{case['fix'][:120]}")
    for finding in dependency_findings:
        print(f"[api-test]   依赖根因 {finding['module']}: {finding['conclusion']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
