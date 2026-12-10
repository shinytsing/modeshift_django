"""Contract tests for read-only QA Agent tools."""

from unittest.mock import patch

from qa.agent.tools import inspect_github_pr, run_environment_smoke


def test_github_pr_requires_a_full_url():
    result = inspect_github_pr("https://example.com/pr/1")
    assert result["status"] == "未验证"


def test_remote_smoke_requires_a_target(monkeypatch):
    monkeypatch.delenv("QA_TEST_BASE_URL", raising=False)
    result = run_environment_smoke("test")
    assert result == {"status": "未验证", "reason": "未配置 QA_TEST_BASE_URL，也没有提供测试环境地址"}


def test_remote_smoke_uses_the_existing_runner(monkeypatch):
    monkeypatch.setenv("QA_TEST_BASE_URL", "https://test.example.com")
    with patch("qa.agent.tools.run_suite", return_value={"exit_code": 0}), patch(
        "qa.agent.tools.summarize", return_value={"status": "通过", "tests": 2, "failures": 0}
    ):
        result = run_environment_smoke("test")
    assert result["status"] == "通过"
