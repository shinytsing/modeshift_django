"""页面测试编排器：给一个页面，自动跑完 API / UI / Midscene 三层并出报告。

    PYTHONPATH= .venv311/bin/python run_all.py --page /tools/pdf_converter/

两种闸门模式：
  人工模式（默认）：每步执行后 hold() 停下，等人 --approve-step N 记录验收。
  CI 模式（--ci）：不等人，按落盘产物算机器判据写 ci-gate.json，退出码即门禁结论；
                  验收记录 approver=ci:<run_id>、source=automated，不冒充人工验收。
                  必须带 --steps 限定范围（CI 只跑 1-3，UI/Midscene 留给人工批次）。

流程（8 步，全部真实执行，产物统一放 qa/artifacts/page-test/<name>/）：
  1 健康检查 + 登录会话
  2 scan_inventory      静态扫代码（含 base.html 继承链）+ 运行时网络/DOM 观察
  3 build_contract      反推 REQ + 生成契约 + 自检闸门（INVALID 不派生用例）
                         + 需求追溯矩阵 + 输入指纹基线（契约新鲜度）
  === 人工验收闸门：每步执行后都停下，打印该步详细清单，--approve-step N 后才继续 ===
  4 api-test            契约派生 API 用例并真实探测，5xx 追依赖根因
  5 ui-test             契约派生 UI 用例，终态截图 + 几何/像素检查
  6 midscene-test       契约派生语义用例 → 生成/自愈闭环执行器
  7 build_issues        问题集合与修复意见
  8 汇总渲染 report.html（自包含，截图内嵌）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import yaml

_TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_TOOLS / "page-test-orchestrator" / "scripts"))
from common import (  # noqa: E402
    BASE_URL,
    ROOT,
    b64,
    login,
    now,
    out_dir,
    read_json,
    slugify,
    write_json,
)

_SKILLS = ROOT / ".agents" / "skills"

SCRIPTS = {
    "inventory": _TOOLS / "page-test-orchestrator" / "scripts" / "scan_inventory.py",
    "contract": _TOOLS / "page-test-orchestrator" / "scripts" / "build_contract.py",
    "traceability": _TOOLS / "page-test-orchestrator" / "scripts" / "build_traceability.py",
    "freshness": _TOOLS / "page-test-orchestrator" / "scripts" / "check_contract_freshness.py",
    "api": _SKILLS / "qa-api-automation" / "scripts" / "run_api_contract.py",
    "ui": _SKILLS / "qa-ui-automation" / "scripts" / "run_ui_contract.py",
    "gen": _SKILLS / "qa-ui-automation" / "scripts" / "generate_cases.py",
    "midscene": _SKILLS / "qa-ui-automation" / "scripts" / "run_self_healing.mjs",
    "issues": _TOOLS / "page-test-orchestrator" / "scripts" / "build_issues.py",
    "template": _TOOLS / "page-test-orchestrator" / "assets" / "report_template.html",
}

TARGET_ENV = os.environ.get("PAGE_TEST_ENV", "").strip().lower()
READONLY = os.environ.get("PAGE_TEST_READONLY", "").strip().lower() in ("1", "true", "yes")
IS_LOCAL_TARGET = BASE_URL.startswith(("http://localhost", "http://127.0.0.1"))
# 执行入口：cli=旧脚本薄壳（默认，行为不变），pytest=契约走 pytest 套件（CI 推荐）
ENGINE = os.environ.get("PAGE_TEST_ENGINE", "cli").strip().lower()


def build_scope() -> list[dict]:
    """四层验证口径按真实目标环境生成，不写死「未验证」也不默认「已验证」。"""
    scope = [
        {
            "layer": "本地验证" if IS_LOCAL_TARGET else "目标环境验证",
            "status": "已完成" if IS_LOCAL_TARGET else "已执行（远程目标）",
            "detail": (
                "本地 Chrome 渲染 + Django test Client 探测；全部结果来自本次真实执行"
                if IS_LOCAL_TARGET
                else f"对 {BASE_URL} 真实发起请求；只证明该环境本次响应，不代表全站或全链路可用"
            ),
        },
        {
            "layer": "第三方接受请求",
            "status": "未涉及",
            "detail": "本次未调用任何第三方服务，不宣称对方已受理",
        },
        {
            "layer": "用户实际收到",
            "status": "未涉及",
            "detail": "未做真实用户触达验证，不把接口返回等同于用户收到",
        },
        {
            "layer": "生产验证",
            "status": (
                "已执行只读子集"
                if TARGET_ENV == "production" and READONLY
                else ("未按只读执行，结果不可用于生产结论" if TARGET_ENV == "production" else "未验证")
            ),
            "detail": (
                f"PAGE_TEST_ENV={TARGET_ENV or '未设置'}；PAGE_TEST_READONLY="
                f"{'1' if READONLY else '0'}；非只读或未设生产环境时不下生产结论"
            ),
        },
    ]
    return scope


CONTRACT_FILES = ("contract-api.yaml", "contract-ui.yaml")
LEGACY_APPROVAL = "contract-approval.json"
APPROVAL_FILE = "step-approvals.json"
GATE_SCRIPT = Path(__file__).resolve()
# git 里保存的、可 PR review 的基线指纹与豁免说明；CI runner 上产物目录是空的，靠它们还原。
BASELINES = ROOT / "qa" / "baselines"
WAIVERS = ROOT / "qa" / "waivers"

STEP_LABELS = {
    1: "代码 inventory 扫描",
    2: "契约生成与自检闸门",
    3: "api-test 工具模块",
    4: "ui-test 工具模块",
    5: "midscene 语义用例生成",
    6: "midscene 自愈闭环执行器",
    7: "问题集合与修复意见汇总",
    8: "汇总报告渲染",
}
# 每一步的产物；批准后按 sha256 锁定，产物被改动即视为未验收。
STEP_FILES = {
    1: ("inventory.json",),
    2: ("contract-api.yaml", "contract-ui.yaml", "contract-validation.json", "traceability.json", "inputs-fingerprint.json"),
    3: ("api-results.json", "junit-api.xml"),
    4: ("ui-results.json",),
    5: ("semantic-cases.yaml", "semantic-cases.json"),
    6: ("midscene-results.json",),
    7: ("issues.json",),
    8: ("report.html", "traceability-final.json"),
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _meta(path: Path) -> dict:
    return {"sha256": _sha256(path), "bytes": path.stat().st_size}


def contract_paths(directory: Path) -> dict[str, Path]:
    return {name: directory / name for name in CONTRACT_FILES}


def step_files(n: int, directory: Path) -> dict[str, Path]:
    files = {name: directory / name for name in STEP_FILES[n]}
    if n == 4:
        for shot in sorted((directory / "shots").glob("*.png")):
            files[f"shots/{shot.name}"] = shot
    return files


def _approval_doc(directory: Path) -> dict:
    path = directory / APPROVAL_FILE
    if path.is_file():
        return read_json(path)
    legacy = directory / LEGACY_APPROVAL
    if legacy.is_file():
        old = read_json(legacy)
        if old.get("status") == "approved":
            return {
                "steps": {
                    "2": {
                        "approved_at": old.get("approved_at"),
                        "approver": old.get("approver"),
                        "files": old.get("files", {}),
                        "source": LEGACY_APPROVAL,
                    }
                }
            }
    return {"steps": {}}


def is_approved(n: int, directory: Path) -> bool:
    entry = _approval_doc(directory).get("steps", {}).get(str(n))
    if not entry or entry.get("status", "approved") != "approved":
        return False
    for name, meta in (entry.get("files") or {}).items():
        p = directory / name
        if not p.is_file() or _sha256(p) != meta.get("sha256"):
            return False
    return True


def _review_contracts(directory: Path) -> None:
    """step 2 专用：逐条打印 API / UI 执行契约，供人验收；不打印任何凭据。"""
    paths = contract_paths(directory)
    missing = [p.name for p in paths.values() if not p.is_file()]
    if missing:
        raise SystemExit(f"[gate] 契约文件缺失：{', '.join(missing)}；先跑一次主流程生成契约")
    validation = read_json(directory / "contract-validation.json")
    summary = validation.get("summary", {})
    print(
        f"  VALID {summary.get('valid', '?')} / INVALID {summary.get('invalid', '?')} "
        f"(api {summary.get('api_valid', '?')} / ui {summary.get('ui_valid', '?')})"
    )
    for layer, name in (("api", "contract-api.yaml"), ("ui", "contract-ui.yaml")):
        doc = yaml.safe_load(paths[name].read_text(encoding="utf-8")) or {}
        entries = doc.get("entries", [])
        print(f"\n  [{layer}] {name} — {len(entries)} 条")
        for e in entries:
            target = e.get("path") or e.get("selector") or e.get("check") or "?"
            method = e.get("method") or ""
            print(f"    - {e.get('id', '?')} {method} {target}")
            print(f"        source: {str(e.get('source', ''))[:160]}")
            print(f"        expect: {str(e.get('expect', ''))[:160]}")
            if e.get("probe"):
                print(f"        probe : {str(e['probe'])[:160]}")
            if e.get("rules"):
                print(f"        rules : {str(e['rules'])[:160]}")
    invalid = validation.get("invalid_details", [])
    if invalid:
        print("\n  [INVALID 依据不成立，不派生用例]")
        for item in invalid:
            print(f"    - {item.get('id')} {item.get('target')} -> {item.get('reason')}")
    print(f"\n  闸门口径：{validation.get('gate', 'INVALID 条目不派生用例')}")
    _reconcile(directory)
    _review_traceability(directory)


def _reconcile(directory: Path) -> None:
    """代码/需求整理的完整性对账：静态 fetch、运行时 XHR、契约条目三方比对。"""
    inv = read_json(directory / "inventory.json")
    static = {e.get("path") for e in inv.get("static", {}).get("endpoints", []) if e.get("path")}
    runtime = {r.get("path") for r in inv.get("runtime", {}).get("requests", []) if r.get("path")}
    api = yaml.safe_load((directory / "contract-api.yaml").read_text(encoding="utf-8")) or {}
    contract = {e.get("path") for e in api.get("entries", []) if e.get("path")}
    total_paths = inv.get("static", {}).get("known_url_paths_count", "?")
    print("\n  [完整性对账] 静态 fetch / 运行时 XHR / 契约条目")
    print(f"    URLConf 已注册路径 {total_paths} 条；本页契约覆盖 {len(contract)} 条（页面范围，非全站覆盖）")
    print(f"    静态端点 {len(static)} / 运行时 XHR {len(runtime)} / 契约 path {len(contract)}")
    g1, g2, g3 = sorted(static - contract), sorted(runtime - static), sorted(contract - (static | runtime))
    print(f"    GAP-1 静态有但契约无（必须核对是否漏测）: {len(g1)}")
    for p in g1[:10]:
        print(f"      - {p}")
    print(f"    GAP-2 运行时有但静态无（多为继承基座 onload，属运行时补充）: {len(g2)}")
    for p in g2[:10]:
        print(f"      - {p}")
    print(f"    GAP-3 契约有但两路都无（R9 同族端点扩展，须能追溯到 URLConf）: {len(g3)}")
    for p in g3[:10]:
        print(f"      - {p}")
    print("    验收要求：GAP-1 逐条给出理由，GAP-3 逐条有 source；否则打回重做 inventory / 契约。")


def _trace_gaps(trace: dict) -> list[str]:
    s = trace.get("summary") or {}
    ids = list(s.get("uncovered_ids") or []) + list(s.get("weak_only_ids") or [])
    ids += list(s.get("partial_ids") or []) + list(s.get("orphan_contract_ids") or [])
    return ids


def _review_traceability(directory: Path) -> None:
    """step 2 专用：打印需求追溯矩阵，让「AC 是否有着落」可被逐条验收。"""
    trace = read_json(directory / "traceability.json") if (directory / "traceability.json").is_file() else None
    print("\n  [需求追溯矩阵] AC ↔ 契约 ↔ 用例 ↔ 代码行")
    if not trace:
        print("    traceability.json 缺失：无法核对 AC 覆盖，不许验收通过")
        return
    s = trace.get("summary") or {}
    print(
        f"    本页 AC {s.get('ac_in_page')} / 已覆盖 {s.get('covered')} / "
        f"待执行 {s.get('pending_execution')} / 未关联 {s.get('uncovered')} / "
        f"仅弱关联 {s.get('weak_only')} / 孤儿契约 {s.get('orphan_contracts')} / "
        f"覆盖率 {s.get('coverage_pct')}%"
    )
    print(f"    全库 AC {s.get('ac_total')} 条；spec 目录 {trace.get('spec_dir')}；" f"stage {trace.get('stage')}")
    for r in trace.get("matrix") or []:
        if r.get("scope") != "in_page":
            continue
        print(
            f"    - {r.get('verdict')} {r.get('ac_id')} [{r.get('priority')}] "
            f"契约 {r.get('contract_ids') or '无'} 用例 {len(r.get('case_ids') or [])} 条"
        )
        if r.get("weak_contract_ids"):
            print(f"        弱关联 {r['weak_contract_ids']}（不计入覆盖）")
        for ref in (r.get("code_refs") or [])[:3]:
            print(f"        代码 {ref}")
    gaps = _trace_gaps(trace)
    if gaps:
        print(f"    覆盖缺口 {len(gaps)} 项：{', '.join(gaps[:20])}" + (" ..." if len(gaps) > 20 else ""))
        print("    验收要求：缺口逐项补 AC/补用例，或用 QA_TRACE_WAIVER 写明豁免理由后留痕批准。")
    for note in trace.get("notes") or []:
        print(f"    口径：{note}")
    diff = read_json(directory / "contract-diff.json") if (directory / "contract-diff.json").is_file() else {}
    if diff:
        print(
            f"  [契约新鲜度] {'STALE' if diff.get('stale') else 'FRESH'} · "
            f"输入变化 {len(diff.get('changed_inputs') or [])} 个 · "
            f"产物变化 {len(diff.get('changed_outputs') or [])} 个 · "
            f"{diff.get('reason', '')}"
        )


def _waiver_doc(directory: Path, page: str = "") -> tuple[str, list[str], bool]:
    """返回 (豁免正文, 声明的缺口 id 列表, 是否要求逐项声明)。

    豁免来源优先级：环境变量 > git 里的逐页豁免文件。两者都是人写的，机器不生成。
    文件来源必须在 `# gaps: a, b, c` 一行里声明覆盖哪些缺口，当前缺口要全部被声明；
    否则缺口集合一变，旧豁免就会静默放行一批没人看过的缺口。
    环境变量来源无法声明，按「一次性、当次生效」处理，不做集合校验。
    """
    env = os.environ.get("QA_TRACE_WAIVER", "").strip()
    if env:
        return env, [], False
    key = slugify(page) if page else directory.name
    path = WAIVERS / f"{key}.txt"
    if not path.is_file():
        return "", [], True
    text = path.read_text(encoding="utf-8")
    declared: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# gaps:"):
            declared = [p.strip() for p in stripped[len("# gaps:") :].split(",") if p.strip()]
            break
    return text.strip(), declared, True


def _waiver_text(directory: Path, page: str = "") -> str:
    return _waiver_doc(directory, page)[0]


def trace_gate(directory: Path, page: str = "") -> dict | None:
    """step 2 批准前的覆盖闸门：有缺口必须显式豁免并留痕，不能静默放过。"""
    path = directory / "traceability.json"
    if not path.is_file():
        raise SystemExit("[gate] traceability.json 缺失，拒绝验收第 2 步")
    gaps = _trace_gaps(read_json(path))
    if not gaps:
        print("[gate] AC 覆盖闸门：无缺口")
        return None
    waiver, declared, strict = _waiver_doc(directory, page)
    target = WAIVERS / ((slugify(page) if page else directory.name) + ".txt")
    if not waiver:
        raise SystemExit(
            "[gate] AC 覆盖闸门拒绝验收："
            f"{len(gaps)} 项缺口未着落（{', '.join(gaps[:12])}{' ...' if len(gaps) > 12 else ''}）。\n"
            "  补齐 spec AC 或契约/用例后重跑第 2 步；确属可接受范围时二选一：\n"
            f"    QA_TRACE_WAIVER='逐项理由' <同一批准命令>\n"
            f"    或写入 {target}（随 PR review，CI 直接读）"
        )
    if strict and not declared:
        raise SystemExit(
            f"[gate] AC 覆盖闸门拒绝验收：{target} 缺少 `# gaps:` 声明行。\n"
            "  豁免必须逐项列出覆盖的缺口 id，否则缺口集合变化时会静默放行。"
        )
    undeclared = [g for g in gaps if g not in declared] if strict else []
    if undeclared:
        raise SystemExit(
            "[gate] AC 覆盖闸门拒绝验收：豁免文件未声明以下缺口，说明缺口集合已变化。\n"
            f"  未声明 {len(undeclared)} 项：{', '.join(undeclared[:12])}"
            f"{' ...' if len(undeclared) > 12 else ''}\n"
            f"  逐项确认后更新 {target} 的 `# gaps:` 行，或补齐 spec/契约。"
            "不许沿用旧豁免静默放行。"
        )
    print(
        f"[gate] AC 覆盖闸门：{len(gaps)} 项缺口按人工豁免放行"
        f"{'（全部已声明）' if strict else '（环境变量豁免，当次生效）'}，理由已留痕"
    )
    return {"reason": waiver, "gaps": gaps, "declared": declared}


def seed_baseline(directory: Path, slug: str) -> bool:
    """把 git 里的基线指纹灌进产物目录。返回是否已有可用基线。"""
    src = BASELINES / slug / "inputs-fingerprint.json"
    dst = directory / "inputs-fingerprint.json"
    if dst.is_file():
        return True
    if not src.is_file():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(src.read_bytes())
    print(f"  [baseline] 已从 {src.relative_to(ROOT)} 载入基线指纹")
    return True


def freshness_check(directory: Path, page: str, baseline: bool = False, require_baseline: bool = False) -> int:
    """返回码 0 = fresh，3 = stale。stale 表示需求或代码变了而契约没重生成。"""
    command = [sys.executable, str(SCRIPTS["freshness"]), "--page", page, "--out", str(directory)]
    if baseline:
        command.append("--baseline")
    if require_baseline:
        command.append("--require-baseline")
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(command, cwd=str(ROOT), env=env, capture_output=True, text=True)
    for line in (proc.stdout or "").strip().splitlines():
        print("  " + line)
    if proc.returncode not in (0, 3, 4):
        print((proc.stderr or "")[-1500:])
        raise SystemExit(f"[orchestrator] 契约新鲜度检测失败（exit {proc.returncode}）")
    if proc.returncode == 4:
        raise SystemExit(
            "[gate] CI 模式拒绝放行：缺少已提交的输入指纹基线。\n"
            f"  先本地跑一次第 2 步，把 inputs-fingerprint.json 提交到 {BASELINES / page}"
        )
    return proc.returncode


def _review_json(n: int, directory: Path) -> None:
    """通用产物清单：逐条列出关键字段，不把「跑完」当成验收结论。"""
    primary = directory / STEP_FILES[n][0]
    if not primary.is_file():
        return
    if primary.suffix == ".json":
        doc = read_json(primary)
    elif primary.suffix in (".yaml", ".yml"):
        doc = yaml.safe_load(primary.read_text(encoding="utf-8"))
    else:
        return
    if isinstance(doc, list):
        doc = {primary.stem.replace("-", "_"): doc}
    if not isinstance(doc, dict):
        return
    for key in ("scope", "engine", "summary", "kpi", "self_heal", "model_configured"):
        if key in doc:
            print(f"  {key}: {str(doc[key])[:300]}")
    for key, items in doc.items():
        if not isinstance(items, list) or not items:
            continue
        print(f"  [{key}] {len(items)} 条")
        for it in items[:30]:
            if isinstance(it, dict):
                bits = [
                    f"{k}={str(it.get(k))[:90]}"
                    for k in (
                        "id",
                        "name",
                        "case_id",
                        "contract_id",
                        "mutation_id",
                        "verdict",
                        "status",
                        "code",
                        "severity",
                        "title",
                        "type",
                        "attempts",
                        "detail",
                        "prompt",
                        "source",
                    )
                    if it.get(k) is not None
                ]
                print("    - " + " | ".join(bits[:6]))
            else:
                print(f"    - {str(it)[:120]}")
        if len(items) > 30:
            print(f"    ... 另 {len(items) - 30} 条（见 {primary}）")
    # inventory 等产物把列表藏在二级字段里，再下钻一层保证清单不空。
    for parent, value in doc.items():
        if not isinstance(value, dict):
            continue
        for key, items in value.items():
            if isinstance(items, list) and items:
                print(f"  [{parent}.{key}] {len(items)} 条")
                for it in items[:10]:
                    print(f"    - {str(it)[:120]}")
            elif isinstance(items, (str, int, float, bool)) and key in (
                "view",
                "template",
                "main_container",
                "status",
                "error_count",
            ):
                print(f"  {parent}.{key}: {str(items)[:160]}")


def review_step(n: int, directory: Path, page: str) -> None:
    """每一步的详细验收清单：产物 + hash + 逐条内容 + 确切批准命令。"""
    print(f"\n=== 待人工验收：{n}/8 {STEP_LABELS[n]} ===")
    for name, p in step_files(n, directory).items():
        if p.is_file():
            print(f"  产物 {name}: {p.stat().st_size} bytes sha256={_sha256(p)[:16]}...")
        else:
            print(f"  产物 {name}: 缺失（不许验收通过）")
    if n == 2:
        _review_contracts(directory)
    else:
        _review_json(n, directory)
    print(f"  产物目录：{directory}")
    print("  确认无误后：")
    print(
        f"    PYTHONPATH= .venv311/bin/python {GATE_SCRIPT} --page {page} --out {directory} --approve-step {n}  # 记录本步验收"
    )
    print(
        f"    PYTHONPATH= .venv311/bin/python {GATE_SCRIPT} --page {page} --out {directory}                    # 进入下一步闸门"
    )


def approve_step(n: int, directory: Path, page: str) -> None:
    review_step(n, directory, page)
    waiver = None
    if n == 2:
        # 批准前再核一次契约新鲜度：批准动作本身也可能发生在输入漂移之后。
        if freshness_check(directory, page) == 3:
            print(
                "[gate] 拒绝验收第 2 步：需求/代码输入已变而契约未重生成。\n"
                "  重跑第 1、2 步（--reset-from 1 或直接重跑主流程）后再验收。"
            )
            raise SystemExit(3)
        waiver = trace_gate(directory, page)
    files = {name: _meta(p) for name, p in step_files(n, directory).items() if p.is_file()}
    if len(files) < len(STEP_FILES[n]):
        raise SystemExit(f"[gate] 第 {n} 步产物不全（{len(files)}/{len(STEP_FILES[n])}），拒绝记录验收")
    doc = _approval_doc(directory)
    approver = os.environ.get("QA_APPROVER") or os.environ.get("USER") or "human"
    entry = {
        "status": "approved",
        "step": n,
        "label": STEP_LABELS[n],
        "approved_at": now(),
        "approver": approver,
        "files": files,
    }
    if waiver:
        entry["trace_waiver"] = waiver
    doc.setdefault("steps", {})[str(n)] = entry
    write_json(directory / APPROVAL_FILE, doc)
    print(f"[gate] 第 {n} 步已验收：{approver} @ {entry['approved_at']} -> {directory / APPROVAL_FILE}")


def hold(n: int, directory: Path, page: str) -> None:
    """执行完某一步后停下，等待人工验收；退出码 2 表示等待，不是测试失败。"""
    review_step(n, directory, page)
    raise SystemExit(2)


def auto_approve(n: int, directory: Path, page: str) -> None:
    """CI 无人闸门：按机器判据记录验收。

    与 approve_step 的差别只在 approver/source：这里明确标 automated，
    产物结构与哈希锁定完全一致，人工批次和 CI 批次的留痕可区分、不可互冒。
    """
    review_step(n, directory, page)
    waiver = None
    if n == 2:
        if freshness_check(directory, page, require_baseline=True) == 3:
            raise SystemExit(3)
        waiver = trace_gate(directory, page)
    files = {name: _meta(p) for name, p in step_files(n, directory).items() if p.is_file()}
    if len(files) < len(STEP_FILES[n]):
        raise SystemExit(f"[gate] 第 {n} 步产物不全（{len(files)}/{len(STEP_FILES[n])}），拒绝记录")
    doc = _approval_doc(directory)
    run_id = os.environ.get("GITHUB_RUN_ID") or "local"
    entry = {
        "status": "approved",
        "step": n,
        "label": STEP_LABELS[n],
        "approved_at": now(),
        "approver": f"ci:{run_id}",
        "source": "automated",
        "files": files,
    }
    if waiver:
        entry["trace_waiver"] = waiver
    doc.setdefault("steps", {})[str(n)] = entry
    write_json(directory / APPROVAL_FILE, doc)
    print(f"[gate] 第 {n} 步按 CI 机器判据记录（非人工验收）：ci:{run_id}")


def gate_verdict(directory: Path, page: str = "") -> dict:
    """CI 门禁结论只认落盘产物，不认「跑完了」。"""
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    vpath = directory / "contract-validation.json"
    if vpath.is_file():
        s = read_json(vpath).get("summary") or {}
        add("contract-invalid", s.get("invalid") == 0, f"VALID {s.get('valid')} / INVALID {s.get('invalid')}")
    else:
        add("contract-invalid", False, "contract-validation.json 缺失")

    tpath = directory / "traceability.json"
    if tpath.is_file():
        gaps = _trace_gaps(read_json(tpath))
        waiver, declared, strict = _waiver_doc(directory, page)
        undeclared = [g for g in gaps if g not in declared] if strict else []
        ok = not gaps or (bool(waiver) and not undeclared and (declared or not strict))
        detail = f"缺口 {len(gaps)} 项"
        if gaps and waiver and not undeclared:
            detail += "（已豁免）"
        elif undeclared:
            detail += f"，其中 {len(undeclared)} 项未在豁免中声明"
        elif gaps and waiver and strict and not declared:
            detail += "，豁免文件缺少 `# gaps:` 声明"
        add("ac-coverage", ok, detail)
    else:
        add("ac-coverage", False, "traceability.json 缺失")

    apath = directory / "api-results.json"
    if apath.is_file():
        s = read_json(apath).get("summary") or {}
        add(
            "api-failed",
            s.get("failed") == 0,
            f"PASS {s.get('passed')} / FAIL {s.get('failed')} / 契约内跳过 {s.get('invalid_skipped')}",
        )
    else:
        add("api-failed", False, "api-results.json 缺失")

    upath = directory / "ui-results.json"
    if upath.is_file():
        s = read_json(upath).get("summary") or {}
        add(
            "ui-failed",
            s.get("failed", 0) == 0,
            f"PASS {s.get('passed')} / FAIL {s.get('failed')} / WARN {s.get('warned')}（WARN 不阻塞）",
        )

    # Midscene 无 VLM 时是 skipped，属未验证，不进 CI 判据；进 CI 也不许被当成通过。
    ok = all(c["ok"] for c in checks)
    return {"engine": "ci-machine-gate", "generated_at": now(), "page": "", "ok": ok, "checks": checks}


def _parse_steps(raw: str) -> set[int]:
    if not raw:
        return set(range(1, 9))
    steps: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            steps.update(range(int(lo), int(hi) + 1))
        else:
            steps.add(int(part))
    bad = [s for s in steps if s not in range(1, 9)]
    if bad:
        raise SystemExit(f"[orchestrator] --steps 越界：{bad}（允许 1..8）")
    return steps


# 兼容上一版的单点闸门接口（等价第 2 步）。
def print_review(directory: Path, page: str) -> None:
    review_step(2, directory, page)


def write_approval(directory: Path) -> None:
    approve_step(2, directory, "")


def require_approval(directory: Path, page: str) -> None:
    if not is_approved(2, directory):
        hold(2, directory, page)
    print("[gate] 契约已人工验收且 hash 一致，放行执行")


def health_check() -> None:
    try:
        with urllib.request.urlopen(BASE_URL + "/health/", timeout=8) as response:
            if response.status != 200:
                raise RuntimeError(f"/health/ 返回 {response.status}")
    except Exception as exc:
        raise SystemExit(f"[orchestrator] 本地服务不可用：{exc}\n请先启动 runserver")


def run(command: list[str], label: str, timeout: int = 600, allowed=(0,)) -> None:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)  # 子脚本统一在干净环境执行
    print(f"\n=== {label} ===")
    proc = subprocess.run(
        command,
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    tail = (proc.stdout or "").strip().splitlines()
    for line in tail[-14:]:
        print("  " + line)
    if proc.returncode not in allowed:
        print((proc.stderr or "")[-2500:])
        raise SystemExit(f"[orchestrator] {label} 失败（exit {proc.returncode}）")


def build_data(directory: Path, slug: str, page: str) -> dict:
    inventory = read_json(directory / "inventory.json")
    validation = read_json(directory / "contract-validation.json")
    api = read_json(directory / "api-results.json")
    ui = read_json(directory / "ui-results.json")
    midscene = read_json(directory / "midscene-results.json")
    semantic = read_json(directory / "semantic-cases.json")
    trace = read_json(directory / "traceability-final.json") or read_json(directory / "traceability.json") or {}
    trace_s = trace.get("summary") or {}
    issues_path = directory / "issues.json"
    issues = (
        read_json(issues_path)
        if issues_path.exists()
        else {
            "generated_at": now(),
            "page": page,
            "summary": {
                "total": 0,
                "high": 0,
                "medium": 0,
                "low": 0,
                "info": 0,
                "with_fix": 0,
                "reproduced_history": 0,
                "history_total": 0,
                "defect_groups": 0,
                "mutation_cases": 0,
            },
            "issues": [],
            "note": "本次未生成问题集合（可单独运行 build_issues.py）。",
        }
    )
    req_path = directory / f"REQ-{slug}.md"
    req_md = req_path.read_text(encoding="utf-8") if req_path.exists() else ""

    shot = ui.get("screenshot") or ""
    shot_b64 = b64(Path(shot)) if shot and Path(shot).exists() else ""
    inter_shot = (ui.get("interaction") or {}).get("screenshot") or ""
    inter_b64 = b64(Path(inter_shot)) if inter_shot and Path(inter_shot).exists() else ""

    api_fail = api["summary"]["failed"]
    invalid = validation["summary"]["invalid"]
    dead = [e for e in validation["invalid_details"] if e["reason"] == "DEAD_ENDPOINT"]
    dependencies = api.get("dependency_findings") or []
    clipped = (ui.get("snapshot") or {}).get("clippedText") or []

    if invalid == 0:
        highlights = [f"契约自检 {validation['summary']['valid']} 条全部 VALID，无死链 / 无效依据"]
    else:
        highlights = [
            f"契约自检发现 {invalid} 条依据不成立，其中 {len(dead)} 条为继承基座死链"
            + ("（含 /content/api/announcements/）" if any("announcements" in e["target"] for e in dead) else ""),
        ]
    if api_fail:
        fail_paths = sorted({c["path"] for c in api["cases"] if c["verdict"] == "FAIL"})
        highlights.append(f"API 执行 {api_fail} 条 FAIL，集中在 " + ", ".join(fail_paths[:3]))
    else:
        highlights.append("API 执行 0 条 FAIL，全部 VALID 契约端点可用")
    for finding in dependencies:
        highlights.append(f"依赖根因：{finding['module']} — {finding['conclusion']}")
    if clipped:
        highlights.append(f"UI 发现 {len(clipped)} 处文字截断（{clipped[0]['selector']}），记为 WARN 不阻塞")
    if issues["summary"]["mutation_cases"]:
        highlights.append(
            f"源码派生参数变异 {issues['summary']['mutation_cases']} 条，"
            f"聚合 {issues['summary']['defect_groups']} 组缺陷；"
            f"历史登记 {issues['summary']['history_total']} 条中本次复现 "
            f"{issues['summary']['reproduced_history']} 条（见「问题集合与修复意见」）"
        )
    vlm = midscene.get("vlm") or {}
    ms = midscene.get("summary") or {}
    if midscene.get("status") == "skipped":
        highlights.append(
            f"Midscene 自动生成 {len(semantic['cases'])} 条语义用例；" f"多通道探测无可用 VLM，自愈闭环标「未验证」"
        )
    else:
        highlights.append(
            f"Midscene 自动生成 {len(semantic['cases'])} 条语义用例，"
            f"VLM {vlm.get('provider') or '已配置'} 真实执行："
            f"PASS {ms.get('pass', 0)} / FAIL {ms.get('fail', 0)} / "
            f"HEALED {ms.get('healed', 0)}"
        )

    scope = build_scope()
    if midscene.get("status") != "skipped":
        scope[1] = {
            "layer": "第三方接受请求",
            "status": "已完成",
            "detail": (
                f"Midscene 语义层真实调用 {vlm.get('provider') or 'VLM'} 视觉模型并收到返回，"
                f"属于测试工具链调用，不是被测业务依赖"
            ),
        }

    return {
        "generated_at": now(),
        "page": page,
        "name": slug,
        "base_url": BASE_URL,
        "login": inventory["login"]["method"],
        "highlights": highlights,
        "kpi": {
            "contract_total": validation["summary"]["total"],
            "valid": validation["summary"]["valid"],
            "invalid": invalid,
            "api_cases": api["summary"]["total"],
            "api_fail": api_fail,
            "ui_cases": ui["summary"]["total"],
            "ui_warn": ui["summary"]["warned"],
            "midscene_cases": midscene["summary"]["total"],
            "midscene_unverified": midscene["summary"]["unverified"],
            "midscene_status": midscene.get("status", "unknown"),
            "vlm_provider": vlm.get("provider") or "未启用",
            "geometry_groups": (ui.get("snapshot") or {}).get("discoveredGroupCount", 0),
            "issues_total": issues["summary"]["total"],
            "defect_groups": issues["summary"]["defect_groups"],
            "ac_in_page": trace_s.get("ac_in_page", 0),
            "ac_covered": trace_s.get("covered", 0),
            "ac_coverage_pct": trace_s.get("coverage_pct", 0.0),
            "ac_gaps": trace_s.get("gap_count", 0),
        },
        "validation": validation,
        "issues": issues,
        "api": api,
        "ui": {**ui, "screenshot_b64": shot_b64, "interaction_screenshot_b64": inter_b64},
        "midscene": midscene,
        "semantic": semantic,
        "traceability": trace,
        "req_md": req_md,
        "scope": scope,
        "inventory": {
            "template_chain": inventory["static"]["template_chain"],
            "static_endpoints": len(inventory["static"]["endpoints"]),
            "runtime_xhr": len(inventory["runtime"]["requests"]),
            "main_selector": inventory["runtime"].get("main_selector", ""),
        },
    }


def render(directory: Path, data: dict) -> Path:
    template = SCRIPTS["template"].read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = template.replace("%%" + "DATA_JSON" + "%%", payload)
    target = directory / "report.html"
    target.write_text(html, encoding="utf-8")
    return target


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True, help="页面路径，如 /tools/pdf_converter/")
    parser.add_argument("--name", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--no-run", action="store_true", help="只重渲染报告，复用已有产物（不进闸门）")
    parser.add_argument(
        "--approve-step",
        type=int,
        choices=range(1, 9),
        metavar="1..8",
        help="人工验收指定步骤的产物，写 step-approvals.json 后退出（不执行测试）",
    )
    parser.add_argument(
        "--approve",
        action="store_true",
        help="兼容旧参数：等价 --approve-step 2",
    )
    parser.add_argument(
        "--reset-from",
        type=int,
        choices=range(1, 9),
        metavar="1..8",
        help="清除指定步骤及之后的验收记录（产物保留），用于输入变更后重跑",
    )
    parser.add_argument(
        "--ci",
        action="store_true",
        help="无人闸门：不 hold，按机器判据写 ci-gate.json，退出码即结论（CI 用）",
    )
    parser.add_argument(
        "--steps",
        default="",
        help="限定执行范围，如 1-3 或 1,2,3；默认 1-8",
    )
    args = parser.parse_args()

    if args.ci and not args.steps:
        raise SystemExit("[orchestrator] --ci 必须显式带 --steps（CI 只跑 1-3；UI/Midscene 留人工批次）")

    slug = args.name or slugify(args.page)
    directory = out_dir(slug, args.out or None)
    steps = _parse_steps(args.steps)

    if args.reset_from is not None:
        doc = _approval_doc(directory)
        keep = {k: v for k, v in (doc.get("steps") or {}).items() if k.isdigit() and int(k) < args.reset_from}
        dropped = sorted(int(k) for k in (doc.get("steps") or {}) if k.isdigit() and int(k) >= args.reset_from)
        write_json(directory / APPROVAL_FILE, {"steps": keep})
        print(
            f"[gate] 已清除第 {dropped or '无'} 步验收记录，保留 {sorted(int(k) for k in keep)}；"
            f"产物未删除，重跑会用新产物覆盖"
        )
        return 0

    if args.approve_step is not None or args.approve:
        approve_step(args.approve_step if args.approve_step is not None else 2, directory, args.page)
        return 0

    python = sys.executable

    if args.no_run:
        data = build_data(directory, slug, args.page)
        target = render(directory, data)
        print(f"  -> {target}")
        return 0

    health_check()
    sessionid, how = login()
    write_json(
        directory / "session.json",
        {"sessionid": sessionid, "base_url": BASE_URL, "method": how},
    )
    common_args = ["--page", args.page, "--name", slug, "--out", str(directory)]
    trace_args = ["--page", args.page, "--out", str(directory)]
    commands = {
        1: [python, str(SCRIPTS["inventory"]), *common_args],
        2: [python, str(SCRIPTS["contract"]), *common_args],
        3: [python, str(SCRIPTS["api"]), *common_args],
        4: [python, str(SCRIPTS["ui"]), *common_args],
        5: [python, str(SCRIPTS["gen"]), *common_args],
        6: ["node", str(SCRIPTS["midscene"]), str(directory)],
        7: [python, str(SCRIPTS["issues"]), *common_args],
    }
    if ENGINE == "pytest":
        # 同一份契约、同一个引擎，换成 pytest 入口：CI 只留一套 junit 与一份报告。
        # 结果仍写 api-results.json / ui-results.json，追溯矩阵不改读取逻辑。
        # 测试路径必须排在自定义选项之前：pytest 先解析已知参数，
        # 未知参数要等该目录的 conftest 加载完才校验。
        pytest_base = [python, "-m", "pytest", "-c", "qa/pytest.ini"]
        commands[3] = [
            *pytest_base,
            "qa/contract/test_contract_api.py",
            "--contract-layer",
            "api",
            "--contract-dir",
            str(directory),
            "-q",
            f"--junitxml={directory / 'junit-api.xml'}",
        ]
        commands[4] = [
            *pytest_base,
            "qa/contract/test_contract_ui.py",
            "--contract-layer",
            "ui",
            "--contract-dir",
            str(directory),
            "--browser-channel",
            "chrome",
            "-q",
            f"--junitxml={directory / 'junit-ui.xml'}",
        ]
    if args.ci:
        # CI 上产物目录是空的，基线指纹与豁免说明必须从 git 里的副本还原。
        seed_baseline(directory, slug)
    for n in range(1, 8):
        if n not in steps:
            continue
        if is_approved(n, directory):
            if n == 2 and freshness_check(directory, args.page, require_baseline=args.ci) == 3:
                print(
                    "[gate] 需求/代码输入相对基线已变化，第 2 步契约失效。\n"
                    f"  PYTHONPATH= .venv311/bin/python {GATE_SCRIPT} --page {args.page} "
                    f"--out {directory} --reset-from 1\n"
                    "  然后重跑主流程，重新生成 inventory + 契约并逐条验收。"
                )
                raise SystemExit(3)
            print(f"[gate] {n}/8 {STEP_LABELS[n]} 已验收，复用产物")
            continue
        # VLM 逐条 aiAssert 会多次重试，超时上限单独放宽；超时即视为该步失败，不伪造通过。
        # pytest 入口下，第 3/4 步的「有用例失败」是结果不是崩溃：
        # exit 1 = 有失败用例，exit 5 = 无用例被收集，两者都让步骤走完再在闸门里看判决。
        allowed = (0, 1, 5) if ENGINE == "pytest" and n in (3, 4) else (0,)
        run(
            commands[n],
            f"{n}/8 {STEP_LABELS[n]}",
            timeout=1800 if n == 6 else 600,
            allowed=allowed,
        )
        if n == 2:
            run(
                [python, str(SCRIPTS["traceability"]), *trace_args],
                "2/8 需求追溯矩阵（pre_execution）",
            )
            freshness_check(directory, args.page, baseline=not args.ci)
        if args.ci:
            auto_approve(n, directory, args.page)
        else:
            hold(n, directory, args.page)

    if args.ci:
        verdict = gate_verdict(directory, args.page)
        verdict["page"] = args.page
        verdict["steps"] = sorted(steps)
        verdict["base_url"] = BASE_URL
        write_json(directory / "ci-gate.json", verdict)
        print("\n=== CI 机器门禁结论 ===")
        for c in verdict["checks"]:
            print(f"  {'PASS' if c['ok'] else 'FAIL'} {c['check']}: {c['detail']}")
        print(f"  -> {'放行' if verdict['ok'] else '阻断'}（{directory / 'ci-gate.json'}）")
        return 0 if verdict["ok"] else 1

    if 8 not in steps:
        print(f"[gate] 本次只跑第 {sorted(steps)} 步，未渲染汇总报告（第 8 步未在范围内）")
        return 0

    if is_approved(8, directory):
        print("[gate] 8/8 汇总报告已验收，全部步骤完成")
        return 0

    run(
        [python, str(SCRIPTS["traceability"]), *trace_args, "--final"],
        "8/8 需求追溯矩阵（post_execution）",
    )
    data = build_data(directory, slug, args.page)
    target = render(directory, data)
    print(f"\n=== 8/8 汇总报告（待验收） ===")
    print(f"  契约 VALID {data['kpi']['valid']} / INVALID {data['kpi']['invalid']}")
    print(f"  API FAIL {data['kpi']['api_fail']} / UI WARN {data['kpi']['ui_warn']}")
    print(f"  Midscene {data['kpi']['midscene_cases']} 条，" f"未验证 {data['kpi']['midscene_unverified']} 条")
    print(
        f"  AC 覆盖率 {data['kpi']['ac_coverage_pct']}%（本页 {data['kpi']['ac_in_page']} 条，"
        f"缺口 {data['kpi']['ac_gaps']} 项）"
    )
    print(f"  -> {target}")
    hold(8, directory, args.page)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
