"""Conversational QA Agent backed by the repository's existing QA runner."""

from __future__ import annotations

import json
import re
import logging
import os
from pathlib import Path

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from qa.agent.evidence import summarize
from qa.agent.runner import run_suite
from qa.agent.tools import inspect_github_pr, inspect_worktree, run_environment_smoke

from ..services.llm_service import get_llm_service

logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parents[3]
ARTIFACTS = PROJECT_ROOT / "qa" / "artifacts"




def _current_changes() -> dict[str, object]:
    return inspect_worktree()

def _is_release_check(message: str) -> bool:
    text = message.lower()
    return any(phrase in text for phrase in ("验收当前改动", "验收这次改动", "能不能上线", "是否能上线", "发布验收"))


def _release_check(message: str, base_url: str | None) -> tuple[str, dict[str, object]]:
    changes = _current_changes()
    result = run_suite("local", "all")
    evidence = summarize(ARTIFACTS)
    evidence["changes"] = changes
    if result.get("exit_code"):
        evidence["status"] = "阻断"
    if changes.get("status") != "通过":
        evidence["status"] = "未验证"
        evidence["reason"] = "无法读取当前 Git 改动"
    if evidence.get("status") == "通过":
        response = (
            f"当前改动已完成本地发布验收。Git 改动文件 {len(changes.get('files', []))} 个，"
            f"QA 检查 {evidence.get('tests', 0)} 个测试，失败 {evidence.get('failures', 0)} 个。"
            "本地检查通过，但线上 smoke 尚未验证。"
        )
    elif evidence.get("status") == "阻断":
        response = (
            f"当前改动被本地 QA 阻断。检查 {evidence.get('tests', 0)} 个测试，"
            f"失败或错误 {evidence.get('failures', 0)} 个。请查看失败证据。"
        )
    else:
        response = f"当前改动无法完成发布验收，状态为未验证。原因是 {evidence.get('reason', '证据不足')}。"
    return response, {"environment": "local", "suite": "all", "run": result, "evidence": evidence}


def _requested_suite(message: str) -> tuple[str, str] | None:
    text = message.lower()
    if not any(word in text for word in ("测试", "执行", "跑", "验证", "回归", "上线", "线上", "生产")):
        return None
    environment = "production" if any(word in text for word in ("线上", "生产", "公网")) else "test" if "测试环境" in text else "local"
    if "接口" in text or "api" in text:
        suite = "api" if environment == "local" else "smoke"
    elif "页面" in text or "ui" in text or "浏览器" in text:
        suite = "ui" if environment == "local" else "smoke"
    elif "完整" in text or "登录" in text or "流程" in text:
        suite = "e2e" if environment == "local" else "smoke"
    else:
        suite = "smoke" if environment != "local" else "api"
    return environment, suite


def _answer_from_evidence(message: str, evidence: dict[str, object]) -> str:
    status = evidence.get("status", "未验证")
    if status == "通过":
        return f"已执行 QA 检查，结果为通过。共检查 {evidence.get('tests', 0)} 个测试，失败 {evidence.get('failures', 0)} 个。证据在 {', '.join(evidence.get('evidence', []))}。"
    if status == "阻断":
        return f"QA 检查被阻断。共检查 {evidence.get('tests', 0)} 个测试，失败或错误 {evidence.get('failures', 0)} 个。请查看 {', '.join(evidence.get('evidence', []))}。"
    return f"当前无法确认结果，状态为未验证。原因是 {evidence.get('reason', '证据不足')}。"


@login_required
@require_http_methods(["GET"])
def qa_agent_page(request):
    default_base_url = os.getenv("QA_PRODUCTION_BASE_URL", "")
    return render(request, "tools/qa_agent.html", {"default_base_url": default_base_url})


@login_required
@require_http_methods(["POST"])
def qa_agent_api(request):
    try:
        payload = json.loads(request.body or "{}")
        message = str(payload.get("message", "")).strip()
        if not message:
            return JsonResponse({"success": False, "error": "请输入问题或测试指令"}, status=400)

        pr_match = re.search(r"https?://github\.com/[^\s]+/pull/\d+", message)
        if pr_match:
            pr = inspect_github_pr(pr_match.group(0))
            return JsonResponse({
                "success": True,
                "response": "已读取 GitHub PR 信息。" if pr.get("status") == "通过" else f"GitHub PR 尚未验证：{pr.get('reason', '未知原因')}",
                "action": {"tool": "inspect_github_pr", "result": pr},
                "evidence": [pr_match.group(0)],
            })

        if "测试环境" in message and any(word in message for word in ("验证", "检查", "跑", "测试")):
            smoke = run_environment_smoke("test", payload.get("base_url") or None)
            response = (
                f"测试环境 smoke 结果：{smoke.get('status')}。"
                if smoke.get("status") in {"通过", "阻断"}
                else f"测试环境尚未验证：{smoke.get('reason', '证据不足')}。"
            )
            return JsonResponse({"success": True, "response": response, "action": {"tool": "run_environment_smoke", "result": smoke}, "evidence": smoke.get("evidence", {})})

        if _is_release_check(message):
            response, action = _release_check(message, payload.get("base_url") or None)
            return JsonResponse({"success": True, "response": response, "action": action, "evidence": action["evidence"]})

        requested = _requested_suite(message)
        if requested:
            environment, suite = requested
            base_url = payload.get("base_url") or (os.getenv("QA_PRODUCTION_BASE_URL") if environment == "production" else None)
            result = run_suite(environment, suite, base_url)
            evidence = summarize(ARTIFACTS)
            response = _answer_from_evidence(message, evidence)
            return JsonResponse({
                "success": True,
                "response": response,
                "action": {"environment": environment, "suite": suite, "run": result},
                "evidence": evidence,
            })

        context = summarize(ARTIFACTS)
        prompt = (
            "你是项目 QA Agent。只根据给出的证据回答。没有证据就明确说未验证。"
            "回答要短，包含结论、证据和下一步。\n"
            f"当前 QA 证据：{json.dumps(context, ensure_ascii=False)}\n"
            f"用户问题：{message}"
        )
        response = get_llm_service().generate_content(prompt, max_tokens=1200)
        return JsonResponse({"success": True, "response": response, "evidence": context})
    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "请求格式不是有效 JSON"}, status=400)
    except PermissionError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=403)
    except Exception as exc:
        logger.exception("QA Agent request failed")
        return JsonResponse({"success": False, "error": f"QA Agent 执行失败：{exc}"}, status=500)
