"""Run only approved existing QA entry points and record execution metadata."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .policy import validate_suite

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def run_suite(environment: str, suite: str, base_url: str | None = None) -> dict[str, object]:
    validate_suite(environment, suite)
    command = [sys.executable, "-m", "qa.scripts.run_suite"]
    if suite != "all":
        command.append(f"--{suite}")
    run_environment = os.environ.copy()
    run_environment["QA_START_SERVER"] = "0" if environment != "local" else run_environment.get("QA_START_SERVER", "1")
    if base_url:
        run_environment["BASE_URL"] = base_url.rstrip("/")

    started = time.time()
    completed = subprocess.run(command, cwd=PROJECT_ROOT, env=run_environment, check=False)
    finished = time.time()
    artifact_dir = PROJECT_ROOT / "qa" / "artifacts"
    result = {
        "environment": environment,
        "suite": suite,
        "base_url": run_environment.get("BASE_URL", "http://127.0.0.1:8000"),
        "command": command,
        "started_at": started,
        "finished_at": finished,
        "exit_code": completed.returncode,
        "artifact_dir": str(artifact_dir),
    }
    (artifact_dir / "qa-agent-run.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
