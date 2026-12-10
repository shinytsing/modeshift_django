"""Small, auditable tools exposed to the conversational QA Agent."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .evidence import summarize
from .runner import run_suite

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = PROJECT_ROOT / "qa" / "artifacts"
PR_URL = re.compile(r"https?://github\.com/([^/]+)/([^/]+)/pull/(\d+)")


def inspect_worktree() -> dict[str, object]:
    """Read the current worktree without changing it."""
    status = subprocess.run(["git", "status", "--short"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=False)
    diff_stat = subprocess.run(["git", "diff", "--stat"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=False)
    if status.returncode or diff_stat.returncode:
        return {"status": "未验证", "reason": (status.stderr or diff_stat.stderr).strip() or "Git 命令失败"}
    return {"status": "通过", "files": [line for line in status.stdout.splitlines() if line], "diff_stat": diff_stat.stdout.strip()}


def inspect_github_pr(url: str) -> dict[str, object]:
    """Read public PR metadata and changed files, never write to GitHub."""
    match = PR_URL.fullmatch(url.strip())
    if not match:
        return {"status": "未验证", "reason": "请输入完整 GitHub Pull Request URL"}
    owner, repo, number = match.groups()
    endpoint = f"https://api.github.com/repos/{owner}/{repo}/pulls/{number}"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "modeshift-qa-agent"}
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urlopen(Request(endpoint, headers=headers), timeout=15) as response:  # nosec B310: fixed GitHub API host
            data = json.load(response)
        return {
            "status": "通过",
            "repository": f"{owner}/{repo}",
            "number": int(number),
            "title": data.get("title", ""),
            "state": data.get("state", ""),
            "merged": data.get("merged", False),
            "base": data.get("base", {}).get("ref", ""),
            "head": data.get("head", {}).get("ref", ""),
            "changed_files": data.get("changed_files", 0),
            "additions": data.get("additions", 0),
            "deletions": data.get("deletions", 0),
            "html_url": data.get("html_url", url),
        }
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        return {"status": "未验证", "reason": f"GitHub PR 读取失败：{exc}"}


def run_environment_smoke(environment: str, base_url: str | None = None) -> dict[str, object]:
    """Run the existing read-only smoke contract against a configured environment."""
    default_name = "QA_PRODUCTION_BASE_URL" if environment == "production" else "QA_TEST_BASE_URL"
    target = (base_url or os.getenv(default_name) or "").strip()
    if not target:
        return {"status": "未验证", "reason": "未配置 QA_TEST_BASE_URL，也没有提供测试环境地址"}
    result = run_suite(environment, "smoke", target)
    evidence = summarize(ARTIFACTS)
    return {"status": evidence.get("status", "未验证"), "run": result, "evidence": evidence}
