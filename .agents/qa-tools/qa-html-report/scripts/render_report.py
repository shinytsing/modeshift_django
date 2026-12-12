#!/usr/bin/env python3
"""把 pytest 的 JUnit 结果 + Allure 证据 + 需求规格 + 源码，渲染成一张好看且信息完整的 HTML 报告。

设计原则（改脚本前先读）：

1. **只做「读结果 + 排版」，不重跑测试、不调用模型、不起服务。**
   重跑有副作用，报告脚本应当可以在任意机器上对已有产物离线重放。
2. **零硬依赖**：只用标准库。PyYAML 可用时读规格 YAML，不可用时降级跳过并在报告里注明，
   不让「装不上包」变成「报告生成失败」。
3. **数据口径诚实**：每个测试集记录自己的 junit 路径 / 批次时间 / 主机名；不同批次不伪装成同一次运行。
   Allure 证据按「junit 批次时间窗口 + 用例名」匹配，匹配不到的就不显示，绝不拿历史结果顶替。
4. **模板与渲染分离**：template.html 是版式（CSS/JS/交互），本文件只负责产出 JSON 数据并注入。
   改样式改 template.html，改数据改这里，互不干扰。
5. **产物自包含**：CSS/JS 内联；图片附件复制到报告旁的 assets 目录并用相对路径引用，
   文本附件内联进 JSON。整目录拷走即可离线查看，无 CDN、无网络请求。

用法示例：

    python3 render_report.py \\
      --project "ModeShift 质量看板" \\
      --title "食物随机选择器 · API / UI 测试报告" \\
      --suite "API 接口自动化::api::qa_framework/reports/junit.xml" \\
      --suite "UI 浏览器自动化::ui::qa/artifacts/junit.xml" \\
      --allure-results qa/artifacts/allure-results \\
      --spec test-agent/spec/cases/REQ-001.yaml \\
      --spec test-agent/spec/cases/REQ-002.yaml \\
      --source-root qa --source-root qa_framework \\
      --coverage qa_framework/reports/coverage.xml \\
      --meta "浏览器=Google Chrome (headless)" --meta "BASE_URL=http://127.0.0.1:8000" \\
      --out qa/artifacts/report.html --assets qa/artifacts/report-assets --split
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import platform
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_TEMPLATE = HERE.parent / "assets" / "template.html"
VERSION = "1.0.0"

_STATUS_ORDER = ("passed", "failed", "error", "xfail", "skipped")
_PARAM_TAIL = re.compile(r"\[[^\]]*\]\s*$")
_REQ_ID = re.compile(r"(REQ-[A-Z0-9]+-\d+)")
_REQ_ID_UNDERSCORE = re.compile(r"(?:REQ|req)[_-](\d+)[_-](\d+)")
_AC_TOKEN = re.compile(r"AC[_-]?(\d+)", re.I)
_IMAGE_TYPES = {"image/png", "image/jpg", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"}
_VIDEO_TYPES = {"video/webm", "video/mp4"}
_VIDEO_EXTS = (".webm", ".mp4")
# pytest-playwright 把录屏放进 slugify(nodeid) 目录；中文函数名会被删、
# 下划线与连字符也不稳定。因此只取 test_ac8 -> "ac8" 这类 ASCII 锚点做关联。
_VIDEO_ANCHOR = re.compile(r"test[_-]?ac(\d+)", re.I)


# --------------------------------------------------------------------------- #
# JUnit
# --------------------------------------------------------------------------- #


def _clean_name(name: str) -> str:
    """去掉 pytest 参数化后缀 [chromium] / [REQ-001-01]。"""
    prev = None
    while prev != name:
        prev = name
        name = _PARAM_TAIL.sub("", name).strip()
    return name


def _display_name(name: str) -> str:
    clean = _clean_name(name)
    clean = re.sub(r"^test[_ ]", "", clean, flags=re.I)
    return clean.replace("_", " ").strip() or clean


def _parse_junit(path: Path) -> dict:
    root = ET.parse(path).getroot()
    suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
    if not suites:
        raise ValueError(f"{path}: 没有 testsuite 节点")

    timestamp = suites[0].get("timestamp") or ""
    hostname = suites[0].get("hostname") or ""
    duration = sum(float(s.get("time") or 0) for s in suites)
    cases: list[dict] = []

    for suite in suites:
        for tc in suite.findall("testcase"):
            name = tc.get("name") or ""
            classname = tc.get("classname") or ""
            child = next((c for c in tc if c.tag in {"failure", "error", "skipped"}), None)
            status = "passed"
            message, trace = "", ""
            if child is not None:
                message = (child.get("message") or "").strip()
                trace = (child.text or "").strip()
                if child.tag == "failure":
                    status = "failed"
                elif child.tag == "error":
                    status = "error"
                else:
                    ctype = (child.get("type") or "").lower()
                    status = "xfail" if "xfail" in ctype else "skipped"
            cases.append(
                {
                    "id": "",
                    "name": name,
                    "display": _display_name(name),
                    "classname": classname,
                    "module": classname.rsplit(".", 1)[-1] or "其他",
                    "status": status,
                    "time": float(tc.get("time") or 0),
                    "message": message,
                    "trace": trace,
                    "file": "",
                    "lineno": None,
                    "doc": "",
                    "source": "",
                    "markers": [],
                    "req_id": "",
                    "spec": None,
                    "allure": None,
                    "evidence": {"images": [], "texts": [], "videos": []},
                }
            )

    return {
        "junit": str(path),
        "timestamp": timestamp,
        "hostname": hostname,
        "duration": round(duration, 3),
        "cases": cases,
    }


def _timestamp_epoch(ts: str) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# 源码（AST）
# --------------------------------------------------------------------------- #


def _index_sources(roots: list[Path], classnames: list[str]) -> dict[str, dict]:
    """按 classname 反查测试文件，抽出每个测试函数的 doc / 源码 / markers / 行号。

    例：ui.test_food_randomizer_ui + root=qa -> qa/ui/test_food_randomizer_ui.py
        tests.api.test_x            + root=qa_framework -> qa_framework/tests/api/test_x.py
    """
    wanted: dict[str, Path] = {}
    for cn in set(classnames):
        rel = cn.replace(".", "/") + ".py"
        for root in roots:
            candidate = root / rel
            if candidate.is_file():
                wanted[cn] = candidate
                break

    index: dict[str, dict] = {}
    for cn, path in wanted.items():
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        lines = text.splitlines()
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test"):
                continue
            end = getattr(node, "end_lineno", None) or node.lineno
            snippet = "\n".join(lines[node.lineno - 1 : min(end, node.lineno + 55)])
            markers = []
            for dec in node.decorator_list:
                seg = ast.get_source_segment(text, dec) or ""
                m = re.search(r"pytest\.mark\.([\w]+)", seg)
                if m:
                    markers.append(m.group(1))
            index[f"{cn}::{node.name}"] = {
                "file": str(path),
                "lineno": node.lineno,
                "doc": (ast.get_docstring(node) or "").strip(),
                "source": snippet[:6000],
                "markers": markers,
            }
    return index


def _attach_source(cases: list[dict], index: dict[str, dict]) -> None:
    for c in cases:
        info = index.get(f"{c['classname']}::{_clean_name(c['name'])}")
        if not info:
            # 参数化用例名带 []，用前缀再试一次
            for key, val in index.items():
                if key.startswith(c["classname"] + "::") and _clean_name(c["name"]).startswith(key.split("::")[1][:12]):
                    info = val
                    break
        if info:
            c.update({k: info[k] for k in ("file", "lineno", "doc", "source", "markers")})


# --------------------------------------------------------------------------- #
# 需求规格（YAML，可选）
# --------------------------------------------------------------------------- #


def _load_specs(paths: list[Path]) -> tuple[list[dict], list[str]]:
    try:
        import yaml  # type: ignore
    except ImportError:
        return [], ["PyYAML 不可用：需求规格未加载，报告中的 AC / 步骤 / 断言信息为空"]

    specs: list[dict] = []
    notes: list[str] = []
    for p in paths:
        try:
            loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or []
        except Exception as exc:  # noqa: BLE001 - 规格文件坏不该让报告失败
            notes.append(f"规格文件读取失败：{p} ({exc})")
            continue
        if isinstance(loaded, dict):
            loaded = loaded.get("cases") or []
        for item in loaded:
            if isinstance(item, dict) and item.get("id"):
                item["_from"] = str(p)
                specs.append(item)
    return specs, notes


def _ac_set(text: str) -> set[str]:
    return {"AC-" + n for n in _AC_TOKEN.findall(text)}


def _match_spec(c: dict, specs: list[dict]) -> dict | None:
    """把用例关联到规格。

    优先级（越靠前越可信）：
    1. doc/name 里的精确用例 id（如 REQ-002-07），且该规格的 AC 与用例名里的 AC 相符
       —— 这样两条都覆盖 AC-9 的用例不会被错误地合并到同一条规格。
    2. 限定在同一 requirement 内做 AC 精确 / 交集匹配。
    3. name 里的 REQ_001_04 这类下划线 id。
    4. 全局 AC 匹配（兜底）。

    AC 匹配不上就返回 None：宁可显示「未关联规格」，也不把别的用例的验收标准贴过来。
    """
    haystack = f"{c['name']} {c['classname']}"
    acs = _ac_set(haystack)
    doc = c.get("doc") or ""
    id_match = _REQ_ID.search(f"{doc} {c['name']}")
    by_id = {s.get("id"): s for s in specs}

    hinted = by_id.get(id_match.group(1)) if id_match else None
    requirement = (hinted or {}).get("requirement") or ""
    if not requirement and id_match:
        requirement = "-".join(id_match.group(1).split("-")[:2])

    # 1) 精确 id + AC 相符
    if hinted and (not acs or acs & set(hinted.get("acceptance") or [])):
        return hinted

    # 2) 同需求范围内的 AC 匹配
    pool = [
        s for s in specs if (not requirement or s.get("requirement") == requirement or s.get("id", "").startswith(requirement))
    ]
    pool = [s for s in pool if s.get("type") in (None, "api" if "api" in c["classname"] else "ui")] or pool
    if acs:
        exact = [s for s in pool if set(s.get("acceptance") or []) == acs]
        if exact:
            return exact[0]
        overlap = [s for s in pool if acs & set(s.get("acceptance") or [])]
        if overlap:
            return max(overlap, key=lambda s: len(acs & set(s.get("acceptance") or [])))
        return None  # 该 AC 在规格里没有对应用例，保持「未关联」

    # 3) 下划线 id
    m2 = _REQ_ID_UNDERSCORE.search(c["name"])
    if m2:
        found = by_id.get(f"REQ-{m2.group(1)}-{m2.group(2)}")
        if found:
            return found
    # 4) 全局兜底
    if hinted:
        return hinted
    return None


def _attach_specs(cases: list[dict], specs: list[dict]) -> None:
    for c in cases:
        s = _match_spec(c, specs)
        if s:
            c["spec"] = {
                "title": s.get("title", ""),
                "priority": s.get("priority", ""),
                "acceptance": s.get("acceptance") or [],
                "page": s.get("page", ""),
                "source": s.get("source", ""),
                "steps": s.get("steps") or [],
                "assertions": s.get("assertions") or [],
                "request": s.get("request"),
                "expected": s.get("expected"),
                "spec_id": s.get("id"),
                "spec_file": s.get("_from", ""),
            }
            c["req_id"] = s.get("id", "")


# --------------------------------------------------------------------------- #
# Allure 证据
# --------------------------------------------------------------------------- #


def _load_allure(results_dir: Path) -> list[dict]:
    out = []
    for f in sorted(results_dir.glob("*-result.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        d["_path"] = str(f)
        out.append(d)
    return out


def _attach_allure(
    cases: list[dict],
    results: list[dict],
    suite: dict,
    results_dir: Path,
    assets_dir: Path,
    out_dir: Path,
) -> None:
    """按 junit 批次时间窗口 + 用例名匹配证据，避免把历史运行的截图挂到本次结果上。"""
    if not results:
        return
    start = _timestamp_epoch(suite.get("timestamp", ""))
    if start is None:
        return
    end = start + float(suite.get("duration") or 0) + 60
    window = [r for r in results if start - 5 <= (r.get("start") or 0) / 1000 <= end]
    if not window:
        return

    assets_dir.mkdir(parents=True, exist_ok=True)
    rel_assets = os.path.relpath(assets_dir, out_dir).replace(os.sep, "/")
    copied: dict[str, str] = {}

    for c in cases:
        key = _clean_name(c["name"])
        matched = [r for r in window if _clean_name(r.get("name") or "") == key]
        if not matched:
            matched = [r for r in window if (r.get("fullName") or "").endswith(key)]
        if not matched:
            continue
        r = max(matched, key=lambda x: x.get("start") or 0)

        labels = {l["name"]: l["value"] for l in (r.get("labels") or []) if l.get("name")}
        sd = r.get("statusDetails") or {}
        c["allure"] = {
            "name": r.get("name"),
            "status": r.get("status"),
            "duration_ms": (r.get("stop") or 0) - (r.get("start") or 0),
            "description": r.get("description") or "",
            "labels": labels,
            "parameters": r.get("parameters") or [],
            "steps": [{"name": s.get("name"), "status": s.get("status")} for s in (r.get("steps") or [])],
            "status_message": sd.get("message", ""),
            "trace": sd.get("trace", ""),
        }
        if r.get("description") and not c["doc"]:
            c["doc"] = r["description"]

        for a in r.get("attachments") or []:
            src = a.get("source") or ""
            atype = a.get("type") or ""
            aname = a.get("name") or "附件"
            src_path = results_dir / src
            is_image = atype in _IMAGE_TYPES or src.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp"))
            is_video = atype in _VIDEO_TYPES or src.lower().endswith(_VIDEO_EXTS)
            if is_image or is_video:
                if not src_path.is_file():
                    continue
                if src not in copied:
                    dest = assets_dir / Path(src).name
                    try:
                        shutil.copy2(src_path, dest)
                    except OSError:
                        continue
                    copied[src] = f"{rel_assets}/{dest.name}"
                if is_video:
                    c["evidence"]["videos"].append({"name": aname, "src": copied[src]})
                else:
                    c["evidence"]["images"].append({"name": aname, "src": copied[src]})
            else:
                try:
                    content = src_path.read_text(encoding="utf-8", errors="replace")[:8000]
                except OSError:
                    continue
                c["evidence"]["texts"].append({"name": aname, "type": atype or "text", "content": content})


def _video_anchor(text: str) -> str:
    m = _VIDEO_ANCHOR.search(text or "")
    return "ac" + m.group(1) if m else ""


def _attach_videos(
    cases: list[dict],
    video_dir: Path | None,
    assets_dir: Path,
    out_dir: Path,
) -> tuple[list[str], list[dict]]:
    """关联 pytest-playwright ``--video=on`` 产出的录屏。

    目录名是 ``slugify(nodeid)``，中文函数名被删、连接符不稳定，
    故按 ``ac8`` / ``ac10`` 这类 ASCII 锚点匹配。同一锚点下若有多条用例
    （例如 AC-8 的两个分支），共享该目录的全部片段并在名称里标注，
    不伪造「某条用例专属录屏」。未匹配的片段进证据画廊并写进口径说明。
    """
    notes: list[str] = []
    orphans: list[dict] = []
    if not video_dir or not video_dir.is_dir():
        return notes, orphans
    files = sorted(p for p in video_dir.rglob("*") if p.is_file() and p.suffix.lower() in _VIDEO_EXTS)
    if not files:
        return notes, orphans

    assets_dir.mkdir(parents=True, exist_ok=True)
    rel_assets = os.path.relpath(assets_dir, out_dir).replace(os.sep, "/")
    copied: dict[str, str] = {}
    total_bytes = 0

    for p in files:
        key = str(p.resolve())
        if key not in copied:
            safe_dir = re.sub(r"[^A-Za-z0-9_-]", "-", p.parent.name)[:48]
            dest = assets_dir / f"video-{safe_dir}-{p.name}"
            try:
                shutil.copy2(p, dest)
            except OSError:
                continue
            copied[key] = f"{rel_assets}/{dest.name}"
        src = copied[key]
        try:
            total_bytes += p.stat().st_size
        except OSError:
            pass

        anchor = _video_anchor(p.parent.name)
        targets = [c for c in cases if anchor and _video_anchor(c["name"]) == anchor]
        item = {
            "name": f"操作录屏 · {p.parent.name[:56]}",
            "src": src,
            "size_kb": round(p.stat().st_size / 1024),
        }
        if targets:
            for c in targets:
                c["evidence"]["videos"].append(dict(item))
            if len(targets) > 1:
                notes.append(
                    f"录屏目录 {p.parent.name[:40]} 命中 {len(targets)} 条同锚点用例，"
                    "片段为共享证据（pytest-playwright 目录名不含中文函数名，无法逐条区分）"
                )
        else:
            orphans.append(dict(item))
            notes.append(f"录屏 {p.parent.name[:40]} 未匹配到用例，已放入证据画廊")

    notes.append(
        f"录屏来源：{video_dir}（{len(files)} 个片段 / {total_bytes / 1024 / 1024:.1f} MiB），"
        "由 --video=on 在真实浏览器中录制"
    )
    return notes, orphans


_SCENARIO_LABELS = {
    "normal-page": "真实页面 · 正常态",
    "injected-blank": "反向注入 · 白屏",
    "injected-black": "反向注入 · 黑屏",
    "injected-misalign": "反向注入 · 坐标不齐",
    "injected-overflow": "反向注入 · 横向溢出",
    "injected-broken-image": "反向注入 · 破图",
}


def _load_visual_reports(paths: list[str], assets_dir: Path, out_dir: Path, notes: list[str]) -> dict:
    """读视觉完整性探针 / Midscene 的 JSON，把截图拷进 assets 改成相对路径。

    两类数据源：
    * ``engine=deterministic-playwright`` → ``scenarios``（QA 的几何+像素探针）
    * ``engine=midscene-ai-vision``       → ``checks``（语义视觉断言）

    关键口径：Midscene 的 ``status=skipped`` 表示**未验证**，报告里必须醒目
    标注，绝不能渲染成「通过」。
    """
    visual: dict = {
        "deterministic": {"status": "missing", "scenarios": [], "notes": []},
        "midscene": {"status": "missing", "checks": [], "notes": []},
    }
    rel_assets = os.path.relpath(assets_dir, out_dir).replace(os.sep, "/")

    def _copy_shot(raw: str | None, src_json: Path, prefix: str) -> str:
        if not raw:
            return ""
        p = Path(raw)
        if not p.is_absolute():
            p = src_json.parent / p
        if not p.is_file():
            return ""
        dest_name = f"visual-{prefix}-{p.name}"
        dest = assets_dir / dest_name
        # 无条件覆盖：同一场景重跑后截图内容可能变了但字节数恰好相同，
        # 用大小判断会留下上一批的旧画面。
        try:
            shutil.copy2(p, dest)
        except OSError:
            return ""
        return f"{rel_assets}/{dest_name}"

    for raw in paths:
        src = Path(raw)
        if not src.is_file():
            notes.append(f"视觉完整性报告不存在：{src}（对应检查未执行）")
            continue
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            notes.append(f"视觉完整性报告解析失败：{src} ({exc})")
            continue

        engine = data.get("engine") or ""
        if engine == "deterministic-playwright":
            scenarios = []
            for sc in data.get("scenarios") or []:
                shot = sc.get("screenshot") or ""
                stem = Path(shot).stem if shot else "unknown"
                findings = sc.get("findings") or []
                summary = sc.get("summary") or {}
                scenarios.append(
                    {
                        "name": _SCENARIO_LABELS.get(stem, stem),
                        "url": sc.get("url", ""),
                        "captured_at": sc.get("captured_at", ""),
                        "critical": summary.get("critical", 0),
                        "warning": summary.get("warning", 0),
                        "total": summary.get("total", len(findings)),
                        "pixel": sc.get("pixel") or {},
                        "screenshot": _copy_shot(shot, src, stem),
                        "findings": [
                            {
                                "code": f.get("code", ""),
                                "severity": f.get("severity", "info"),
                                "title": f.get("title", ""),
                                "detail": f.get("detail", ""),
                            }
                            for f in findings
                        ],
                    }
                )
            visual["deterministic"] = {
                "status": "verified" if scenarios else "missing",
                "generated_at": data.get("generated_at", ""),
                "source": str(src),
                "model_used": bool(data.get("model_used")),
                "scenarios": scenarios,
                "notes": ["零 VLM 依赖，DOM 几何 + Pillow 像素统计，结果可重复。"],
            }
        elif engine == "midscene-ai-vision":
            checks = []
            for c in data.get("checks") or []:
                shot = c.get("screenshot")
                if shot and not Path(shot).is_absolute():
                    shot = str(src.parent / shot)
                checks.append(
                    {
                        "id": c.get("id", ""),
                        "title": c.get("title", ""),
                        "type": c.get("type", "assert"),
                        "severity": c.get("severity", "warning"),
                        "prompt": c.get("prompt", ""),
                        "note": c.get("note"),
                        "status": c.get("status", "skipped"),
                        "reason": c.get("reason"),
                        "duration_ms": c.get("duration_ms", 0),
                        "screenshot": _copy_shot(shot, src, c.get("id", "check")),
                    }
                )
            visual["midscene"] = {
                "status": data.get("status", "missing"),
                "generated_at": data.get("generated_at", ""),
                "source": str(src),
                "model": data.get("model") or {},
                "skip_reason": data.get("skip_reason"),
                "checks": checks,
                "notes": data.get("notes") or [],
            }
        else:
            notes.append(f"未识别的视觉报告 engine={engine!r}：{src}")

    return visual


def _prune_assets(assets_dir: Path, doc: dict) -> int:
    """删掉本次报告未引用的历史附件。

    截图/录屏文件名带随机 hash，多次试跑会在 assets 里留下孤儿文件
    （实测 3 次试跑后 80 个文件里 45 个已不被引用、占 12 MiB）。
    每次渲染后按 doc 的引用集清理，保持目录可整包拷走且不膨胀。
    """
    if not assets_dir.is_dir():
        return 0
    referenced: set[str] = set()
    for s in doc.get("suites") or []:
        for c in s.get("cases") or []:
            for key in ("images", "videos"):
                for item in (c.get("evidence") or {}).get(key) or []:
                    if item.get("src"):
                        referenced.add(Path(item["src"]).name)
    for item in doc.get("orphan_videos") or []:
        if item.get("src"):
            referenced.add(Path(item["src"]).name)
    v = doc.get("visual") or {}
    for sc in (v.get("deterministic") or {}).get("scenarios") or []:
        if sc.get("screenshot"):
            referenced.add(Path(sc["screenshot"]).name)
    for c in (v.get("midscene") or {}).get("checks") or []:
        if c.get("screenshot"):
            referenced.add(Path(c["screenshot"]).name)
    removed = 0
    for f in assets_dir.iterdir():
        if f.is_file() and f.name not in referenced:
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
    return removed


# --------------------------------------------------------------------------- #
# 覆盖率
# --------------------------------------------------------------------------- #


def _parse_coverage(path: Path | None) -> dict | None:
    if not path or not path.is_file():
        return None
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    files = []
    for cls in root.iter("class"):
        fn = cls.get("filename") or ""
        try:
            rate = float(cls.get("line-rate") or 0)
        except ValueError:
            rate = 0.0
        files.append({"filename": fn, "rate": rate})
    files.sort(key=lambda f: f["rate"], reverse=True)
    try:
        line_rate = float(root.get("line-rate") or 0)
    except ValueError:
        line_rate = 0.0
    return {
        "line_rate": line_rate,
        "lines_covered": root.get("lines-covered", "—"),
        "lines_valid": root.get("lines-valid", "—"),
        "timestamp": datetime.fromtimestamp(int(root.get("timestamp") or 0) / 1000).astimezone().isoformat(timespec="seconds"),
        "files": [f for f in files if f["filename"]][:12],
        "source": str(path),
    }


# --------------------------------------------------------------------------- #
# 组装 + 渲染
# --------------------------------------------------------------------------- #


def _build_document(args: argparse.Namespace, suites: list[dict], notes: list[str], specs: list[dict]) -> dict:
    all_cases = [c for s in suites for c in s["cases"]]
    env = {
        "操作系统": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "Python": platform.python_version(),
        "报告渲染器": f"qa-html-report {VERSION} (stdlib only)",
        "Allure 结果目录": args.allure_results or "未提供",
        "需求规格文件": ", ".join(args.spec) or "未提供",
        "源码根目录": ", ".join(args.source_root) or "未提供",
    }
    for item in args.meta:
        if "=" in item:
            k, v = item.split("=", 1)
            env[k.strip()] = v.strip()

    total = len(all_cases)
    passed = sum(1 for c in all_cases if c["status"] == "passed")
    # 验收标准覆盖：规格里声明的 AC，有多少被本次至少一条用例关联。
    # 这是「需求→用例」的追溯口径，不是需求验收完成度，也不是代码覆盖率。
    spec_acs: set[str] = {a for s in specs for a in (s.get("acceptance") or [])}
    linked_acs: set[str] = {a for c in all_cases if c.get("spec") for a in (c["spec"].get("acceptance") or [])}
    ac_total, ac_covered = len(spec_acs), len(spec_acs & linked_acs)

    chips = [
        f"用例 {total} 条",
        f"通过 {passed}",
        f"通过率 {(passed / total * 100):.1f}%" if total else "通过率 —",
        f"测试集 {len(suites)} 个",
    ]
    chips += args.hero_chip or []

    return {
        "project": args.project,
        "title": args.title,
        "subtitle": args.subtitle,
        "eyebrow": args.eyebrow,
        "doc_title": args.doc_title or args.title,
        "hero_chips": chips,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "template": f"qa-html-report/template.html v{VERSION}",
        "suites": suites,
        "environment": env,
        "coverage": _parse_coverage(Path(args.coverage) if args.coverage else None),
        "ac_coverage": {"covered": ac_covered, "total": ac_total},
        "notes": notes
        + [
            "口径说明：「验收标准覆盖」= 规格中声明的 AC 被本次至少一条用例关联的比例，"
            "是需求→用例的追溯指标，不代表需求验收完成度，也不等于代码覆盖率。"
            f"本次 {total} 条用例中有 {sum(1 for c in all_cases if not c.get('spec'))} 条未关联规格（契约/探索性用例或规格中无对应条目），"
            "其卡片仍保留源码、耗时与执行证据。",
            "Allure 证据按「JUnit 批次时间窗口 + 用例名」匹配；窗口外的历史运行截图不会被挂到本次结果上。",
        ]
        + list(args.note or []),
    }


def _inject(template: Path, doc: dict) -> str:
    html = template.read_text(encoding="utf-8")
    payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    if html.count("%%DATA_JSON%%") != 1 or html.count("%%DOC_TITLE%%") != 1:
        raise ValueError("模板必须且只能有 1 个 %%DATA_JSON%% 与 1 个 %%DOC_TITLE%% 占位符")
    return html.replace("%%DOC_TITLE%%", escape(doc["doc_title"])).replace("%%DATA_JSON%%", payload)


def _write_report(template: Path, doc: dict, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_inject(template, doc), encoding="utf-8")
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Render a self-contained, detailed HTML QA report.")
    p.add_argument(
        "--suite",
        action="append",
        default=[],
        metavar="名称::api|ui::junit.xml",
        help="测试集，格式：显示名::类型::junit 路径；可重复",
    )
    p.add_argument("--allure-results", default="", help="allure-results 目录（可选）")
    p.add_argument("--spec", action="append", default=[], help="需求规格 YAML，可重复")
    p.add_argument("--source-root", action="append", default=[], help="测试源码根，用于 AST 提取，可重复")
    p.add_argument("--coverage", default="", help="coverage.py 的 coverage.xml（可选）")
    p.add_argument(
        "--visual-report",
        action="append",
        default=[],
        help="视觉完整性 JSON（可重复）：visual-integrity.json / visual-anomaly.json",
    )
    p.add_argument(
        "--video-dir",
        default="",
        help="pytest-playwright --output 目录，递归扫描 webm/mp4 并挂到用例",
    )
    p.add_argument("--meta", action="append", default=[], metavar="K=V", help="环境元数据，可重复")
    p.add_argument("--note", action="append", default=[], help="口径说明，可重复")
    p.add_argument("--hero-chip", action="append", default=[], help="Hero 区补充标签，可重复")
    p.add_argument("--project", default="QAToolBox 质量报告")
    p.add_argument("--title", default="API / UI 测试执行报告")
    p.add_argument("--subtitle", default="由 JUnit、Allure 证据、需求规格与测试源码汇总生成")
    p.add_argument("--eyebrow", default="TEST EXECUTION REPORT")
    p.add_argument("--doc-title", default="")
    p.add_argument("--template", default=str(DEFAULT_TEMPLATE))
    p.add_argument("--out", required=True, help="主报告输出路径")
    p.add_argument("--assets", default="", help="附件目录，默认输出路径旁的 report-assets")
    p.add_argument("--split", action="store_true", help="额外按测试集类型生成独立报告")
    p.add_argument(
        "--split-by-classname",
        action="store_true",
        help="把单个混合 junit 按 classname 拆成 API / UI 两个测试集（run_suite 全量运行时用）",
    )
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.suite:
        print("ERROR: 至少需要一个 --suite", file=sys.stderr)
        return 2

    out = Path(args.out).resolve()
    out_dir = out.parent
    assets = Path(args.assets).resolve() if args.assets else out_dir / "report-assets"
    template = Path(args.template).resolve()
    if not template.is_file():
        print(f"ERROR: 模板不存在 {template}", file=sys.stderr)
        return 2

    suites: list[dict] = []
    notes: list[str] = []
    for i, raw in enumerate(args.suite):
        bits = raw.split("::")
        if len(bits) != 3:
            print(f"ERROR: --suite 格式应为 名称::类型::路径，收到 {raw!r}", file=sys.stderr)
            return 2
        name, kind, jpath = bits[0].strip(), bits[1].strip().lower(), bits[2].strip()
        jp = Path(jpath)
        if not jp.is_file():
            print(f"ERROR: junit 文件不存在 {jp}", file=sys.stderr)
            return 2
        data = _parse_junit(jp)
        data.update({"id": f"s{i}", "name": name, "kind": kind if kind in {"api", "ui"} else "other"})
        suites.append(data)

    if args.split_by_classname:
        expanded: list[dict] = []
        for s in suites:
            groups: dict[str, list[dict]] = {"api": [], "ui": [], "other": []}
            for c in s["cases"]:
                cn = (c["classname"] or "").lower()
                if cn.startswith("ui.") or "/ui/" in cn or ".ui." in cn:
                    groups["ui"].append(c)
                elif "api" in cn or cn.startswith("tests."):
                    groups["api"].append(c)
                else:
                    groups["other"].append(c)
            for kind, label in (("api", "API 接口自动化"), ("ui", "UI 浏览器自动化"), ("other", "其他用例")):
                if not groups[kind]:
                    continue
                ns = dict(s)
                ns.update(
                    {
                        "id": f"{s['id']}-{kind}",
                        "name": label,
                        "kind": kind,
                        "cases": groups[kind],
                        "duration": round(sum(c["time"] for c in groups[kind]), 3),
                    }
                )
                expanded.append(ns)
        suites = expanded

    roots = [Path(r) for r in args.source_root]
    index = _index_sources(roots, [c["classname"] for s in suites for c in s["cases"]])
    specs, spec_notes = _load_specs([Path(p) for p in args.spec])
    notes += spec_notes
    results = _load_allure(Path(args.allure_results)) if args.allure_results else []

    for s in suites:
        _attach_source(s["cases"], index)
        _attach_specs(s["cases"], specs)
        _attach_allure(s["cases"], results, s, Path(args.allure_results), assets, out_dir)
        s["cases"].sort(
            key=lambda c: (_STATUS_ORDER.index(c["status"]) if c["status"] in _STATUS_ORDER else 9, c["module"], c["name"])
        )
        s["totals"] = {k: sum(1 for c in s["cases"] if c["status"] == k) for k in _STATUS_ORDER}

    all_cases = [c for s in suites for c in s["cases"]]
    video_notes, orphan_videos = _attach_videos(
        all_cases,
        Path(args.video_dir) if args.video_dir else None,
        assets,
        out_dir,
    )
    notes += video_notes

    visual = _load_visual_reports(args.visual_report, assets, out_dir, notes)
    doc = _build_document(args, suites, notes, specs)
    doc["orphan_videos"] = orphan_videos
    doc["visual"] = visual
    written = [_write_report(template, doc, out)]

    if args.split:
        stem, suffix = out.stem, out.suffix or ".html"
        for s in suites:
            sub = dict(doc)
            sub["suites"] = [s]
            sub["title"] = f"{s['name']} · {doc['title']}"
            sub["doc_title"] = f"{s['name']} 测试报告"
            sub["hero_chips"] = [
                f"用例 {len(s['cases'])} 条",
                f"通过 {s['totals']['passed']}",
                f"批次 {s['timestamp'] or '—'}",
            ] + (args.hero_chip or [])
            written.append(_write_report(template, sub, out_dir / f"{stem}-{s['kind']}{suffix}"))

    pruned = _prune_assets(assets, doc)
    total = sum(len(s["cases"]) for s in suites)
    passed = sum(s["totals"]["passed"] for s in suites)
    print(f"OK: {total} cases / {passed} passed / {len(written)} report(s)")
    for w in written:
        print(f"  {w}  ({w.stat().st_size / 1024:.1f} KB)")
    print(
        f"  assets: {assets} "
        f"({sum(1 for _ in assets.glob('*')) if assets.exists() else 0} files, "
        f"{pruned} stale removed)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
