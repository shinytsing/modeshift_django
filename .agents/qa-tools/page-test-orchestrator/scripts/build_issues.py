"""汇总「问题集合 + 修复意见」。

把分散在各工具模块 产物里的问题收敛成一份 issues.json，供报告 Tab 使用：
  - 本次源码派生参数变异发现的 DEFECT / SILENT_ACCEPT
  - 契约 INVALID（死链）、API FAIL、依赖根因
  - UI WARN / 确定性探针 findings
  - 历史登记的 BUG-Fxx（解析 qa_framework/tests/api/*defects*.py 的 strict xfail）
  - Midscene 未验证项（标 info，不计入问题数）

原则：不伪造通过、不藏问题。每条给现象 / 证据 / 根因 / 修复意见 / 来源 / 状态。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_TOOLS / "page-test-orchestrator" / "scripts"))
from common import ROOT, now, out_dir, read_json, slugify, write_json  # noqa: E402

_SEV_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}
_SEV_LABEL = {"high": "高", "medium": "中", "low": "低", "info": "信息"}


def load_history_defects() -> list[dict]:
    """解析历史 strict xfail 登记，保留原始 reason 与 docstring 证据链。"""
    folder = ROOT / "qa_framework" / "tests" / "api"
    result: list[dict] = []
    for path in sorted(folder.glob("*defects*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        matches = list(
            re.finditer(r"""reason=["'](BUG-[A-Z0-9-]+):\s*([^"']+)["']""", text)
        )
        for i, match in enumerate(matches):
            chunk = text[match.end() : matches[i + 1].start() if i + 1 < len(matches) else len(text)]
            fn = re.search(r"def\s+(\w+)\s*\(", chunk)
            doc = re.search(r'"""([\s\S]*?)"""', chunk)
            doc_text = " ".join((doc.group(1) if doc else "").split())[:600]
            line_hint = ""
            loc = re.search(r"([\w/]+\.py)[:：](\d+)", doc_text)
            if loc:
                line_hint = f"{loc.group(1)}:{loc.group(2)}"
            else:
                loc2 = re.search(r"(\d+)\s*行", doc_text)
                if loc2:
                    line_hint = f"{path.relative_to(ROOT)}（{loc2.group(0)}）"
            result.append(
                {
                    "bug_id": match.group(1),
                    "title": match.group(2).strip(),
                    "test": fn.group(1) if fn else "",
                    "doc": doc_text,
                    "source": str(path.relative_to(ROOT)),
                    "line_hint": line_hint,
                }
            )
    return result


def _issue(
    iid: str,
    category: str,
    severity: str,
    title: str,
    evidence: str,
    root_cause: str,
    fix: str,
    status: str,
    source: str,
    how_found: str,
) -> dict:
    return {
        "id": iid,
        "category": category,
        "severity": severity,
        "severity_label": _SEV_LABEL[severity],
        "title": title,
        "evidence": evidence,
        "root_cause": root_cause,
        "fix": fix,
        "status": status,
        "source": source,
        "how_found": how_found,
    }


def aggregate_defects(api: dict) -> tuple[list[dict], list[dict]]:
    """同一 (path, param, code) 的多次变异合并，保留触发次数与代表证据。"""
    groups: dict[tuple, dict] = {}
    for case in api.get("mutation_cases", []):
        if case["verdict"] != "DEFECT":
            continue
        key = (case["path"], case["param"], case["code"])
        rec = groups.setdefault(
            key, {"case": case, "count": 0, "mutations": [], "leaks": set()}
        )
        rec["count"] += 1
        rec["mutations"].append(f"{case['mutation_id']}({case['kind']}={case['value']!r})")
        rec["leaks"].update(case.get("leak_markers") or [])

    issues: list[dict] = []
    for n, ((path, param, code), rec) in enumerate(sorted(groups.items()), 1):
        case = rec["case"]
        leaks = sorted(rec["leaks"])
        evidence = (
            f"HTTP {case['status_code']} · {case['detail']}；"
            f"响应片段 {case['response_excerpt'][:180]}"
        )
        root = f"{case['source']}（参数 `{param}` 的读取/使用点）"
        if leaks:
            root += "；响应泄露：" + ", ".join(leaks[:4])
        issues.append(
            _issue(
                f"ISS-{n:02d}",
                "参数校验 / 异常泄露",
                "high",
                f"{path} 的 `{param}` 非法取值触发 {code}（{rec['count']} 次变异）",
                evidence,
                root,
                case["fix"],
                "待修复",
                case["source"],
                f"源码派生参数变异 (R7/R8)：{', '.join(rec['mutations'][:4])}",
            )
        )
    return issues, groups


def aggregate_silent(api: dict, start: int) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for case in api.get("mutation_cases", []):
        if case.get("code") != "SILENT_ACCEPT":
            continue
        groups.setdefault((case["path"], case["param"]), []).append(case)
    issues = []
    for n, ((path, param), cases) in enumerate(sorted(groups.items()), start):
        c = cases[0]
        issues.append(
            _issue(
                f"ISS-{n:02d}",
                "观察项：非法参数被接受",
                "low",
                f"{path} 对 `{param}` 的非法取值返回 2xx（{len(cases)} 次）",
                f"HTTP {c['status_code']} · {c['detail']}；响应片段 {c['response_excerpt'][:160]}",
                f"{c['source']}（参数读取点）；实现可能忽略该参数或做了静默回退",
                c["fix"] or "补充参数存在性/枚举校验，明确 4xx，避免静默回退到默认或最近记录",
                "待评估",
                c["source"],
                "源码派生参数变异 (R7)：2xx 且非边界变异",
            )
        )
    return issues


def build(directory: Path, page: str) -> dict:
    api = read_json(directory / "api-results.json")
    ui = read_json(directory / "ui-results.json")
    validation = read_json(directory / "contract-validation.json")
    midscene = read_json(directory / "midscene-results.json")
    history = load_history_defects()

    issues, defect_groups = aggregate_defects(api)
    issues += aggregate_silent(api, len(issues) + 1)

    def add(*args, **kwargs):
        issues.append(_issue(f"ISS-{len(issues) + 1:02d}", *args, **kwargs))

    # 契约 INVALID（死链 / 依据不成立）
    for item in validation.get("invalid_details", []):
        add(
            "契约依据不成立",
            "medium",
            f"{item['target']} → {item['reason']}",
            item["evidence"],
            f"{item['source']} 仍引用已下线的后端能力（apps/content 已删除，urlconf 无挂载）",
            "删除前端 fetch 调用并给可见降级提示，或恢复对应 endpoint 与路由挂载；"
            "注意：只加 early-return 而保留 fetch 字面量仍会被静态扫描判定为死链。",
            "待修复" if item["reason"] == "DEAD_ENDPOINT" else "待评估",
            item["source"],
            "契约自检闸门：django.urls.resolve() 无法解析 (R1)",
        )

    # API FAIL 与依赖根因
    for case in api.get("cases", []):
        if case["verdict"] != "FAIL":
            continue
        add(
            "契约不满足",
            "high",
            f"{case['name']} → HTTP {case['status_code']}",
            case["response_excerpt"][:300],
            case.get("root_cause") or "端点返回 5xx/404，需查服务端栈与依赖",
            case.get("fix")
            or "检查该端点的动态 import 与依赖声明（pyproject / requirements / 部署镜像 / 当前 venv），"
            "补全后重建镜像；或把 ImportError 降级为明确的 4xx/503 业务错误。",
            "待修复",
            case["source"],
            "api-test 契约探测 (R1/R2)",
        )
    for finding in api.get("dependency_findings", []):
        add(
            "依赖可用性",
            "high",
            f"{finding['module']}：{finding['conclusion']}",
            finding.get("evidence", "")[:300],
            f"pyproject 声明={finding['declared_in_pyproject']}；当前 venv 已装={finding['installed_in_current_venv']}",
            "把依赖补进部署实际使用的清单（本项目是 requirements.txt，镜像不读 pyproject.toml），"
            "重建镜像并复跑；同时核对 import 名与分发包名不一致的情况（如 PyMuPDF ↔ fitz）。",
            "待修复",
            "pyproject.toml / requirements.txt / 当前 venv",
            "api-test 5xx 根因追踪 (R2)",
        )

    # UI 探针 findings 与 WARN 用例
    for finding in ui.get("probe_findings", []):
        add(
            "UI 视觉完整性",
            "medium" if finding.get("severity") == "critical" else "low",
            f"{finding['code']} · {finding['title']}",
            finding.get("detail", "")[:300],
            "确定性 DOM 几何 / 像素统计探针发现的可见异常",
            "按证据定位到具体选择器与样式规则，修正布局或容器尺寸；"
            "若是动画中间态，先在截图前等布局稳定再判定，避免误报。",
            "待修复" if finding.get("severity") == "critical" else "待评估",
            "qa/ui/visual_integrity.py / probe.py",
            "ui-test 终态探针 (R3/R4/R6)",
        )
    for case in ui.get("cases", []):
        if case["verdict"] != "WARN":
            continue
        add(
            "UI 契约偏差",
            "low",
            case["name"],
            case.get("evidence", case.get("detail", ""))[:300],
            "契约期望与终态实测不一致",
            "复核是页面真实问题还是布局/字体加载的中间态；必要时调整选择器或等待条件。",
            "待评估",
            case.get("source", ""),
            "ui-test 契约执行",
        )

    inter = ui.get("interaction") or {}
    if inter and inter.get("verdict") != "PASS":
        evidence = (
            f"endpoint={inter['endpoint']} trigger={inter['trigger_selector']} "
            f"clicked={inter['clicked']}；原生 alert={inter['dialogs']}；"
            f"DOM 可见错误={inter['visible_errors'][:3]}；"
            f"证据截图 {inter.get('screenshot', '')}"
        )
        if inter["verdict"] == "FAIL":
            add(
                "UI 错误可见性",
                "high",
                "网络异常后错误只在原生 alert()，DOM 无可见提示",
                evidence,
                "页面 catch 分支用 alert() 呈现错误；原生 alert 不属于 DOM，截图永远拍不到（R5）",
                "把错误呈现改为 DOM 内可见横幅/文案（可直接参考 qa/ui/conftest.py 的 "
                "_ALERT_MIRROR_JS 镜像方案：包 window.alert，保留原生弹窗同时注入全宽红色横幅），"
                "并保留重试入口；之后终态截图才具备取证能力。",
                "待修复",
                "templates 内 catch 分支 / qa/ui/conftest.py",
                "ui-test 网络异常分支（page.route abort + 等动画结束，R5/R6）",
            )
        else:
            add(
                "UI 交互分支未执行",
                "low",
                f"交互分支未能真正触发（{inter['detail']}）",
                evidence,
                "触发按钮需前置状态（例如先选择文件/筛选项）或选择器启发式未命中",
                "补齐前置操作后复验该分支；或调整触发选择器，避免把「未执行」误记为通过。",
                "待评估",
                "contract-ui.yaml UI-06 / derive_interaction",
                "ui-test 交互探针（如实标未执行，不伪造通过）",
            )

    # 历史登记缺陷：与本次变异发现关联，如实标注复现状态
    reproduced_bugs: set[str] = set()
    scope = page.strip("/").split("/")[-1]
    for bug in history:
        blob = (bug["doc"] + " " + bug["title"] + " " + bug["source"]).lower()
        in_scope = scope in blob
        hit = None
        for (path, param, _), rec in defect_groups.items():
            if param.lower() in bug["title"].lower() or param.lower() in bug["doc"].lower():
                hit = rec["case"]
                break
        if hit is None and "泄露" in bug["title"]:
            leaked = next(
                (g["case"] for g in defect_groups.values() if g["case"].get("leak_markers")),
                None,
            )
            if leaked:
                hit = leaked
        status = "本次已复现" if hit else "本次未复现（需人工复核）"
        if hit:
            reproduced_bugs.add(bug["bug_id"])
        if not in_scope:
            add(
                "历史登记缺陷（非本页范围）",
                "info",
                f"{bug['bug_id']}: {bug['title']}",
                bug["doc"][:400] or f"{bug['source']} · {bug['test']}",
                f"{bug['source']} 登记；当前页 {page} 的契约与同族端点未覆盖该缺陷",
                "如需复验，用 --page 指定该端点所属页面重跑；修好后 strict xfail 会 XPASS 变红，届时删除标记。",
                "非本页范围",
                f"{bug['source']} · {bug['test']}",
                "全局 xfail 登记展示，本页不做复现结论",
            )
            continue
        add(
            "历史登记缺陷",
            "high" if hit else "medium",
            f"{bug['bug_id']}: {bug['title']}",
            bug["doc"][:400] or f"{bug['source']} · {bug['test']}",
            bug["line_hint"] or bug["source"] + "（docstring 中已定位源码行）",
            (
                f"按本次变异证据在 {hit['source']} 修复："
                + hit["fix"]
                if hit
                else "按登记用例的期望行为修复；修好后 strict xfail 会 XPASS 变红，届时删除 xfail 标记。"
            ),
            status,
            f"{bug['source']} · {bug['test']}",
            "qa_framework/tests/api/*defects*.py strict xfail 登记 + 本次变异关联",
        )

    # Midscene 未验证（信息项，不计问题数）
    if midscene.get("status") == "skipped":
        add(
            "待验证",
            "info",
            "Midscene VLM 自愈闭环未验证",
            midscene.get("note", "缺可用 VLM，status=skipped"),
            "Gemini 400 地域限制 / DeepSeek 402 余额 / Ollama 纯文本 / 平台 VLM 401",
            "配置国内可用 VLM 或自托管 UI-TARS 后，用 run_self_healing.mjs 实跑并核对留痕判定。",
            "未验证",
            ".agents/skills/qa-ui-automation/scripts/run_self_healing.mjs",
            "midscene-test VLM 未验证口径",
        )

    issues.sort(key=lambda x: (_SEV_ORDER[x["severity"]], x["id"]))
    fixable = [x for x in issues if x["status"] in ("待修复", "本次已复现")]
    return {
        "generated_at": now(),
        "page": page,
        "summary": {
            "total": len(issues),
            "high": sum(1 for x in issues if x["severity"] == "high"),
            "medium": sum(1 for x in issues if x["severity"] == "medium"),
            "low": sum(1 for x in issues if x["severity"] == "low"),
            "info": sum(1 for x in issues if x["severity"] == "info"),
            "with_fix": sum(1 for x in issues if x["fix"]),
            "reproduced_history": len(reproduced_bugs),
            "history_total": len(history),
            "defect_groups": len(defect_groups),
            "mutation_cases": len(api.get("mutation_cases", [])),
        },
        "issues": issues,
        "note": "问题集合按严重度排序；每条的修复意见由源码位置 + 决策规则生成，非人工润色。"
        "「本次已复现」指历史登记缺陷被本轮源码派生变异再次触发，不代表已修复。",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True)
    parser.add_argument("--name", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    directory = out_dir(args.name or slugify(args.page), args.out or None)
    doc = build(directory, args.page)
    write_json(directory / "issues.json", doc)
    s = doc["summary"]
    print(
        f"[issues] 汇总 {s['total']} 条（高 {s['high']} / 中 {s['medium']} / 低 {s['low']} / 信息 {s['info']}）"
    )
    print(
        f"[issues] 缺陷聚合 {s['defect_groups']} 组 / 变异 {s['mutation_cases']} 条；"
        f"历史登记 {s['history_total']} 条中本次复现 {s['reproduced_history']} 条；"
        f"带修复意见 {s['with_fix']} 条"
    )
    for item in doc["issues"][:6]:
        print(f"[issues]   {item['severity_label']} {item['id']} {item['title'][:80]} -> {item['status']}")
    print(f"[issues] -> {directory / 'issues.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
