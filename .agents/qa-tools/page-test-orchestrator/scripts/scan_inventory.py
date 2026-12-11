"""扫描一个页面，产出 inventory.json。

两路证据：
  静态 —— Django URLConf 全量路径、页面 view 的 render 模板、{% extends %} 继承链
          里所有 fetch('/...') 字面量（含 base.html 继承基座，死链在这里现形）
  运行时 —— Playwright 真实打开页面，监听同站 XHR/fetch 的响应与失败、console、
            DOM 主容器 / 自动发现的几何组 / 破图 / 文字截断

用法：
  PYTHONPATH= .venv311/bin/python scan_inventory.py --page /tools/pdf_converter/
"""

from __future__ import annotations

import argparse
import inspect
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

_TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_TOOLS / "page-test-orchestrator" / "scripts"))
from common import (  # noqa: E402
    BASE_URL,
    ROOT,
    VISUAL_SCRIPTS,
    cookie_for,
    login,
    now,
    out_dir,
    setup_django,
    slugify,
    write_json,
)

_FETCH_RE = re.compile(r"fetch\(\s*(['\"`])(/[^'\"`$\s]+)\1")
_METHOD_RE = re.compile(r"method\s*:\s*['\"](\w+)['\"]")
_EXTENDS_RE = re.compile(r"{%\s*extends\s+['\"]([^'\"]+)['\"]")
_RENDER_RE = re.compile(r"render\(\s*request\s*,\s*['\"]([^'\"]+)['\"]")

_READY_JS = r"""() => {
  const l = document.querySelector('#pageLoader, .page-loader, #preloader');
  if (l) {
    const s = getComputedStyle(l);
    if (s.display !== 'none' && s.visibility !== 'hidden' &&
        parseFloat(s.opacity || '1') > 0.02) return false;
  }
  return !!document.body && document.body.children.length > 3;
}"""

_SETTLE_JS = r"""() => new Promise((resolve) => {
  const done = () => requestAnimationFrame(() => requestAnimationFrame(resolve));
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(done, done);
  else done();
})"""

_MAIN_SELECTOR_JS = r"""() => {
  const visible = el => {
    const s = getComputedStyle(el), r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' &&
           parseFloat(s.opacity || '1') > 0.02 && r.width > 200 && r.height > 200;
  };
  const out = [];
  const els = Array.from(document.querySelectorAll('main, [class], [id]'))
                   .filter(visible)
                   .filter(el => el !== document.body && el !== document.documentElement)
                   .slice(0, 400);
  for (const el of els) {
    const tag = el.tagName.toLowerCase();
    const classes = (el.className || '').toString().trim().split(/\s+/).filter(Boolean);
    const sels = [];
    if (el.id) sels.push('#' + CSS.escape(el.id));
    for (const c of classes.slice(0, 3)) sels.push(tag + '.' + CSS.escape(c));
    for (const sel of sels) {
      let n = 0;
      try { n = document.querySelectorAll(sel).length; } catch (e) { continue; }
      if (n === 1) {
        const r = el.getBoundingClientRect();
        out.push({ sel, area: r.width * r.height });
        break;
      }
    }
  }
  out.sort((a, b) => b.area - a.area);
  return out.length ? out[0].sel : '';
}"""


def all_url_paths() -> list[str]:
    """从 Django URLConf 递归取出全部已注册路径，作为契约自检的权威依据。"""
    from django.urls import get_resolver

    out: list[str] = []

    def walk(patterns, prefix: str) -> None:
        for p in patterns:
            try:
                if hasattr(p, "url_patterns"):
                    walk(p.url_patterns, prefix + str(p.pattern))
                else:
                    out.append("/" + (prefix + str(p.pattern)).lstrip("/"))
            except Exception:
                continue

    walk(get_resolver().url_patterns, "")
    return sorted(set(out))


def page_template(page: str) -> str | None:
    """从页面 view 源码反查 render 的模板名；失败则按 slug 猜。"""
    from django.urls import resolve

    try:
        match = resolve(page)
    except Exception:
        return None
    func = match.func
    for _ in range(6):
        func = getattr(func, "__wrapped__", func)
    try:
        source = inspect.getsource(func)
    except Exception:
        source = ""
    found = _RENDER_RE.search(source)
    if found:
        return found.group(1)
    slug = slugify(page)
    candidates = sorted((ROOT / "templates" / "tools").glob(f"{slug}*.html"))
    return f"tools/{candidates[0].name}" if candidates else None


def template_chain(template: str | None) -> list[str]:
    """沿 {% extends %} 追到继承基座，base.html 里藏的 fetch 才不会漏。"""
    chain: list[str] = []
    current, seen = template, set()
    while current and current not in seen:
        seen.add(current)
        chain.append(current)
        path = ROOT / "templates" / current
        if not path.exists():
            break
        text = path.read_text(encoding="utf-8", errors="replace")
        found = _EXTENDS_RE.search(text)
        current = found.group(1) if found else None
    return chain


def scan_template(relative: str) -> list[dict]:
    path = ROOT / "templates" / relative
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    results: list[dict] = []
    for match in _FETCH_RE.finditer(text):
        endpoint = match.group(2)
        tail = text[match.end() : match.end() + 700]
        method_match = _METHOD_RE.search(tail)
        method = method_match.group(1).upper() if method_match else "GET"
        line = text[: match.start()].count("\n") + 1
        results.append(
            {
                "path": endpoint,
                "method": method,
                "source": f"templates/{relative}:{line}",
                "kind": "fetch",
            }
        )
    return results


