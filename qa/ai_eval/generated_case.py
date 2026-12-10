"""Validation for AI-generated API and UI case files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    """Load a generated case list and reject non-mapping entries early."""
    loaded = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        raise ValueError("generated case file must contain a list")
    if not all(isinstance(case, dict) for case in loaded):
        raise ValueError("every generated case must be a mapping")
    return loaded


def validate_cases(cases: list[dict[str, Any]]) -> list[str]:
    """Return actionable schema errors before a case reaches an executor."""
    issues: list[str] = []
    ids: set[str] = set()
    for index, case in enumerate(cases, start=1):
        prefix = f"case[{index}]"
        case_id = case.get("id")
        case_type = case.get("type")
        if not isinstance(case_id, str) or not case_id.strip():
            issues.append(f"{prefix} missing id")
        elif case_id in ids:
            issues.append(f"{prefix} duplicate id: {case_id}")
        else:
            ids.add(case_id)
        if case_type not in {"api", "ui"}:
            issues.append(f"{prefix} type must be api or ui")
        if not isinstance(case.get("title"), str) or not case["title"].strip():
            issues.append(f"{prefix} missing title")
        steps = case.get("steps")
        assertions = case.get("assertions")
        if not isinstance(steps, list) or not steps:
            issues.append(f"{prefix} needs at least one step")
        if not isinstance(assertions, list) or not assertions:
            issues.append(f"{prefix} needs at least one assertion")
        if case_type == "api":
            if case.get("method") not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                issues.append(f"{prefix} invalid HTTP method")
            if not isinstance(case.get("path"), str) or not case["path"].startswith("/"):
                issues.append(f"{prefix} path must start with /")
            if not isinstance(case.get("request", {}), dict):
                issues.append(f"{prefix} request must be a mapping")
        if case_type == "ui":
            for step_index, step in enumerate(steps if isinstance(steps, list) else [], start=1):
                if not isinstance(step, dict) or step.get("action") not in {"select", "fill", "click", "assert"}:
                    issues.append(f"{prefix}.steps[{step_index}] invalid action")
                elif not isinstance(step.get("target"), str) or not step["target"].strip():
                    issues.append(f"{prefix}.steps[{step_index}] missing target")
    return issues
