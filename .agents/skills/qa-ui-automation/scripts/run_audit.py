#!/usr/bin/env python3
"""本地登录后自动跑视觉完整性验收（页面无关）。

一条命令完成：检查服务 → 确保本地账号 → 建立登录态 → 打开目标页
→ 确定性探针检查 → 反向注入自验收 → 生成 JSON + 自包含 HTML 报告。

    .venv311/bin/python .agents/skills/qa-ui-automation/scripts/run_audit.py \
        --profile pdf_converter --self-test

产物（默认 qa/artifacts/visual-audit/）：
    <profile>.json        可喂给 qa-html-report 的 --visual-report
    <profile>-report.html 单文件报告（截图以 base64 内嵌，可直接分享）
    shots/*.png           证据截图

登录策略：默认用 Client.force_login 注入 sessionid —— 本仓库
/users/login/ 带点击验证码（captcha_type=click），首页登录框又是默认隐藏
弹窗，真实表单自动化不可靠。加 --try-form-login 才会尝试真实表单并在失败后
回退；报告里如实标注用了哪种，不假装走了表单。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from dataclasses import asdict
from datetime import datetime
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe import (  # noqa: E402
    EXPECTED,
    Profile,
    inject,
    run_probe,
    wait_ready,
    write_json,
)

HERE = Path(__file__).resolve().parent
TOOL_DIR = HERE.parent
PROJECT_ROOT = TOOL_DIR.parents[2]
PROFILE_DIR = TOOL_DIR / "assets" / "profiles"
TEMPLATE = TOOL_DIR / "assets" / "visual-audit-report.html"
DEFAULT_OUT = PROJECT_ROOT / "qa" / "artifacts" / "visual-audit"

_ALERT_MIRROR_JS = r"""
(() => {
  if (window.__qaAlertMirrorInstalled) return;
  window.__qaAlertMirrorInstalled = true;
  const native = window.alert;
  window.__qaAlerts = [];
  window.alert = function (msg) {
    window.__qaAlerts.push(String(msg));
    let el = document.getElementById('qa-error-mirror');
    if (!el) {
      el = document.createElement('div'); el.id = 'qa-error-mirror';
      el.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;'+
        'padding:12px 20px;background:#b42318;color:#fff;font:700 18px/1.4 sans-serif;'+
        'text-align:center;box-shadow:0 8px 24px rgba(0,0,0,.4)';
      document.body.appendChild(el);
    }
    el.textContent = '【测试证据 · 页面错误】' + String(msg);
    return native ? native.call(window, msg) : undefined;
  };
})();
"""


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="本地登录后自动跑 UI 视觉完整性验收")
    p.add_argument("--profile", default="pdf_converter", help="profile 名或 YAML 路径")
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--out", default=str(DEFAULT_OUT))
    p.add_argument("--username", default="ui_review")
    p.add_argument("--password", default="UiReview2026")
    p.add_argument("--self-test", action="store_true", help="反向注入坏状态验证探针有效性")
    p.add_argument("--headed", action="store_true", help="有头浏览器（调试用）")
    p.add_argument("--browser-channel", default="chrome")
    p.add_argument("--no-ensure-account", action="store_true", help="跳过创建/重置账号")
    p.add_argument(
        "--try-form-login",
        action="store_true",
        help="尝试真实登录表单；本仓库 /users/login/ 含点击验证码，默认直接注入会话",
    )
    p.add_argument("--timeout", type=int, default=20000)
    return p.parse_args()


def resolve_profile(name: str) -> Path:
    p = Path(name)
    if p.is_file():
        return p
    cand = PROFILE_DIR / f"{name}.yaml"
    if not cand.is_file():
        raise SystemExit(f"找不到 profile：{name}\n可用：" + ", ".join(x.stem for x in sorted(PROFILE_DIR.glob("*.yaml"))))
    return cand


def ensure_account(username: str, password: str) -> bool:
    """确保本地开发库里有可用的验收账号（不打印密码）。"""
    code = (
        "from django.contrib.auth import get_user_model; "
        f"U=get_user_model(); u,_=U.objects.get_or_create(username={username!r}, "
        "defaults={'is_active':True}); u.is_active=True; "
        f"u.set_password({password!r}); u.save(); print('ACCOUNT_OK')"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT / "qa_framework" / "tools" / "envfix")
    try:
        r = subprocess.run(
            [sys.executable, "manage.py", "shell", "-c", code],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"WARNING: 账号准备失败（{exc}），继续尝试登录")
        return False
    return "ACCOUNT_OK" in r.stdout


def force_login_sessionid(username: str) -> str:
    code = (
        "from django.test import Client; from django.contrib.auth import get_user_model; "
        f"u=get_user_model().objects.get(username={username!r}); c=Client(); "
        "c.force_login(u); print('SID='+c.cookies['sessionid'].value)"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT / "qa_framework" / "tools" / "envfix")
    r = subprocess.run(
        [sys.executable, "manage.py", "shell", "-c", code],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    for line in r.stdout.splitlines():
        if line.startswith("SID="):
            return line[4:].strip()
    raise RuntimeError(f"force_login 未拿到 sessionid：{r.stdout[-300:]} {r.stderr[-300:]}")


def try_form_login(page, base_url: str, target: str, username: str, password: str) -> bool:
    """走真实登录表单；成功判据是能直接打开需要登录的目标页。"""
    # 策略 0：标准登录页。首页 geekLoginFormElement 默认是隐藏弹窗（键盘快捷键
    # 唤起），直接 fill 会超时；/users/login/ 才有可见的 username/password 表单。
    try:
        page.goto(base_url + "/users/login/", wait_until="domcontentloaded", timeout=60000)
        page.locator('input[name="username"]:visible').first.fill(username, timeout=8000)
        page.locator('input[name="password"]:visible').first.fill(password, timeout=8000)
        try:
            page.locator('form button[type="submit"], form input[type="submit"]').first.click(timeout=6000)
        except Exception:
            page.locator('input[name="password"]:visible').first.press("Enter")
        page.wait_for_timeout(1800)
        page.goto(base_url + target, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(800)
        if "?next=" not in page.url and "/login" not in page.url.lower():
            print("  登录成功：/users/login/ 标准表单")
            return True
        print(f"  /users/login/ 提交后仍被重定向到 {page.url}")
    except Exception as exc:
        print(f"  /users/login/ 失败：{str(exc)[:110]}")

    try:
        page.goto(base_url + "/", wait_until="domcontentloaded", timeout=60000)
    except Exception as exc:
        print(f"  form login: 首页打开失败 {exc}")
        return False
    attempts = [
        (
            "form 内 name 定位",
            lambda: (
                page.locator("form").first.locator('input[name="username"]'),
                page.locator("form").first.locator('input[name="password"]'),
            ),
        ),
        (
            "可见 name 定位",
            lambda: (
                page.locator('input[name="username"]:visible').first,
                page.locator('input[name="password"]:visible').first,
            ),
        ),
        (
            "可见 type 定位",
            lambda: (page.locator('input[type="text"]:visible').first, page.locator('input[type="password"]:visible').first),
        ),
    ]
    for label, get in attempts:
        try:
            u, p = get()
            u.fill(username, timeout=6000)
            p.fill(password, timeout=6000)
            try:
                page.get_by_text("LOGIN", exact=False).first.click(timeout=6000)
            except Exception:
                p.press("Enter")
            page.wait_for_timeout(1800)
            page.goto(base_url + target, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(800)
            if "?next=" not in page.url and "/login" not in page.url.lower():
                print(f"  登录成功：{label}")
                return True
            print(f"  {label} 提交后仍被重定向到 {page.url}")
        except Exception as exc:
            print(f"  {label} 失败：{str(exc)[:110]}")
    return False


def render_html(doc: dict, out: Path) -> Path:
    html = TEMPLATE.read_text(encoding="utf-8")
    payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    if html.count("%%DATA%%") != 1 or html.count("%%TITLE%%") != 1:
        raise RuntimeError("报告模板占位符数量不对")
    html = html.replace("%%TITLE%%", escape(doc["profile"]["name"] + " · 视觉完整性验收"))
    html = html.replace("%%DATA%%", payload)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


def main() -> int:
    args = parse_args()
    base_url = args.base_url.rstrip("/")
    profile_path = resolve_profile(args.profile)
    profile = Profile.load(profile_path)
    out_dir = Path(args.out)
    shot_dir = out_dir / "shots"

    print(f"[1/6] 服务健康检查 {base_url}/health/")
    import urllib.request

    try:
        with urllib.request.urlopen(base_url + "/health/", timeout=8) as r:
            print(f"      HTTP {r.status}")
    except Exception as exc:
        print(f"ERROR: 本地服务不可达：{exc}\n先用 manage.py runserver 启动。")
        return 2

    if not args.no_ensure_account:
        print(f"[2/6] 确保本地账号存在：{args.username}")
        print("      " + ("OK" if ensure_account(args.username, args.password) else "跳过（可能已存在）"))
    else:
        print("[2/6] 跳过账号准备（--no-ensure-account）")

    from playwright.sync_api import sync_playwright

    print("[3/6] 启动浏览器并登录")
    diagnostics: dict[str, list[str]] = {"console": [], "pageerror": [], "requestfailed": []}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel=args.browser_channel,
            headless=not args.headed,
            args=["--no-sandbox"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        context.add_init_script(_ALERT_MIRROR_JS)
        page = context.new_page()
        page.on("console", lambda m: diagnostics["console"].append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: diagnostics["pageerror"].append(str(e)))
        page.on("requestfailed", lambda r: diagnostics["requestfailed"].append(f"{r.url} :: {r.failure}"))
        page.on("dialog", lambda d: d.accept())

        # 本仓库 /users/login/ 带点击验证码（captcha_type=click），真实表单
        # 自动化不可靠；首页登录框又是默认隐藏的弹窗。所以默认直接注入
        # 已登录会话 —— 目标页拿到的就是真实登录态，且报告里如实标注。
        login_method = "无需登录"
        form_ok = False
        if profile.requires_auth and args.try_form_login:
            print("      尝试真实登录表单（--try-form-login）")
            form_ok = try_form_login(page, base_url, profile.url, args.username, args.password)
        if profile.requires_auth:
            if form_ok:
                login_method = "真实登录表单"
            else:
                sid = force_login_sessionid(args.username)
                context.add_cookies([{"name": "sessionid", "value": sid, "url": base_url + "/"}])
                page.goto(base_url + profile.url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(800)
                login_method = "force_login 注入会话（登录表单含点击验证码，默认路径）"
        else:
            page.goto(base_url + profile.url, wait_until="domcontentloaded", timeout=60000)
        print(f"      登录方式：{login_method} | 当前 URL {page.url}")

        print("[4/6] 正常态视觉完整性探针")
        wait_ready(page, profile, args.timeout)
        normal = run_probe(
            page,
            profile,
            diagnostics,
            screenshot_path=shot_dir / "normal.png",
        )
        normal_png = Path(normal.screenshot).read_bytes() if normal.screenshot else b""
        print(
            f"      {len(normal.findings)} 项发现（critical {len(normal.critical)}）"
            f" / 自动发现 {normal.snapshot.get('discoveredGroupCount', 0)} 组几何"
        )

        results = [normal]
        scenarios = [
            {
                "name": f"{profile.name} · 正常态",
                **normal.to_dict(),
                "screenshot_b64": base64.b64encode(normal_png).decode() if normal_png else "",
            }
        ]
        self_test: list[dict] = []

        if args.self_test:
            print("[5/6] 反向注入自验收（证明探针不是恒返回正常）")
            misalign_sel = next(iter(profile.groups.values()), ".type-card-modern")
            for kind in ("blank", "black", "overflow", "broken_image", "misalign"):
                try:
                    page.reload(wait_until="domcontentloaded", timeout=60000)
                    wait_ready(page, profile, args.timeout)
                    inject(page, kind, misalign_sel)
                    r = run_probe(
                        page,
                        profile,
                        {},
                        screenshot_path=shot_dir / f"selftest-{kind}.png",
                    )
                    codes = [f.code for f in r.findings]
                    expected = EXPECTED[kind]
                    hit = expected if expected in codes else None
                    if kind == "misalign" and not hit:
                        geo = {"GROUP_SIZE_INCONSISTENT", "GROUP_GAP_UNEVEN", "ROW_TOP_MISALIGNED", "ELEMENT_OVERLAP"}
                        hit = next((c for c in codes if c in geo), None)
                    ok = hit is not None
                    self_test.append({"kind": kind, "expected": expected, "hit": hit, "ok": ok, "codes": codes})
                    results.append(r)
                    png = Path(r.screenshot).read_bytes() if r.screenshot else b""
                    scenarios.append(
                        {
                            "name": f"反向注入 · {kind}",
                            **r.to_dict(),
                            "screenshot_b64": base64.b64encode(png).decode() if png else "",
                        }
                    )
                    print(f"      {kind:14s} {'PASS' if ok else 'FAIL'}  {codes}")
                except Exception as exc:
                    self_test.append(
                        {
                            "kind": kind,
                            "expected": EXPECTED[kind],
                            "hit": None,
                            "ok": False,
                            "codes": [f"执行异常: {str(exc)[:120]}"],
                        }
                    )
                    print(f"      {kind:14s} FAIL  {str(exc)[:120]}")
        else:
            print("[5/6] 跳过反向自验收（加 --self-test 启用）")

        browser.close()

    print("[6/6] 生成产物")
    json_path = write_json(results, profile, out_dir / f"{profile_path.stem}.json")
    known = [k for r in results for k in r.known_issues]
    doc = {
        "profile": asdict(profile),
        "profile_file": str(profile_path.relative_to(PROJECT_ROOT)),
        "base_url": base_url,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "login": {"method_label": login_method, "username": args.username},
        "browser": f"Google Chrome ({args.browser_channel})" + (" · headed" if args.headed else " · headless"),
        "geometry_groups": len((normal.snapshot or {}).get("groups") or {}),
        "scenarios": scenarios,
        "self_test": self_test,
        "known_issues": known,
        "ignore_rules": profile.ignore_console,
    }
    html_path = render_html(doc, out_dir / f"{profile_path.stem}-report.html")

    critical = sum(len(r.critical) for r in results)
    failed_selftest = [t for t in self_test if not t["ok"]]
    print("\n=== 结论 ===")
    print(f"  页面：{profile.name} {profile.url}")
    print(f"  正常态：{len(normal.findings)} 项发现，critical {len(normal.critical)}")
    print(f"  反向自验收：{len(self_test) - len(failed_selftest)}/{len(self_test)} 通过")
    print(f"  已知问题（白名单过滤）：{len(known)} 类")
    print(f"  JSON  ：{json_path}")
    print(f"  报告  ：{html_path}")
    print(f"  截图  ：{shot_dir}")

    # 退出码只看「正常态缺陷」与「自验收失败」，已知问题不阻塞
    if normal.critical or failed_selftest:
        print("  EXIT=1（存在致命异常或自验收未通过）")
        return 1
    print("  EXIT=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
