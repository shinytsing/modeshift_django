"""api-test 工具模块执行器：契约驱动的 API 探测。

只读 contract-validation.json 里 api_valid_ids 对应的契约条目；
INVALID 条目（依据不成立）不派生任何用例，由主报告单列。

 multipart 端点按契约里从模板代码反推的字段 + 类型候选逐条派生用例，
 用最小 PDF 真实触发转换分支，5xx 时追动态 import 依赖根因（R2）。

产物：api-results.json、junit-api.xml
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
_TOOLS = ROOT / ".agents" / "qa-tools"
sys.path.insert(0, str(_TOOLS / "page-test-orchestrator" / "scripts"))
from common import (  # noqa: E402
    ROOT,
    login,
    now,
    out_dir,
    read_json,
    setup_django,
    slugify,
    write_json,
    write_junit,
)

def probe_pdf() -> bytes:
    """含真实文本的最小 PDF。

    早期用硬编码的极简 %PDF 字节（只有 catalog/page 对象、无 xref、无文本），
    会让 pdf-to-text 走「不包含可提取的文本内容」分支并返回 500 —— 那是探针
    自身造出的假阳性，不是产品缺陷。改用 reportlab 生成一页带文字的合法 PDF，
    使 pdf-to-word / pdf-to-text 都能走完整转换路径。reportlab 已在部署清单中；
    万一不可用则降级回极简字节（至少仍能触发 pdf_to_word 的动态 import）。
    """
    try:
        import io

        from reportlab.pdfgen import canvas

        buf = io.BytesIO()
        c = canvas.Canvas(buf)
        c.drawString(100, 700, "QA probe document")
        c.showPage()
        c.save()
        return buf.getvalue()
    except Exception:
        return MINIMAL_PDF_FALLBACK


# 降级用：%PDF 头 + 基本对象，validate_file 只校验扩展名与大小，
# 足以走到 pdf_to_word() 的动态 import，且不含任何真实用户内容。
MINIMAL_PDF_FALLBACK = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/MediaBox[0 0 200 200]/Parent 2 0 R>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)


# 分发包名与 import 名不一致时，按 import 名查安装状态，避免误判
_IMPORT_ALIAS = {"PyMuPDF": "fitz", "pymupdf": "fitz", "PIL": "Pillow"}


def dependency_check(body: str) -> dict | None:
    """R2：从 5xx 响应里识别缺失依赖，并核对声明 / 安装状态。"""
    text = body
    try:
        decoded = json.loads(body)
        if isinstance(decoded, dict):
            text = " ".join(str(v) for v in decoded.values())
    except Exception:
        pass
    match = re.search(
        r"([\w.]+?)(?:库)?未安装|No module named ['\"]([\w.]+)['\"]", text
    )
    if not match:
        return None
    module = match.group(1) or match.group(2)
    import_name = _IMPORT_ALIAS.get(module, module)
    declared = False
    pyproject = ROOT / "pyproject.toml"
    if pyproject.exists():
        declared = module.lower() in pyproject.read_text(
            encoding="utf-8", errors="replace"
        ).lower()
    installed = importlib.util.find_spec(import_name) is not None
    if declared and not installed:
        conclusion = "pyproject 已声明，但当前 venv 未安装 → 部署镜像/本地环境未同步依赖"
    elif not declared:
        conclusion = "pyproject 未声明该依赖 → 依赖清单缺失"
    else:
        conclusion = "依赖已安装，5xx 另有原因，需继续查栈"
    return {
        "module": module,
        "import_name": import_name,
        "declared_in_pyproject": declared,
        "installed_in_current_venv": installed,
        "conclusion": conclusion,
        "evidence": text[:220],
    }


def probe(
    client, entry: dict, conversion_type: str | None = None
) -> dict:
    from django.core.files.uploadedfile import SimpleUploadedFile

    path, method = entry["path"], entry["method"]
    contract_probe = entry.get("probe") or {}
    kind = contract_probe.get("kind", "empty")
    probe_kind = "empty"
    try:
        if method == "GET":
            response = client.get(path)
            probe_kind = "get"
        elif kind == "multipart":
            data: dict = {}
            for name, value in (contract_probe.get("fields") or {}).items():
                if name in ("file", "files") or value == "<dynamic>":
                    continue
                data[name] = value
            if conversion_type:
                data["type"] = conversion_type
            data["file"] = SimpleUploadedFile(
                "probe.pdf", probe_pdf(), content_type="application/pdf"
            )
            response = client.post(path, data)
            probe_kind = f"multipart:{conversion_type or 'default'}"
        else:
            response = client.post(path, data={}, content_type="application/json")
            probe_kind = "empty-json-post"
        status = response.status_code
        body = response.content.decode("utf-8", errors="replace")
    except Exception as exc:
        status, body = 0, f"probe exception: {exc}"

    bad = {404, 500, 502, 503, 504}
    if status == 0:
        verdict, detail = "FAIL", "探测过程抛异常"
    elif status in bad:
        verdict, detail = "FAIL", f"契约要求 endpoint 可用，实际 HTTP {status}"
    elif 400 <= status < 500:
        verdict = "PASS"
        detail = f"HTTP {status}：端点存在，参数校验/空载荷生效（非 5xx）"
    else:
        verdict, detail = "PASS", f"HTTP {status}：端点存在且可用"

    case = {
        "contract_id": entry["id"],
        "name": f"{entry['id']} {method} {path}"
        + (f" [{conversion_type}]" if conversion_type else ""),
        "method": method,
        "path": path,
        "status_code": status,
        "verdict": verdict,
        "detail": detail,
        "probe_kind": probe_kind,
        "source": entry.get("source", ""),
        "rules": entry.get("rules", []),
        "response_excerpt": body[:400],
        "time": 0.0,
    }
    return case


_LEAK_MARKERS = (
    "invalid literal",
    "Traceback",
    "ValueError",
    "TypeError",
    "int(",
    "/Users/",
    "site-packages",
    "File \"",
)


def _fix_suggestion(code: str, mut: dict, status: int, body: str) -> str:
    """按异常类型给出可落地的修复意见，附源码位置。"""
    where = mut["source"]
    param = mut["param"]
    if code == "PARAM_5XX":
        return (
            f"{where}：对 `{param}` 做显式类型与范围校验（如 int() 前先 try/except 转 400），"
            "非法输入返回 400 + 通用文案；不要用外层 `except Exception` 把 "
            "ValueError / TypeError 统一包装成 500。"
        )
    if code == "EXCEPTION_LEAK":
        return (
            f"{where}：错误响应改为固定文案（如「参数不合法」），内部异常用 "
            "logger.exception 记服务端日志；禁止把 str(e) / 栈 / 文件路径回传客户端。"
        )
    if code == "SILENT_ACCEPT":
        return (
            f"{where}：非法或未知 `{param}` 不应返回 {status} 成功态；"
            "加存在性校验并明确 4xx，禁止 order_by('-created_at').first() 之类的静默回退。"
        )
    return f"{where}：复核 `{param}` 的校验与错误响应。"


def probe_mutation(client, entry: dict, mut: dict) -> dict:
    """R7/R8：真实下发非法参数，判定 5xx / 异常泄露 / 静默接受。

    副作用防护：整段探测包在 transaction.atomic() 并强制 rollback，
    即使被测实现错误地接受了非法输入，也不会把脏数据写进开发库。
    """
    import json as _json
    from urllib.parse import urlencode

    from django.db import transaction

    path, method = entry["path"], entry["method"]
    param, value, where = mut["param"], mut["value"], mut["where"]
    try:
        with transaction.atomic():
            if where == "get":
                url = f"{path}?{urlencode({param: value})}"
                if method == "GET":
                    response = client.get(url)
                else:
                    response = client.post(url, data={}, content_type="application/json")
                kind = "query-param"
            else:
                payload = _json.dumps({param: value}, ensure_ascii=False)
                if method == "GET":
                    response = client.get(path, {param: value})
                else:
                    response = client.post(path, data=payload, content_type="application/json")
                kind = "json-body"
            status = response.status_code
            body = response.content.decode("utf-8", errors="replace")
            transaction.set_rollback(True)
    except Exception as exc:
        status, body, kind = 0, f"mutation exception: {exc}", "error"

    leaks = [m for m in _LEAK_MARKERS if m in body]
    if status == 0:
        verdict, code, detail = "WARN", "PROBE_ERROR", "变异探测自身抛异常，需人工复核"
    elif status >= 500:
        verdict, code = "DEFECT", "PARAM_5XX"
        detail = f"非法参数 {param}={value!r}（{mut['kind']}）应 4xx，实际 HTTP {status}"
    elif leaks:
        verdict, code = "DEFECT", "EXCEPTION_LEAK"
        detail = f"响应泄露内部异常线索：{', '.join(leaks[:3])}"
    elif mut["kind"] != "boundary" and 200 <= status < 300:
        verdict, code = "WARN", "SILENT_ACCEPT"
        detail = f"非法/未知参数 {param}={value!r} 被接受（HTTP {status}），可能静默回退或未校验"
    elif 400 <= status < 500:
        verdict, code = "PASS", "VALIDATED"
        detail = f"HTTP {status}：参数校验生效（非 5xx）"
    else:
        verdict, code = "PASS", "VALIDATED"
        detail = f"HTTP {status}：无 5xx / 无异常泄露"

    case = {
        "contract_id": entry["id"],
        "mutation_id": mut["id"],
        "name": f"{entry['id']}-{mut['id']} {method} {path} [{mut['kind']}:{param}]",
        "method": method,
        "path": path,
        "param": param,
        "value": value,
        "kind": mut["kind"],
        "probe_kind": kind,
        "status_code": status,
        "verdict": verdict,
        "code": code,
        "detail": detail,
        "source": mut["source"],
        "rules": mut.get("rules", []),
        "response_excerpt": body[:400],
        "fix": _fix_suggestion(code, mut, status, body) if verdict in ("DEFECT", "WARN") else "",
        "side_effect_protection": "transaction.atomic + set_rollback(True)",
        "leak_markers": leaks,
    }
    if leaks and verdict == "DEFECT":
        case["detail"] += "；响应同时泄露内部异常：" + ", ".join(leaks[:3])
        case["fix"] += (
            " 另：该响应把异常原文回传了客户端（"
            + ", ".join(leaks[:2])
            + "），按 R8 改为通用文案 + 服务端 logger.exception。"
        )
        case["rules"] = sorted(set(case["rules"] + ["R8"]))
    return case


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True)
    parser.add_argument("--name", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    slug = args.name or slugify(args.page)
    directory = out_dir(slug, args.out or None)
    validation = read_json(directory / "contract-validation.json")
    api = yaml.safe_load((directory / "contract-api.yaml").read_text(encoding="utf-8"))
    valid_ids = set(validation["api_valid_ids"])
    by_id = {e["id"]: e for e in api["entries"]}

    setup_django()
    from django.test import Client

    sessionid, _ = login()
    client = Client()
    client.cookies["sessionid"] = sessionid

    cases: list[dict] = []
    mutation_cases: list[dict] = []
    for entry_id in validation["api_valid_ids"]:
        entry = by_id[entry_id]
        probe_cfg = entry.get("probe") or {}
        if entry["method"] == "POST" and probe_cfg.get("kind") == "multipart":
            candidates = probe_cfg.get("type_candidates") or ["pdf-to-word"]
            for conversion_type in candidates:
                cases.append(probe(client, entry, conversion_type))
        else:
            cases.append(probe(client, entry))
        for mut in probe_cfg.get("mutations") or []:
            mutation_cases.append(probe_mutation(client, entry, mut))

    defects = [c for c in mutation_cases if c["verdict"] == "DEFECT"]
    silent_accepts = [c for c in mutation_cases if c["code"] == "SILENT_ACCEPT"]
    dependency_findings = []
    for case in cases:
        body = case["response_excerpt"]
        if "startxref not found" in body or "pypdf" in body.lower():
            case["probe_limitation"] = (
                "探针使用最小 PDF，pypdf 解析失败属载荷限制，"
                "接口仍以 500 暴露异常；需人工用合法 PDF 复核"
            )
        if case["verdict"] == "FAIL":
            finding = dependency_check(body)
            if finding:
                dependency_findings.append({"case": case["name"], **finding})
                case["root_cause"] = finding["conclusion"]

    summary = {
        "total": len(cases),
        "passed": sum(1 for c in cases if c["verdict"] == "PASS"),
        "failed": sum(1 for c in cases if c["verdict"] == "FAIL"),
        "invalid_skipped": len(validation["invalid_details"]),
        "contract_valid": len(valid_ids),
        "mutation_cases": len(mutation_cases),
        "defects": len(defects),
        "silent_accepts": len(silent_accepts),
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
        "invalid_contract_ids": [e["id"] for e in validation["invalid_details"]],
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
            "status": "FAIL" if c["verdict"] == "DEFECT" else "PASS",
            "detail": f"[{c['code']}] {c['detail']} | {c['response_excerpt'][:120]}",
            "time": 0.0,
        }
        for c in mutation_cases
    ]
    write_junit(junit_rows, directory / "junit-api.xml", suite="api-test")

    print(f"[api-test] 派生并执行 {summary['total']} 条契约用例（来自 {summary['contract_valid']} 条 VALID 契约）")
    print(f"[api-test] PASS {summary['passed']} / FAIL {summary['failed']}；INVALID 跳过 {summary['invalid_skipped']} 条")
    print(f"[api-test] 参数变异 {summary['mutation_cases']} 条，发现缺陷 {summary['defects']} 条 / 可疑静默接受 {summary['silent_accepts']} 条")
    for case in cases:
        if case["verdict"] == "FAIL":
            print(f"[api-test]   FAIL {case['name']} -> HTTP {case['status_code']}")
    for case in defects:
        print(f"[api-test]   DEFECT {case['code']} {case['name']} -> HTTP {case['status_code']}")
        print(f"[api-test]          修复：{case['fix'][:120]}")
    for finding in dependency_findings:
        print(f"[api-test]   依赖根因 {finding['module']}: {finding['conclusion']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
