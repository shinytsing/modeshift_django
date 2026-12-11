"""API 契约执行器：端点可用性探测（R1/R2）+ 参数变异（R7/R8）。

这段逻辑原来只存在于 `.agents/skills/qa-api-automation/scripts/run_api_contract.py`，
CLI 与 pytest 各自复制一份是历史包袱。现在只有这一份实现：
  - pytest：qa/contract/test_contract_api.py
  - CLI：run_api_contract.py 变成薄壳，import 本模块
返回的 dict 与原 api-results.json 的 case 结构逐字段兼容，报告/追溯不用改。
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

from ..models import VERDICT_DEFECT, VERDICT_FAIL, VERDICT_PASS, VERDICT_WARN, ApiCase

ROOT = Path(__file__).resolve().parents[4]

# 降级用：%PDF 头 + 基本对象，validate_file 只校验扩展名与大小，
# 足以走到 pdf_to_word() 的动态 import，且不含任何真实用户内容。
MINIMAL_PDF_FALLBACK = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/MediaBox[0 0 200 200]/Parent 2 0 R>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)

_IMPORT_ALIAS = {"PyMuPDF": "fitz", "pymupdf": "fitz", "PIL": "Pillow"}

_LEAK_MARKERS = (
    "invalid literal",
    "Traceback",
    "ValueError",
    "TypeError",
    "int(",
    "/Users/",
    "site-packages",
    'File "',
)


def probe_pdf() -> bytes:
    """含真实文本的最小 PDF；reportlab 不可用时降级。"""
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


def dependency_check(body: str) -> dict | None:
    """R2：从 5xx 响应里识别缺失依赖，并核对声明 / 安装状态。"""
    text = body
    try:
        decoded = json.loads(body)
        if isinstance(decoded, dict):
            text = " ".join(str(v) for v in decoded.values())
    except Exception:
        pass
    match = re.search(r"([\w.]+?)(?:库)?未安装|No module named ['\"]([\w.]+)['\"]", text)
    if not match:
        return None
    module = match.group(1) or match.group(2)
    import_name = _IMPORT_ALIAS.get(module, module)
    declared = False
    pyproject = ROOT / "pyproject.toml"
    if pyproject.exists():
        declared = module.lower() in pyproject.read_text(encoding="utf-8", errors="replace").lower()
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


def route_exists(path: str) -> bool | None:
    """路径能否被 URLConf 解析。None 表示无法判定（含 <var> 占位符）。

    区分「路由不存在（死链）」与「业务 404（路由在、资源没有）」：
    旧实现把两者都判 FAIL，导致 cancel 这类「没有待处理请求就 404」的端点
    在新会话下必然假失败。
    """
    if "<" in path:
        return None
    from django.urls import Resolver404, resolve

    try:
        resolve(path)
        return True
    except Resolver404:
        return False


def probe(client, entry: dict, conversion_type: str | None = None) -> dict:
    """单端点可用性探测：死链/5xx 判 FAIL，4xx 判 PASS（路由在、参数校验生效）。"""
    path, method = entry["path"], entry["method"]
    contract_probe = entry.get("probe") or {}
    kind = contract_probe.get("kind", "empty")
    probe_kind = "empty"
    routed = route_exists(path)
    try:
        if method == "GET":
            response = client.get(path)
            probe_kind = "get"
        elif kind == "multipart":
            from django.core.files.uploadedfile import SimpleUploadedFile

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

    if status == 0:
        verdict, detail = VERDICT_FAIL, "探测过程抛异常"
    elif status == 404 and routed:
        verdict = VERDICT_PASS
        detail = "HTTP 404：路由存在（resolve 通过），业务层返回 404（如无待处理资源）"
    elif status == 404:
        verdict = VERDICT_FAIL
        detail = "HTTP 404 且 URLConf 无法解析该路径 → 契约指向的端点可能已删除（死链）"
    elif status in {500, 502, 503, 504}:
        verdict, detail = VERDICT_FAIL, f"契约要求 endpoint 可用，实际 HTTP {status}"
    elif 400 <= status < 500:
        verdict = VERDICT_PASS
        detail = f"HTTP {status}：端点存在，参数校验/空载荷生效（非 5xx）"
    else:
        verdict, detail = VERDICT_PASS, f"HTTP {status}：端点存在且可用"

    return {
        "contract_id": entry["id"],
        "name": f"{entry['id']} {method} {path}" + (f" [{conversion_type}]" if conversion_type else ""),
        "method": method,
        "path": path,
        "route_resolved": routed,
        "status_code": status,
        "verdict": verdict,
        "detail": detail,
        "probe_kind": probe_kind,
        "source": entry.get("source", ""),
        "rules": entry.get("rules", []),
        "response_excerpt": body[:400],
        "time": 0.0,
    }


def _fix_suggestion(code: str, mut: dict, status: int) -> str:
    where, param = mut["source"], mut["param"]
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
    from urllib.parse import urlencode

    from django.db import transaction

    path, method = entry["path"], entry["method"]
    param, value, where = mut["param"], mut["value"], mut["where"]
    guard = getattr(client, "atomic", None)
    atomic_ctx = guard() if callable(guard) else transaction.atomic()
    try:
        with atomic_ctx:
            if where == "get":
                url = f"{path}?{urlencode({param: value})}"
                response = (
                    client.get(url)
                    if method == "GET"
                    else client.post(url, data={}, content_type="application/json")
                )
                kind = "query-param"
            else:
                payload = json.dumps({param: value}, ensure_ascii=False)
                response = (
                    client.get(path, {param: value})
                    if method == "GET"
                    else client.post(path, data=payload, content_type="application/json")
                )
                kind = "json-body"
            status = response.status_code
            body = response.content.decode("utf-8", errors="replace")
            transaction.set_rollback(True)
    except Exception as exc:
        status, body, kind = 0, f"mutation exception: {exc}", "error"

    leaks = [m for m in _LEAK_MARKERS if m in body]
    if status == 0:
        verdict, code, detail = VERDICT_WARN, "PROBE_ERROR", "变异探测自身抛异常，需人工复核"
    elif status >= 500:
        verdict, code = VERDICT_DEFECT, "PARAM_5XX"
        detail = f"非法参数 {param}={value!r}（{mut['kind']}）应 4xx，实际 HTTP {status}"
    elif leaks:
        verdict, code = VERDICT_DEFECT, "EXCEPTION_LEAK"
        detail = f"响应泄露内部异常线索：{', '.join(leaks[:3])}"
    elif mut["kind"] != "boundary" and 200 <= status < 300:
        verdict, code = VERDICT_WARN, "SILENT_ACCEPT"
        detail = f"非法/未知参数 {param}={value!r} 被接受（HTTP {status}），可能静默回退或未校验"
    elif 400 <= status < 500:
        verdict, code = VERDICT_PASS, "VALIDATED"
        detail = f"HTTP {status}：参数校验生效（非 5xx）"
    else:
        verdict, code = VERDICT_PASS, "VALIDATED"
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
        "fix": _fix_suggestion(code, mut, status) if verdict in (VERDICT_DEFECT, VERDICT_FAIL, VERDICT_WARN) else "",
        "side_effect_protection": "transaction.atomic + set_rollback(True)",
        "leak_markers": leaks,
    }
    if leaks and verdict == VERDICT_DEFECT:
        case["detail"] += "；响应同时泄露内部异常：" + ", ".join(leaks[:3])
        case["fix"] += (
            " 另：该响应把异常原文回传了客户端（"
            + ", ".join(leaks[:2])
            + "），按 R8 改为通用文案 + 服务端 logger.exception。"
        )
        case["rules"] = sorted(set(case["rules"] + ["R8"]))
    return case


def execute(client, case: ApiCase) -> dict:
    """执行一条 ApiCase，返回兼容 api-results.json 的 case dict。

    5xx 根因（R2）在探测失败时补进 case，避免 pytest 报告只剩一个状态码。
    """
    if case.kind == "mutation":
        return probe_mutation(client, case.entry, case.mutation or {})
    result = probe(client, case.entry, case.conversion_type)
    if result["verdict"] == VERDICT_FAIL:
        finding = dependency_check(result["response_excerpt"])
        if finding:
            result["root_cause"] = finding["conclusion"]
            result["dependency_finding"] = finding
    return result
