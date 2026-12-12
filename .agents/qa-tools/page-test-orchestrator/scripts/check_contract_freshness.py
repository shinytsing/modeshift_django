"""需求/代码变更 → 契约自动重生成的差异检测（确定性，不调模型）。

    PYTHONPATH= .venv311/bin/python check_contract_freshness.py --page <page> --out <产物目录>
    PYTHONPATH= .venv311/bin/python check_contract_freshness.py --page <page> --out <产物目录> --baseline

输入指纹：结构化需求 spec、原始需求文档、项目 urls.py、inventory 引用的模板/静态文件。
产物指纹：contract-api.yaml / contract-ui.yaml / contract-validation.json / traceability.json。

检查模式写 contract-diff.json；只要输入相对基线发生变化就判 stale 并退出 3，
即使契约字节没变也要求重跑 step 1 inventory + step 2 契约并重新人工验收。
--baseline 在 step 2 成功生成契约后调用，把当前输入固化为新基线。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
BASELINE = "inputs-fingerprint.json"
DIFF = "contract-diff.json"
OUTPUTS = (
    "contract-api.yaml",
    "contract-ui.yaml",
    "contract-validation.json",
    "traceability.json",
)
SKIP_PARTS = {".git", "node_modules", "venv", ".venv311", ".codex-venv", "__pycache__"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path.resolve())


def read_json(path: Path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def source_paths(inventory: dict) -> set[Path]:
    """从 inventory 的 source 字段（形如 templates/x.html:12）还原实际文件。"""
    out: set[Path] = set()
    blobs = []
    for group in ("static", "runtime"):
        section = inventory.get(group) or {}
        for key in ("endpoints", "requests"):
            blobs.extend(section.get(key) or [])
    for item in blobs:
        raw = str((item or {}).get("source") or "")
        if ":" not in raw:
            continue
        candidate = raw.rsplit(":", 1)[0].strip()
        if not candidate or candidate.startswith(("http://", "https://")):
            continue
        p = ROOT / candidate
        if p.is_file() and not any(part in SKIP_PARTS for part in p.parts):
            out.add(p)
    return out


def _spec_files_for_page(page: str, contract_paths: set[str]) -> tuple[list[Path], set[str]]:
    """只取与当前页面相关的 spec。

    早期把整个 `test-agent/spec` 都算输入，结果是「新增别页 REQ 也会让本页契约
    STALE」——无关页面的需求根本影响不到本页契约，这种失效是假阳性。
    相关性判据与追溯矩阵一致：`page` 精确匹配，或 `request.path` 落在本页契约内。
    """
    import yaml

    cases: list[Path] = []
    req_ids: set[str] = set()
    for f in sorted(ROOT.glob("test-agent/spec/cases/*.yaml")):
        try:
            doc = yaml.safe_load(f.read_text(encoding="utf-8")) or []
        except Exception:
            cases.append(f)  # 解析失败就保守纳入，宁可 STALE 也不要漏
            continue
        related = False
        for c in doc if isinstance(doc, list) else []:
            if not isinstance(c, dict):
                continue
            if str(c.get("page") or "") == page:
                related = True
            if (c.get("request") or {}).get("path") in contract_paths:
                related = True
            if related and c.get("requirement"):
                req_ids.add(str(c["requirement"]))
        if related:
            cases.append(f)
    md = [f for f in sorted(ROOT.glob("test-agent/spec/requirements/*.md")) if f.stem in req_ids]
    return cases + md, req_ids


def input_files(inventory: dict) -> list[Path]:
    page = str((inventory.get("page") or {}).get("url") or "")
    endpoints = (inventory.get("static") or {}).get("endpoints") or []
    contract_paths = {e.get("path") for e in endpoints if e.get("path")}
    files: set[Path] = set()
    specs, _ = _spec_files_for_page(page, contract_paths)
    files.update(specs)
    for p in ROOT.glob("**/urls.py"):
        if not any(part in SKIP_PARTS for part in p.relative_to(ROOT).parts):
            files.add(p)
    files.update(source_paths(inventory))
    return sorted(files, key=rel)


def fingerprint(directory: Path) -> dict:
    inventory = read_json(directory / "inventory.json") or {}
    inputs = {rel(p): sha256(p) for p in input_files(inventory)}
    outputs = {name: sha256(directory / name) for name in OUTPUTS if (directory / name).is_file()}
    return {
        "engine": "deterministic-input-fingerprint",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "page": (inventory.get("page") or ""),
        "inputs": inputs,
        "outputs": outputs,
        "input_count": len(inputs),
        "inventory_sources": len(source_paths(inventory)),
    }


def diff_of(before: dict, after: dict) -> dict:
    bi, bo = before.get("inputs") or {}, before.get("outputs") or {}
    ai, ao = after.get("inputs") or {}, after.get("outputs") or {}
    changed_inputs = [
        {
            "path": k,
            "before": bi.get(k),
            "after": ai.get(k),
            "kind": "added" if k not in bi else ("removed" if k not in ai else "modified"),
        }
        for k in sorted(set(bi) | set(ai))
        if bi.get(k) != ai.get(k)
    ]
    changed_outputs = [
        {"path": k, "before": bo.get(k), "after": ao.get(k)} for k in sorted(set(bo) | set(ao)) if bo.get(k) != ao.get(k)
    ]
    return {
        "engine": "deterministic-contract-diff",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "baseline_generated_at": before.get("generated_at"),
        "input_count_before": before.get("input_count"),
        "input_count_after": after.get("input_count"),
        "changed_inputs": changed_inputs,
        "changed_outputs": changed_outputs,
        "contract_unchanged": not changed_outputs,
        "stale": bool(changed_inputs),
        "reason": (
            "需求/代码输入相对基线发生变化，必须重跑 step 1 inventory + step 2 契约并重新人工验收"
            if changed_inputs
            else "输入与基线一致，契约仍新鲜"
        ),
        "action": "rebuild-contract" if changed_inputs else "none",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", default="")
    parser.add_argument("--out", required=True)
    parser.add_argument("--baseline", action="store_true", help="把当前输入指纹固化为新基线（step 2 生成契约后调用）")
    parser.add_argument(
        "--require-baseline", action="store_true", help="CI 用：没有既有基线就退出 4，禁止把首次运行当成 FRESH"
    )
    args = parser.parse_args()
    directory = Path(args.out)
    if not directory.is_dir():
        raise SystemExit(f"[freshness] 产物目录不存在：{directory}")
    current = fingerprint(directory)
    if args.page:
        current["page"] = args.page
    prior = read_json(directory / BASELINE)

    if args.require_baseline and prior is None and not args.baseline:
        print(
            f"[freshness] 缺少基线 {BASELINE}：CI 无法判断契约是否新鲜。\n"
            "  本地跑一次第 2 步生成基线，提交到 qa/baselines/<page>/ 后再进 CI。"
        )
        return 4

    if args.baseline or prior is None:
        (directory / BASELINE).write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        doc = {
            **diff_of(prior or current, current),
            "stale": False,
            "first_run": prior is None,
            "baseline_written": True,
            "reason": "已写入基线" if prior is None else "step 2 生成契约后已刷新基线",
            "action": "none",
        }
        (directory / DIFF).write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            f"[freshness] 基线已写入 {BASELINE}：{current['input_count']} 个输入文件 "
            f"（其中 inventory 引用 {current['inventory_sources']} 个），产物 {len(current['outputs'])} 个"
        )
        return 0

    doc = diff_of(prior, current)
    old = read_json(directory / DIFF) or {}
    stable_fields = ("changed_inputs", "changed_outputs", "stale", "reason", "action")
    if all(old.get(k) == doc.get(k) for k in stable_fields):
        # 结论没变就不重写：避免 generated_at 变动影响按 hash 锁定的验收记录。
        doc = old
    else:
        (directory / DIFF).write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[freshness] 输入 {doc['input_count_before']} → {doc['input_count_after']}；"
        f"变化 {len(doc['changed_inputs'])} 个，产物变化 {len(doc['changed_outputs'])} 个"
    )
    for item in doc["changed_inputs"][:20]:
        print(f"[freshness]   {item['kind']} {item['path']} " f"{str(item['before'])[:12]} → {str(item['after'])[:12]}")
    if len(doc["changed_inputs"]) > 20:
        print(f"[freshness]   ... 另 {len(doc['changed_inputs']) - 20} 个（见 {DIFF}）")
    if doc["stale"]:
        print(f"[freshness] STALE：{doc['reason']}")
        return 3
    print("[freshness] FRESH：输入与基线一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
