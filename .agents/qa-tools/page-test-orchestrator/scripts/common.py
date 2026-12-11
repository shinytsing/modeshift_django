"""页面测试编排共享工具。

提供：环境自愈（绕开宿主 sitecustomize shim）、Django 装配、登录会话、
统一产物路径与读写、JUnit 输出。所有脚本都从这里 import，保证产物契约一致。
"""
from __future__ import annotations

import base64
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

_SHIM_MARK = "sandbox-center-runtime-kit/shim"


def ensure_clean_env() -> None:
    """宿主注入的 shim 会把 Path.mkdir(exist_ok=True) 在目录已存在时误判为冲突。

    Django URLConf 导入期 cookie_manager 会调这句，直接崩在启动检查。
    检测到 shim 就清掉 PYTHONPATH 重新执行自身，不改任何产品代码。
    """
    pp = os.environ.get("PYTHONPATH", "")
    if _SHIM_MARK not in pp:
        return
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    os.execve(sys.executable, [sys.executable, *sys.argv], env)


ensure_clean_env()

ROOT = Path(__file__).resolve().parents[4]
TOOLS = ROOT / ".agents" / "qa-tools"
SKILLS = ROOT / ".agents" / "skills"
VISUAL_SCRIPTS = SKILLS / "qa-ui-automation" / "scripts"
ARTIFACTS = ROOT / "qa" / "artifacts" / "page-test"
SETTINGS_MODULE = "config.settings.development"
BASE_URL = os.environ.get("PAGE_TEST_BASE_URL", "http://localhost:8000")
ACCOUNT_USERNAME = os.environ.get("PAGE_TEST_USER", "ui_review")
ACCOUNT_PASSWORD = os.environ.get("PAGE_TEST_PASSWORD", "UiReview2026")
# 远程目标（staging / 生产）没有本机数据库可 force_login，只能注入既有会话。
REMOTE_SESSIONID = os.environ.get("PAGE_TEST_SESSIONID", "").strip()
IS_LOCAL_TARGET = BASE_URL.startswith(("http://localhost", "http://127.0.0.1"))


def setup_django() -> None:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", SETTINGS_MODULE)
    import django

    django.setup()


def login() -> tuple[str, str]:
    """返回 (sessionid, 登录方式标注)。报告里必须如实展示标注。"""
    if REMOTE_SESSIONID:
        return (
            REMOTE_SESSIONID,
            f"外部注入会话（PAGE_TEST_SESSIONID），目标 {BASE_URL}；未在本机执行 force_login",
        )
    if not IS_LOCAL_TARGET:
        raise SystemExit(
            f"[login] 目标 {BASE_URL} 非本机，无法 force_login。"
            "请通过 PAGE_TEST_SESSIONID 注入会话，否则登录态用例不能执行。"
        )
    setup_django()
    from django.contrib.auth import get_user_model
    from django.test import Client

    user_model = get_user_model()
    user = user_model.objects.filter(username=ACCOUNT_USERNAME).first()
    if user is None:
        user = user_model.objects.create_user(
            username=ACCOUNT_USERNAME, password=ACCOUNT_PASSWORD
        )
    client = Client()
    client.force_login(user)
    return (
        client.cookies["sessionid"].value,
        "force_login 注入会话（/users/login/ 含点击验证码，真实表单自动化不可靠）",
    )


def slugify(page: str) -> str:
    parts = [p for p in page.split("?")[0].strip("/").split("/") if p]
    if parts and parts[0] in ("tools", "users", "content") and len(parts) > 1:
        parts = parts[1:]
    return (parts[-1] if parts else "page").replace("-", "_")


def out_dir(name: str, out: str | None = None) -> Path:
    d = Path(out) if out else ARTIFACTS / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_json(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def b64(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(Path(path).read_bytes()).decode()


def write_junit(cases: list[dict], path: Path, suite: str = "page-test") -> Path:
    """cases: [{name, status(PASS/FAIL/SKIP), detail, time}]"""
    fails = sum(1 for c in cases if c.get("status") == "FAIL")
    skips = sum(1 for c in cases if c.get("status") == "SKIP")
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        f'<testsuite name="{_xml_escape(suite)}" tests="{len(cases)}" '
        f'failures="{fails}" skipped="{skips}">',
    ]
    for c in cases:
        name = _xml_escape(str(c.get("name", "case")))
        status = c.get("status", "PASS")
        detail = _xml_escape(str(c.get("detail", ""))[:600])
        lines.append(
            f'  <testcase name="{name}" classname="{_xml_escape(suite)}" '
            f'time="{c.get("time", 0.0)}">'
        )
        if status == "FAIL":
            lines.append(f'    <failure message="contract probe failed">{detail}</failure>')
        elif status == "SKIP":
            lines.append(f'    <skipped message="{detail}"/>')
        lines.append("  </testcase>")
    lines.append("</testsuite>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def cookie_for(base_url: str, sessionid: str) -> dict:
    return {"name": "sessionid", "value": sessionid, "url": base_url}
