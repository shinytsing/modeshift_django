"""Shared quality gates and file-backed case catalog for the AI test flow."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


_LOCK = threading.Lock()
_HEADING = re.compile(r"(?m)^###\s+((?:TC|AUTO)-[\w-]+)\s*[：:]\s*(\S.*?)\s*$")
_PLACEHOLDER = re.compile(r"此处省略|待补充|同上格式|未明确|\.\.\.|……")


def evaluate_case_document(content: str, required_terms: list[str] | None = None) -> dict[str, Any]:
    """Score the two document formats already produced by this project."""
    text = str(content or "")
    headings = list(_HEADING.finditer(text))
    issues: list[str] = []
    if not headings:
        return {"passed": False, "score": 0, "case_count": 0, "issues": ["没有识别到 TC-* 或 AUTO-* 用例"]}

    ids = [match.group(1) for match in headings]
    if len(ids) != len(set(ids)):
        issues.append("存在重复的用例 ID")
    for term in required_terms or []:
        if term and term not in text:
            issues.append(f"未覆盖必需概念：{term}")

    for index, heading in enumerate(headings):
        case_id = heading.group(1)
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        block = text[heading.end() : end]
        fields = ("测试场景", "前置条件", "测试步骤", "预期结果", "优先级", "测试类型")
        if case_id.startswith("AUTO-"):
            fields = ("执行通道", "前置条件", "测试步骤", "自动化断言")
        for field in fields:
            if not re.search(rf"(?m)^\*\*{field}\*\*\s*[：:]\s*\S", block):
                issues.append(f"{case_id} 缺少有效的{field}")
        if not re.search(r"(?m)^1[.、]\s*\S", block):
            issues.append(f"{case_id} 没有可执行的第 1 步")
        if case_id.startswith("TC-") and not re.search(r"\*\*优先级\*\*\s*[：:]\s*P[012]\b", block):
            issues.append(f"{case_id} 优先级不是 P0/P1/P2")
        if _PLACEHOLDER.search(block):
            issues.append(f"{case_id} 包含省略或待补充内容")

    score = max(0, 100 - len(issues) * 10)
    return {"passed": not issues, "score": score, "case_count": len(headings), "issues": issues}


def save_case_record(storage_dir: str | Path, *, content: str, requirement: str, model_id: str, quality: dict[str, Any]) -> str:
    """Persist a generated document atomically so it can be reviewed and reused."""
    directory = Path(storage_dir)
    directory.mkdir(parents=True, exist_ok=True)
    catalog = directory / "case_catalog.json"
    case_id = str(uuid.uuid4())
    record = {
        "id": case_id,
        "requirement": requirement,
        "model_id": model_id,
        "content": content,
        "quality": quality,
        "created_at": datetime.now().isoformat(),
    }
    with _LOCK:
        records: list[dict[str, Any]] = []
        if catalog.exists():
            try:
                loaded = json.loads(catalog.read_text(encoding="utf-8"))
                records = loaded if isinstance(loaded, list) else []
            except (OSError, json.JSONDecodeError):
                records = []
        records.append(record)
        temporary = catalog.with_suffix(".tmp")
        temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, catalog)
    return case_id


def evaluate_execution_report(report: dict[str, Any]) -> dict[str, Any]:
    """Apply the system gate to the existing declarative executor report."""
    summary = report.get("summary") if isinstance(report, dict) else None
    if not isinstance(summary, dict) or int(summary.get("total", 0)) < 1:
        return {"passed": False, "issues": ["没有执行到任何用例"]}
    issues: list[str] = []
    if int(summary.get("failed", 0)):
        issues.append(f"存在 {summary['failed']} 个执行失败用例")
    if int(summary.get("passed", 0)) < 1:
        issues.append("没有任何用例通过")
    return {"passed": not issues, "issues": issues}
