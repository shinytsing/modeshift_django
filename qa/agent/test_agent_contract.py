"""Contract tests for QA Agent permission and evidence boundaries."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from qa.agent.evidence import summarize
from qa.agent.policy import validate_suite


def test_production_rejects_stateful_suite():
    with pytest.raises(PermissionError, match="production only allows: smoke"):
        validate_suite("production", "e2e")


def test_test_environment_rejects_api_suite():
    with pytest.raises(PermissionError, match="test only allows: smoke"):
        validate_suite("test", "api")


def test_missing_junit_is_unverified(tmp_path: Path):
    result = summarize(tmp_path)
    assert result["status"] == "未验证"
    assert "junit.xml" in result["reason"]


def test_failed_junit_blocks_release(tmp_path: Path):
    (tmp_path / "junit.xml").write_text(
        '<testsuite tests="2" failures="1" errors="0" skipped="0"></testsuite>', encoding="utf-8"
    )
    result = summarize(tmp_path)
    assert result["status"] == "阻断"
    assert result["failures"] == 1
