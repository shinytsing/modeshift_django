"""HTTP contract tests for the conversational QA Agent entry point."""

import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase


class QaAgentApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="qa-agent-user", password="secret")
        self.client.force_login(self.user)

    def test_page_requires_login(self):
        self.client.logout()
        response = self.client.get("/tools/qa-agent/")
        self.assertEqual(response.status_code, 302)

    @patch("apps.tools.views.qa_agent_views.summarize")
    @patch("apps.tools.views.qa_agent_views.run_suite")
    def test_chat_runs_existing_api_suite_and_returns_evidence(self, run_suite, summarize):
        run_suite.return_value = {"environment": "local", "suite": "api", "exit_code": 0}
        summarize.return_value = {"status": "通过", "tests": 3, "failures": 0, "evidence": ["qa/artifacts/junit.xml"]}

        response = self.client.post(
            "/tools/api/qa-agent/",
            data=json.dumps({"message": "帮我跑接口测试"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["evidence"]["status"], "通过")
        run_suite.assert_called_once_with("local", "api", None)

    def test_production_request_is_limited_to_smoke(self):
        with patch("apps.tools.views.qa_agent_views.run_suite", return_value={"environment": "production", "suite": "smoke", "exit_code": 0}) as run_suite, patch(
            "apps.tools.views.qa_agent_views.summarize",
            return_value={"status": "通过", "tests": 1, "failures": 0, "evidence": []},
        ):
            response = self.client.post(
                "/tools/api/qa-agent/",
                data=json.dumps({"message": "检查线上是否健康", "base_url": "https://test.example.com"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        run_suite.assert_called_once_with("production", "smoke", "https://test.example.com")

    @patch("apps.tools.views.qa_agent_views._current_changes", return_value={"status": "通过", "files": ["apps/tools/views/qa_agent_views.py"]})
    @patch("apps.tools.views.qa_agent_views.summarize")
    @patch("apps.tools.views.qa_agent_views.run_suite")
    def test_release_check_reports_changed_files_and_local_result(self, run_suite, summarize, changes):
        run_suite.return_value = {"environment": "local", "suite": "all", "exit_code": 0}
        summarize.return_value = {"status": "通过", "tests": 8, "failures": 0, "evidence": ["qa/artifacts/junit.xml"]}

        response = self.client.post(
            "/tools/api/qa-agent/",
            data=json.dumps({"message": "帮我验收当前改动"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("本地发布验收", response.json()["response"])
        self.assertEqual(response.json()["evidence"]["changes"]["files"], ["apps/tools/views/qa_agent_views.py"])
        run_suite.assert_called_once_with("local", "all")
