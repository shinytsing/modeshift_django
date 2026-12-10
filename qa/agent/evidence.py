"""Convert existing QA artifacts into a small machine-readable evidence summary."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path


def summarize(artifact_dir: str | Path) -> dict[str, object]:
    root_dir = Path(artifact_dir)
    junit_path = root_dir / "junit.xml"
    if not junit_path.exists():
        return {"status": "未验证", "reason": "缺少 junit.xml", "evidence": []}

    root = ET.parse(junit_path).getroot()
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    if suite is None:
        return {"status": "未验证", "reason": "junit.xml 缺少 testsuite", "evidence": [str(junit_path)]}

    failures = int(suite.attrib.get("failures", "0")) + int(suite.attrib.get("errors", "0"))
    skipped = int(suite.attrib.get("skipped", "0"))
    summary = {
        "status": "阻断" if failures else "通过",
        "tests": int(suite.attrib.get("tests", "0")),
        "failures": failures,
        "skipped": skipped,
        "evidence": [str(junit_path)],
    }
    for path in (root_dir / "allure-results", root_dir / "playwright"):
        if path.exists():
            summary["evidence"].append(str(path))
    return summary


def write_summary(artifact_dir: str | Path, output_path: str | Path | None = None) -> Path:
    root_dir = Path(artifact_dir)
    destination = Path(output_path) if output_path else root_dir / "qa-agent-evidence.json"
    destination.write_text(json.dumps(summarize(root_dir), ensure_ascii=False, indent=2), encoding="utf-8")
    return destination
