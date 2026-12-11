"""把 ci-gate.json / traceability.json 渲染成 GitHub Step Summary 的 Markdown。

    python render_ci_summary.py --out qa/artifacts/page-test/<name> [--summary-file "$GITHUB_STEP_SUMMARY"]

只读落盘产物，不重新判定门禁；结论以 ci-gate.json 的 ok 字段为准。
缺少产物时明确写「未产出」，不把缺失渲染成通过。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _read(path: Path):
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def render(directory: Path) -> str:
    gate = _read(directory / "ci-gate.json")
    lines = ["## 页面契约门禁（第 1-3 步，机器判据）", ""]
    if gate is None:
        lines += [
            "**未产出 `ci-gate.json`**：链路没有跑到门禁结论，本批不构成通过。",
            f"产物目录：`{directory}`",
        ]
        return "\n".join(lines) + "\n"

    lines.append(f"- 结论：**{'放行' if gate.get('ok') else '阻断'}**")
    step_text = ",".join(str(s) for s in (gate.get("steps") or [])) or "未记录"
    lines.append(
        f"- 目标：`{gate.get('base_url')}`　页面：`{gate.get('page')}`　步骤：`{step_text}`"
    )
    lines.append("")
    lines.append("| 判据 | 结果 | 明细 |")
    lines.append("| --- | --- | --- |")
    for check in gate.get("checks") or []:
        lines.append(
            f"| {check.get('check')} | {'PASS' if check.get('ok') else 'FAIL'} | "
            f"{str(check.get('detail', '')).replace('|', '/')} |"
        )

    trace = _read(directory / "traceability.json")
    if trace:
        s = trace.get("summary") or {}
        lines += [
            "",
            f"AC 覆盖：本页 {s.get('ac_in_page')} 条 / 已覆盖 {s.get('covered')} / "
            f"待执行 {s.get('pending_execution')} / 未关联 {s.get('uncovered')} / "
            f"孤儿契约 {s.get('orphan_contracts')} / 覆盖率 {s.get('coverage_pct')}%",
        ]
        gaps = (s.get("uncovered_ids") or []) + (s.get("weak_only_ids") or [])
        gaps += (s.get("partial_ids") or []) + (s.get("orphan_contract_ids") or [])
        if gaps:
            shown = ", ".join(gaps[:20]) + (" ..." if len(gaps) > 20 else "")
            lines.append(f"缺口 {len(gaps)} 项：{shown}")
            lines.append("缺口放行依据：`qa/waivers/<page>.txt`（随 PR review）。")

    approvals = _read(directory / "step-approvals.json") or {}
    steps = approvals.get("steps") or {}
    if steps:
        lines += ["", "验收留痕："]
        for key in sorted(steps, key=lambda k: int(k)):
            entry = steps[key]
            lines.append(
                f"- 第 {key} 步 · {entry.get('label')} · "
                f"`{entry.get('approver')}` · source={entry.get('source') or 'human'}"
            )

    lines += [
        "",
        "> 本门禁只覆盖 inventory / 契约 / API 探测。UI 与 Midscene 语义层属人工批次，",
        "> 未在本批执行，不得据此宣称整链通过。",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="", help="page-test 产物目录")
    parser.add_argument("--page", default="", help="页面路径；给了就按 slug 推导产物目录")
    parser.add_argument("--summary-file", default="", help="追加写入该文件（CI 用 GITHUB_STEP_SUMMARY）")
    args = parser.parse_args()

    if args.out:
        directory = Path(args.out)
    elif args.page:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from common import ARTIFACTS, slugify

        directory = ARTIFACTS / slugify(args.page)
    else:
        print("[summary] 必须给 --out 或 --page", file=sys.stderr)
        return 2

    if not directory.is_dir():
        # 摘要是留痕，不是门禁：目录没产出也要写出「未产出」，但不能因此让 job 再红一次。
        text = render(directory)
        if args.summary_file:
            with open(args.summary_file, "a", encoding="utf-8") as fh:
                fh.write(text)
        else:
            sys.stdout.write(text)
        print(f"[summary] 产物目录不存在：{directory}（已按未产出记录）", file=sys.stderr)
        return 0
    text = render(directory)
    if args.summary_file:
        with open(args.summary_file, "a", encoding="utf-8") as fh:
            fh.write(text)
        print(f"[summary] 已写入 {args.summary_file}")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
