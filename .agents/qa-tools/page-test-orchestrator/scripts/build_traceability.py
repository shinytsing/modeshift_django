"""需求可追溯与测试完整性：生成 AC ↔ 契约 ↔ 用例 ↔ 代码行 ↔ 结果 的追溯矩阵。

    PYTHONPATH= .venv311/bin/python build_traceability.py --page /tools/food_randomizer/ --out <产物目录>
    PYTHONPATH= .venv311/bin/python build_traceability.py --page /tools/food_randomizer/ --out <产物目录> --final

规则全部确定性，不调模型。关联优先级与 render_report.py 的 AC 匹配保持一致：
精确 AC 编号 → request.path 命中契约 → 页面级弱关联（单独标注，不冒充 AC 专属覆盖）。

pre_execution 输出 traceability.json，用于 step 2 的 AC 覆盖率闸门；
post_execution 输出 traceability-final.json，用真实执行结果回填 case_ids。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
SPEC_DIR = ROOT / "test-agent" / "spec" / "cases"

# 只有这些 verdict 算「需求被可执行用例覆盖」。
COVERED = "covered"
UNCERTAIN_VERDICTS = ("uncovered", "weak_only", "partial")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_yaml(path: Path):
    if not path.is_file():
        return None
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def read_json(path: Path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def load_specs() -> list[dict]:
    cases = []
    for f in sorted(SPEC_DIR.glob("*.yaml")):
        doc = yaml.safe_load(f.read_text(encoding="utf-8")) or []
        for c in doc:
            c["_file"] = f.name
            c["_sha256"] = sha256(f)
            cases.append(c)
    return cases


def in_scope(c: dict, page: str, contract_paths: set[str]) -> tuple[bool, str]:
    if c.get("page") == page:
        return True, "page 精确匹配当前页面"
    rp = (c.get("request") or {}).get("path")
    if rp and rp in contract_paths:
        return True, f"request.path 命中契约 {rp}"
    return False, "非本页范围（不计入本次覆盖率）"


def linked_contracts(
    ac: dict, api: list[dict], ui: list[dict], page: str
) -> tuple[list[str], list[str], list[str], list[str]]:
    """返回 (强关联 id, 强关联理由, 弱关联 id, 弱关联理由)。

    强关联：request.path 精确命中契约，或契约 source 含 AC 编号。
    弱关联：页面级 UI 主容器渲染，只说明「该页被测过」，不是 AC 专属断言。
    """
    strong: list[str] = []
    reasons: list[str] = []
    rp = (ac.get("request") or {}).get("path")
    ac_tokens = [ac.get("id", "")] + [str(x) for x in (ac.get("acceptance") or [])]
    for e in api:
        src = str(e.get("source", ""))
        if rp and e.get("path") == rp:
            strong.append(e.get("id", "?"))
            reasons.append(f"{e.get('id')}: request.path 精确命中")
        elif any(t and t in src for t in ac_tokens):
            strong.append(e.get("id", "?"))
            reasons.append(f"{e.get('id')}: source 含 AC 编号")
    weak: list[str] = []
    weak_reasons: list[str] = []
    if ac.get("type") == "ui" and ac.get("page") == page:
        main = [e.get("id") for e in ui if e.get("check") == "main_container"]
        if main:
            weak.append(main[0])
            weak_reasons.append(f"{main[0]}: 页面级弱关联（主容器渲染，非 AC 专属断言，不计入覆盖）")
    return sorted(set(strong)), reasons, sorted(set(weak)), weak_reasons


def linked_cases(strong_ids: list[str], weak_ids: list[str], api_res: dict, ui_res: dict) -> list[str]:
    found = []
    for c in api_res.get("cases") or []:
        if c.get("contract_id") in strong_ids:
            found.append(str(c.get("name") or c.get("contract_id")))
    for c in ui_res.get("cases") or []:
        name = str(c.get("name") or "")
        if any(cid in name for cid in weak_ids if cid.startswith("UI-")):
            found.append(name)
    return sorted(set(found))


def code_refs(strong_ids: list[str], api: list[dict], inventory: dict, ac: dict) -> list[str]:
    refs = []
    for e in api:
        if e.get("id") in strong_ids and e.get("source"):
            refs.append(str(e["source"]))
    paths = {e.get("path") for e in api if e.get("id") in strong_ids}
    for e in inventory.get("static", {}).get("endpoints") or []:
        if e.get("path") in paths and e.get("source"):
            refs.append(str(e["source"]))
    for v in (ac.get("code_files") or {}).values():
        refs.append(str(v))
    return sorted(set(refs))


def build(directory: Path, page: str, final: bool) -> dict:
    api_doc = read_yaml(directory / "contract-api.yaml") or {}
    ui_doc = read_yaml(directory / "contract-ui.yaml") or {}
    api, ui = api_doc.get("entries") or [], ui_doc.get("entries") or []
    contract_paths = {e.get("path") for e in api if e.get("path")}
    validation = read_json(directory / "contract-validation.json") or {}
    inventory = read_json(directory / "inventory.json") or {}
    api_res = read_json(directory / "api-results.json") or {}
    ui_res = read_json(directory / "ui-results.json") or {}
    specs = load_specs()

    matrix = []
    for ac in specs:
        ok, why = in_scope(ac, page, contract_paths)
        row = {
            "ac_id": ac.get("id"),
            "requirement": ac.get("requirement"),
            "type": ac.get("type"),
            "priority": ac.get("priority"),
            "acceptance": ac.get("acceptance") or [],
            "spec_file": ac.get("_file"),
            "spec_sha256": ac.get("_sha256"),
            "scope": "in_page" if ok else "out_of_page",
            "scope_reason": why,
            "contract_ids": [],
            "weak_contract_ids": [],
            "case_ids": [],
            "code_refs": [],
            "link_reasons": [],
            "weak_link_reasons": [],
            "verdict": "out_of_page",
        }
        if ok:
            strong, reasons, weak, weak_reasons = linked_contracts(ac, api, ui, page)
            row["contract_ids"], row["link_reasons"] = strong, reasons
            row["weak_contract_ids"], row["weak_link_reasons"] = weak, weak_reasons
            row["code_refs"] = code_refs(strong, api, inventory, ac)
            row["case_ids"] = linked_cases(strong, weak, api_res, ui_res)
            if not strong and not weak:
                row["verdict"] = "uncovered"
            elif not strong:
                row["verdict"] = "weak_only"
            elif row["case_ids"]:
                row["verdict"] = COVERED
            else:
                row["verdict"] = "partial" if final else "pending_execution"
        matrix.append(row)

    in_page = [r for r in matrix if r["scope"] == "in_page"]
    covered = [r for r in in_page if r["verdict"] == COVERED]
    pending = [r for r in in_page if r["verdict"] == "pending_execution"]
    partial = [r for r in in_page if r["verdict"] == "partial"]
    uncovered = [r for r in in_page if r["verdict"] == "uncovered"]
    weak_only = [r for r in in_page if r["verdict"] == "weak_only"]
    gaps = [r for r in in_page if r["verdict"] in UNCERTAIN_VERDICTS]
    ac_contract_ids = {cid for r in matrix for cid in r["contract_ids"]}
    orphan_contracts = sorted({e.get("id", "?") for e in api + ui} - ac_contract_ids)

    sources = {}
    for name in (
        "inventory.json",
        "contract-api.yaml",
        "contract-ui.yaml",
        "contract-validation.json",
        "api-results.json",
        "ui-results.json",
        "midscene-results.json",
        "traceability.json",
    ):
        p = directory / name
        if p.is_file():
            sources[name] = sha256(p)
    for f in sorted(SPEC_DIR.glob("*.yaml")):
        sources[f"spec/cases/{f.name}"] = sha256(f)

    return {
        "engine": "deterministic-traceability",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stage": "post_execution" if final else "pre_execution",
        "page": page,
        "spec_dir": "test-agent/spec/cases",
        "sources": sources,
        "matrix": matrix,
        "summary": {
            "ac_total": len(matrix),
            "ac_in_page": len(in_page),
            "covered": len(covered),
            "pending_execution": len(pending),
            "partial": len(partial),
            "uncovered": len(uncovered),
            "weak_only": len(weak_only),
            "orphan_contracts": len(orphan_contracts),
            "coverage_pct": round(100.0 * len(covered) / len(in_page), 1) if in_page else 0.0,
            "gap_count": len(gaps) + len(orphan_contracts),
            "uncovered_ids": [r["ac_id"] for r in uncovered],
            "weak_only_ids": [r["ac_id"] for r in weak_only],
            "partial_ids": [r["ac_id"] for r in partial],
            "gap_ac_ids": [r["ac_id"] for r in gaps],
            "orphan_contract_ids": orphan_contracts,
            "validation_valid": validation.get("summary", {}).get("valid"),
            "validation_invalid": validation.get("summary", {}).get("invalid"),
        },
        "notes": [
            "关联规则确定性，无模型参与；页面级 UI 关联单列 weak_contract_ids，不计入覆盖。",
            "pre_execution 阶段执行结果尚未产生，pending_execution 属正常，不算覆盖缺口。",
            "post_execution 仍无 case_ids 的 AC 记 partial，是真实覆盖缺口，需补用例或显式豁免。",
            "orphan_contracts 是代码反推契约中没有 AC 依据的条目，需人工确认是否补需求。",
            "spec 由代码/需求反推，非原始 PRD；本矩阵只能保证结构化 spec 之后的可追溯性。",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--final", action="store_true", help="执行结果已产生，生成最终矩阵")
    args = parser.parse_args()
    directory = Path(args.out)
    doc = build(directory, args.page, args.final)
    name = "traceability-final.json" if args.final else "traceability.json"
    target = directory / name
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    s = doc["summary"]
    print(
        f"[traceability] {name}: AC 本页 {s['ac_in_page']} / 已覆盖 {s['covered']} "
        f"/ 待执行 {s['pending_execution']} / 部分 {s['partial']} "
        f"/ 未关联 {s['uncovered']} / 仅弱关联 {s['weak_only']} "
        f"/ 孤儿契约 {s['orphan_contracts']} / 覆盖率 {s['coverage_pct']}%"
    )
    for r in doc["matrix"]:
        if r["scope"] == "in_page" and r["verdict"] in UNCERTAIN_VERDICTS:
            print(
                f"[traceability]   {r['verdict']} {r['ac_id']} " f"-> 契约 {r['contract_ids']} 弱关联 {r['weak_contract_ids']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