def _wait_network_quiet(tab, requests: list, stable_rounds: int = 3, interval_ms: int = 500) -> None:
    """请求数连续 stable_rounds 轮不变才认为网络安静（默认 1.5s 无新增）。"""
    last, stable = -1, 0
    for _ in range(20):
        if len(requests) == last:
            stable += 1
        else:
            stable = 0
        last = len(requests)
        if stable >= stable_rounds:
            return
        tab.wait_for_timeout(interval_ms)


def runtime_observe(page: str, sessionid: str) -> dict:
    """真实打开页面，收集网络与 DOM 事实。"""
    from playwright.sync_api import sync_playwright

    sys.path.insert(0, str(VISUAL_SCRIPTS))
    from probe import Profile, collect  # 复用视觉完整性工具箱，不重复造轮子

    requests: list[dict] = []
    failed: list[dict] = []
    console: list[str] = []
    page_errors: list[str] = []
    host = urlparse(BASE_URL).netloc
    profile = Profile(name="inventory", url=page)
    snapshot: dict = {}
    ready_error = ""

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        context.add_cookies([cookie_for(BASE_URL, sessionid)])
        tab = context.new_page()

        def on_response(response) -> None:
            try:
                request = response.request
                if urlparse(response.url).netloc == host and request.resource_type in ("xhr", "fetch"):
                    requests.append(
                        {
                            "path": urlparse(response.url).path,
                            "method": request.method,
                            "status": response.status,
                        }
                    )
            except Exception:
                pass

        tab.on("response", on_response)
        tab.on(
            "requestfailed",
            lambda req: failed.append({"url": req.url, "error": str(req.failure)}),
        )
        tab.on(
            "console",
            lambda msg: console.append(msg.text) if msg.type == "error" else None,
        )
        tab.on("pageerror", lambda err: page_errors.append(str(err)))
        tab.goto(BASE_URL + page, wait_until="domcontentloaded", timeout=60000)
        try:
            tab.wait_for_function(_READY_JS, timeout=15000)
        except Exception as exc:  # 不静默吞：记进 inventory
            ready_error = str(exc)[:200]
        tab.evaluate(_SETTLE_JS)
        # 等请求流真正安静下来再收尾：基座里的 feature-recommendation / 通知轮询
        # 是延迟触发的，只等 DOM ready 会漏抓 XHR，而漏抓会直接让契约少端点、
        # 少变异、少报缺陷（实测漏 1 条 XHR 就丢了 15 条变异和 2 个真实缺陷）。
        _wait_network_quiet(tab, requests)
        main_selector = tab.evaluate(_MAIN_SELECTOR_JS)
        try:
            snapshot = collect(tab, profile)
        except Exception as exc:
            snapshot = {"collect_error": str(exc)[:200]}
        browser.close()

    return {
        "requests": requests,
        "failed": failed,
        "console_errors": console,
        "page_errors": page_errors,
        "ready_error": ready_error,
        "main_selector": main_selector,
        "snapshot": snapshot,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True, help="页面路径，如 /tools/pdf_converter/")
    parser.add_argument("--name", default="", help="产物名，默认从 URL 推断")
    parser.add_argument("--out", default="", help="产物目录")
    args = parser.parse_args()

    slug = args.name or slugify(args.page)
    directory = out_dir(slug, args.out or None)
    setup_django()

    known_paths = all_url_paths()
    template = page_template(args.page)
    chain = template_chain(template)
    static_endpoints: list[dict] = []
    for item in chain:
        static_endpoints.extend(scan_template(item))
    deduped: dict[tuple, dict] = {}
    for endpoint in static_endpoints:
        key = (endpoint["path"], endpoint["method"], endpoint["source"])
        deduped.setdefault(key, endpoint)
    static_endpoints = list(deduped.values())

    sessionid, login_note = login()
    runtime = runtime_observe(args.page, sessionid)

    doc = {
        "generated_at": now(),
        "page": {"url": args.page, "name": slug, "base_url": BASE_URL},
        "login": {"method": login_note},
        "static": {
            "known_url_paths_count": len(known_paths),
            "known_url_paths_sample": [p for p in known_paths if p.startswith("/tools/api/pdf-converter")][:15],
            "page_template": template,
            "template_chain": chain,
            "endpoints": static_endpoints,
        },
        "runtime": runtime,
    }
    write_json(directory / "inventory.json", doc)

    print(f"[inventory] 页面           {args.page}")
    print(f"[inventory] view 模板       {template}")
    print(f"[inventory] 继承链          {' -> '.join(chain) or '(无)'}")
    print(f"[inventory] 静态 fetch 端点 {len(static_endpoints)} 条")
    print(f"[inventory] 运行时 XHR      {len(runtime['requests'])} 条，失败 {len(runtime['failed'])} 条")
    print(f"[inventory] console error   {len(runtime['console_errors'])} 条")
    main_container = (runtime.get("snapshot") or {}).get("mainContent") or {}
    print(f"[inventory] 主容器          {main_container.get('selector', '(未发现)')}")
    print(f"[inventory] 几何组          {(runtime.get('snapshot') or {}).get('discoveredGroupCount', 0)} 组")
    print(f"[inventory] -> {directory / 'inventory.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
