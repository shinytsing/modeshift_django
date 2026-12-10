"""把整条链路的产物汇总成一张可追溯的报告。

## 为什么不能只丢一份 Allure

Allure 回答的是「哪条用例过了」。但领导/评审真正会问的是另外几个问题：

- 这个需求写了哪几条验收标准？每条被哪几条用例覆盖？
- 哪条验收标准压根没有用例？—— 这是覆盖率盲区，Allure 里看不出来
- 某条用例挂了，是 API 还是 UI 挂的？对应哪条 AC？

所以这里把三样东西拼在一起：需求（spec/requirements）→ 用例（spec/cases）
→ 执行结果（allure-results / junit.xml），生成一张「需求 → 用例 → 结果」的追溯表。

## 为什么执行结果从 allure-results 读而不是重跑

重跑要 20 秒起步、要起服务、要模型额度。报告脚本只该做「读结果 + 排版」，
不该有副作用。结果由 run 阶段产出，报告只负责汇总。

## 产物

    qa/qa/artifacts/report/index.html   统一追溯报告（自包含，双击可看）
    qa/qa/artifacts/report/summary.json 机器可读摘要，供 CI 判定
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any

import yaml


# --- 需求解析 ---------------------------------------------------------------

_AC_LINE = re.compile(r"^\s*-\s*\[\s*[x ]?\s*\]\s*(AC-\d+)\s*(.+)$", re.M)


def parse_requirement(md_path: Path) -> dict:
    """从需求 Markdown 里抽出 id、标题、验收标准。

    只认固定格式（见 spec/README.md）。格式不对就报错，不猜——
    猜错的追溯表比没有追溯表更危险。
    """
    text = md_path.read_text(encoding="utf-8")
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    m = re.match(r"^#\s*([A-Z]+-\d+)\s*(.*)$", first_line)
    if not m:
        raise ValueError(f"{md_path.name} 首行必须是「# REQ-xxx 标题」")
    req_id, title = m.group(1), m.group(2).strip()

    acs = [{"id": ac_id, "text": ac_text.strip()} for ac_id, ac_text in _AC_LINE.findall(text)]
    if not acs:
        raise ValueError(f"{md_path.name} 里没有找到任何「- [ ] AC-n 描述」格式的验收标准")

    return {"id": req_id, "title": title, "acceptance": acs, "source": md_path.name}


# --- 用例加载 ---------------------------------------------------------------

def load_cases(spec_dir: Path) -> list[dict]:
    cases: list[dict] = []
    for f in sorted((spec_dir / "cases").glob("*.yaml")):
        loaded = yaml.safe_load(f.read_text(encoding="utf-8")) or []
        cases.extend(loaded)
    return cases


# --- 执行结果 ---------------------------------------------------------------

def load_allure_results(results_dir: Path) -> dict[str, list[dict]]:
    """把 allure-results 里的用例状态读成 {用例id: [记录, ...]}。

    同一个用例 id 可能有多条结果：UI pytest 一条、AI 视觉门禁一条。
    所以这里存列表而不是单值——覆盖掉就看不到 AI 那一路的证据了。

    用例 id 从 name 末尾的 `[xxx-REQ-001-01]` 里取——生成代码时用
    `parametrize(ids=[...])` 把它带进去了，这是唯一稳定的关联方式。
    """
    status: dict[str, list[dict]] = defaultdict(list)
    if not results_dir.exists():
        return status

    id_pat = re.compile(r"\[[^\]]*?([A-Z]+-\d+-\d+)\]")
    # ai_gate 用 allure.dynamic.title() 把 name 改成了「REQ-001-01 标题」，
    # 方括号没了，只靠上面的正则会漏掉 AI 门禁那一路结果。
    head_pat = re.compile(r"^([A-Z]+-\d+-\d+)\b")
    for f in results_dir.glob("*-result.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        name = data.get("name") or ""
        m = head_pat.match(name) or id_pat.search(name)
        if not m:
            continue
        cid = m.group(1)
        entry = {
            "status": data.get("status", "unknown"),
            "duration_ms": (data.get("stop") or 0) - (data.get("start") or 0),
            "source": data.get("fullName", ""),
            "message": "",
        }
        # 失败时带上断言消息
        for step in data.get("steps") or []:
            if step.get("status") in {"failed", "broken"}:
                entry["message"] = (step.get("statusDetails") or {}).get("message", "")
                break
        if not entry["message"]:
            entry["message"] = (data.get("statusDetails") or {}).get("message", "")
        status[cid].append(entry)
    return status


def load_midscene_results(json_path: Path) -> dict[str, dict]:
    """读 Midscene 视觉执行结果，作为 UI 用例的补充证据。"""
    if not json_path.exists():
        return {}
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    out: dict[str, dict] = {}
    for r in data.get("results") or []:
        out[r["id"]] = {
            "passed": r.get("passed", False),
            "duration_ms": r.get("duration_ms", 0),
            "failed_assertion": r.get("failed_assertion"),
            "error": r.get("error"),
        }
    return out


# --- 汇总 -------------------------------------------------------------------

_STATUS_LABEL = {
    "passed": ("通过", "ok"),
    "failed": ("失败", "bad"),
    "broken": ("中断", "warn"),
    "skipped": ("跳过", "mute"),
    "unknown": ("未执行", "mute"),
}


def _aggregate_status(records: list[dict], midscene: dict | None) -> str:
    """主状态按所有执行层聚合：任一失败即失败，全部通过才通过。

    不这么做的话，原生 pytest 通过但 AI 视觉失败时，报告主状态会显示「通过」，
    失败只藏在说明栏——对质量门禁来说这是假通过。
    """
    statuses = [r["status"] for r in records]
    if midscene is not None:
        statuses.append("passed" if midscene.get("passed") else "failed")

    if any(s in {"failed", "broken"} for s in statuses):
        return "failed"
    if not statuses or any(s in {"unknown", "skipped"} for s in statuses):
        return "unknown"
    return "passed"


def summarize(spec_dir: Path, results_dir: Path, midscene_json: Path) -> dict:
    req_dir = spec_dir / "requirements"
    reqs = [parse_requirement(p) for p in sorted(req_dir.glob("*.md"))]
    cases = load_cases(spec_dir)
    results = load_allure_results(results_dir)
    midscene = load_midscene_results(midscene_json)

    by_req: dict[str, list[dict]] = defaultdict(list)
    for c in cases:
        by_req[c["requirement"]].append(c)

    rows: list[dict] = []
    totals = {"total": 0, "passed": 0, "failed": 0, "not_run": 0}
    uncovered: list[dict] = []

    for req in reqs:
        req_cases = by_req.get(req["id"], [])
        covered_acs = {ac for c in req_cases for ac in (c.get("acceptance") or [])}

        for ac in req["acceptance"]:
            if ac["id"] not in covered_acs:
                uncovered.append({"requirement": req["id"], "ac": ac["id"], "text": ac["text"]})

        for c in req_cases:
            records = results.get(c["id"]) or []
            ms = midscene.get(c["id"]) if c["type"] == "ui" else None

            st = _aggregate_status(records, ms)
            totals["total"] += 1
            if st == "passed":
                totals["passed"] += 1
            elif st in {"failed", "broken"}:
                totals["failed"] += 1
            else:
                totals["not_run"] += 1

            # 每层结果单独留痕，便于定位是哪一层红的
            layers = [
                {
                    "layer": "ai_gate" if "ai_gate" in r["source"] else "pytest",
                    "status": r["status"],
                    "duration_ms": r["duration_ms"],
                    "message": r.get("message", ""),
                }
                for r in records
            ]
            if ms is not None:
                layers.append({
                    "layer": "midscene",
                    "status": "passed" if ms.get("passed") else "failed",
                    "duration_ms": ms.get("duration_ms", 0),
                    "message": str(ms.get("failed_assertion") or ms.get("error") or ""),
                })

            failed_layers = [l for l in layers if l["status"] in {"failed", "broken"}]
            rows.append({
                "requirement": req["id"],
                "requirement_title": req["title"],
                "acceptance": c.get("acceptance") or [],
                "id": c["id"],
                "title": c["title"],
                "type": c["type"],
                "priority": c["priority"],
                "status": st,
                "layers": layers,
                "failed_layers": [l["layer"] for l in failed_layers],
                "source": c.get("source") or "unknown",
                "generated_from": c.get("generated_from") or "",
                "code_files": c.get("code_files") or {},
                "duration_ms": sum(l["duration_ms"] for l in layers),
                "message": "；".join(l["message"] for l in failed_layers if l["message"])[:300],
                "runs": len(records),
                "midscene": ms,
            })

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "requirements": reqs,
        "rows": rows,
        "totals": totals,
        "uncovered": uncovered,
        "coverage": {
            "requirements": len(reqs),
            "acceptance_total": sum(len(r["acceptance"]) for r in reqs),
            "acceptance_covered": sum(len(r["acceptance"]) for r in reqs) - len(uncovered),
        },
    }


# --- 渲染 -------------------------------------------------------------------

_CSS = """
:root{--bg:#fbfbfd;--panel:#fff;--ink:#1d1d1f;--mute:#6e6e73;--line:#e5e5ea;
--ok:#1a7f37;--okbg:#e8f5ec;--bad:#c4261d;--badbg:#fdecea;--warn:#8a5a00;--warnbg:#fff6e0;--mutebg:#f0f0f3;}
@media (prefers-color-scheme:dark){:root{--bg:#161618;--panel:#1e1e20;--ink:#f5f5f7;--mute:#98989d;
--line:#333336;--ok:#5fd18a;--okbg:#1b3526;--bad:#ff7b72;--badbg:#3a1e1c;--warn:#f0b429;--warnbg:#3a2f16;--mutebg:#2a2a2d;}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Segoe UI",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:32px 24px 64px}
h1{font-size:24px;margin:0 0 6px;letter-spacing:-.02em}
.sub{color:var(--mute);font-size:13px;margin-bottom:24px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:28px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.card .n{font-size:26px;font-weight:600;letter-spacing:-.02em}
.card .l{color:var(--mute);font-size:12px;margin-top:2px}
h2{font-size:16px;margin:32px 0 12px;letter-spacing:-.01em}
table{width:100%;border-collapse:collapse;background:var(--panel);
border:1px solid var(--line);border-radius:12px;overflow:hidden;font-size:13px}
th{text-align:left;font-weight:600;font-size:12px;color:var(--mute);
background:var(--mutebg);padding:9px 12px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:none}
.pill{display:inline-block;padding:1px 8px;border-radius:99px;font-size:11px;font-weight:600;white-space:nowrap}
.ok{color:var(--ok);background:var(--okbg)}
.bad{color:var(--bad);background:var(--badbg)}
.warn{color:var(--warn);background:var(--warnbg)}
.mute{color:var(--mute);background:var(--mutebg)}
.tag{display:inline-block;padding:0 6px;border-radius:4px;background:var(--mutebg);
color:var(--mute);font:600 10px/18px ui-monospace,monospace;margin-right:4px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.dim{color:var(--mute)}
.note{background:var(--warnbg);border:1px solid var(--line);border-radius:12px;
padding:12px 16px;font-size:13px;color:var(--warn);margin-bottom:8px}
.empty{color:var(--mute);font-size:13px;padding:14px 0}
"""


def _pill(status: str) -> str:
    label, cls = _STATUS_LABEL.get(status, ("未知", "mute"))
    return f'<span class="pill {cls}">{label}</span>'


def render_html(summary: dict, allure_href: str) -> str:
    t = summary["totals"]
    cov = summary["coverage"]
    rate = f"{t['passed'] / t['total'] * 100:.0f}%" if t["total"] else "—"
    ac_rate = (
        f"{cov['acceptance_covered'] / cov['acceptance_total'] * 100:.0f}%"
        if cov["acceptance_total"] else "—"
    )

    parts: list[str] = []
    parts.append(f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>测试追溯报告</title><style>{_CSS}</style></head><body><div class="wrap">
<h1>测试追溯报告</h1>
<div class="sub">生成于 {escape(summary['generated_at'])} ·
需求 {cov['requirements']} 个 · 用例 {t['total']} 条 ·
<a href="{escape(allure_href)}">查看 Allure 明细报告</a></div>

<div class="cards">
  <div class="card"><div class="n">{rate}</div><div class="l">用例通过率（{t['passed']}/{t['total']}）</div></div>
  <div class="card"><div class="n">{ac_rate}</div><div class="l">验收标准覆盖（{cov['acceptance_covered']}/{cov['acceptance_total']}）</div></div>
  <div class="card"><div class="n">{t['failed']}</div><div class="l">失败 / 中断</div></div>
  <div class="card"><div class="n">{t['not_run']}</div><div class="l">未执行</div></div>
</div>
""")

    if summary["uncovered"]:
        parts.append('<h2>覆盖盲区</h2>')
        parts.append('<div class="note">以下验收标准没有任何用例覆盖，属于测试缺口：</div>')
        parts.append('<table><tr><th>需求</th><th>验收标准</th><th>内容</th></tr>')
        for u in summary["uncovered"]:
            parts.append(
                f'<tr><td class="mono">{escape(u["requirement"])}</td>'
                f'<td class="mono">{escape(u["ac"])}</td>'
                f'<td>{escape(u["text"])}</td></tr>'
            )
        parts.append("</table>")

    parts.append("<h2>需求 → 用例 → 结果</h2>")
    if not summary["rows"]:
        parts.append('<div class="empty">没有用例。先在 spec/cases 下写 YAML，再跑 build。</div>')
    else:
        parts.append(
            "<table><tr><th>需求 / 来源</th><th>验收标准</th><th>用例</th><th>类型</th>"
            "<th>优先级</th><th>结果（多层聚合）</th><th>各执行层</th>"
            "<th>代码产物</th><th>说明</th></tr>"
        )
        for r in summary["rows"]:
            ac = " ".join(f'<span class="tag">{escape(a)}</span>' for a in r["acceptance"])
            typ = "API" if r["type"] == "api" else "UI"
            note = escape((r["message"] or "")[:160])

            layer_bits = " ".join(
                f'<span class="tag">{escape(l["layer"])} {_pill(l["status"])}</span>'
                for l in r["layers"]
            ) or '<span class="dim">无执行记录</span>'

            files = r["code_files"] or {}
            file_bits = " ".join(
                f'<div class="mono dim" title="{escape(str(v))}">{escape(k)}: {escape(str(v).split("/")[-1])}</div>'
                for k, v in files.items()
            ) or '<span class="dim">未登记</span>'

            source = escape(str(r["source"]))
            generated_from = escape(str(r["generated_from"]))
            src_bits = (
                f'<div class="mono">{escape(r["requirement"])}</div>'
                f'<div class="dim">{source}'
                + (f' ← {generated_from}' if generated_from else "")
                + "</div>"
            )

            parts.append(
                "<tr>"
                + f"<td>{src_bits}</td>"
                + f"<td>{ac}</td>"
                + f'<td><div class="mono">{escape(r["id"])}</div>'
                + f'<div class="dim">{escape(r["title"])}</div></td>'
                + f"<td>{typ}</td><td>{escape(r['priority'])}</td>"
                + f"<td>{_pill(r['status'])}</td>"
                + f"<td>{layer_bits}</td><td>{file_bits}</td><td>{note}</td></tr>"
            )
        parts.append("</table>")

    parts.append("</div></body></html>")
    return "".join(parts)


def build_report(spec_dir: Path, artifacts: Path, project: Path) -> dict:
    results_dir = artifacts / "allure-results"
    midscene_json = project / "qa" / "midscene" / "results" / "midscene-results.json"

    summary = summarize(spec_dir, results_dir, midscene_json)

    out_dir = artifacts / "report"
    out_dir.mkdir(parents=True, exist_ok=True)

    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    allure_href = "../allure-report/index.html"
    (out_dir / "index.html").write_text(
        render_html(summary, allure_href), encoding="utf-8"
    )

    # 门禁结论也写进摘要：cmd_spec 读它决定退出码，CI 不再靠人看 HTML。
    gate = {
        "passed": (
            summary["totals"]["failed"] == 0
            and summary["totals"]["not_run"] == 0
            and not summary["uncovered"]
        ),
        "failed_cases": summary["totals"]["failed"],
        "not_run_cases": summary["totals"]["not_run"],
        "uncovered_acceptance": len(summary["uncovered"]),
        "failed_layers": {
            r["id"]: r["failed_layers"] for r in summary["rows"] if r["failed_layers"]
        },
    }
    summary["gate"] = gate
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return {
        "html": out_dir / "index.html",
        "json": out_dir / "summary.json",
        "totals": summary["totals"],
        "coverage": summary["coverage"],
        "uncovered": len(summary["uncovered"]),
        "gate": gate,
    }
