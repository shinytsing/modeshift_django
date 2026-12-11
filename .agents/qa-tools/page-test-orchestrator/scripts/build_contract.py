"""结合需求生成契约，并做契约自检（有效性闸门）。

输入 inventory.json，产出：
  REQ-<slug>.md            反推需求文件（明确标注「反推，非原始 PRD」）
  contract-api.yaml        API 契约（每条带 source: 代码行 + AC）
  contract-ui.yaml         UI 契约（主容器 / 几何组 / 终态证据）
  contract-validation.json VALID / INVALID + 证据；INVALID 不派生用例

自检两条硬规则：
  API  path 必须能被 django.urls.resolve 解析 → 否则 DEAD_ENDPOINT / INVALID
  UI   selector 必须在真实页面命中且唯一可见 → 否则 INVALID
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

_TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_TOOLS / "page-test-orchestrator" / "scripts"))
from common import (  # noqa: E402
    BASE_URL,
    ROOT,
    cookie_for,
    login,
    now,
    out_dir,
    read_json,
    setup_django,
    slugify,
    write_json,
)

# 页面特征 → 必测项。这是编排器的选场景依据，两个 bug 已抽象成 R1 / R2。
DECISION_RULES = [
    {
        "id": "R1",
        "when": "页面或继承基座含 fetch 端点",
        "must": "页面级接口契约：逐个 resolve 验存在，防历史死链",
        "from_bug": "GET /content/api/announcements/ 404",
    },
    {
        "id": "R2",
        "when": "接口返回 5xx",
        "must": "接口依赖可用性：追动态 import / pyproject / 部署镜像 / 当前 venv",
        "from_bug": "POST /tools/api/pdf-converter/ 500（pdf2docx 未装）",
    },
    {
        "id": "R3",
        "when": "页面有主容器",
        "must": "主容器可见且唯一，无白屏 / 黑屏 / 内容缺失 / JS 异常",
        "from_bug": "白屏黑屏",
    },
    {
        "id": "R4",
        "when": "页面有重复卡片组",
        "must": "几何组无重叠、坐标对齐、无文字截断",
        "from_bug": "坐标不齐",
    },
    {
        "id": "R5",
        "when": "页面有 alert() 或错误提示",
        "must": "错误必须肉眼可见（DOM 镜像横幅），不能只靠截图后的断言",
        "from_bug": "alert 不在 DOM，截图拍不到",
    },
    {
        "id": "R7",
        "when": "端点 view 源码读取参数（GET / JSON body）",
        "must": "参数类型 / 边界 / 未知引用变异：非法输入应 4xx，不得 5xx 或静默回退",
        "from_bug": "BUG-F01 limit=abc 触发 500、BUG-F02 rating='5' 触发 500、BUG-F04 未知 session 静默回退",
    },
    {
        "id": "R8",
        "when": "接口返回错误响应",
        "must": "不得把异常原文 / 栈 / 内部路径回传客户端，应通用文案 + 服务端日志",
        "from_bug": "BUG-F05 500 响应泄露 int(...) 异常文本",
    },
    {
        "id": "R9",
        "when": "页面命中某端点族（如 /tools/api/food-randomizer/）",
        "must": "同族 URLConf 端点一并纳入契约，防止只覆盖页面 fetch 到的端点而漏测",
        "from_bug": "history / statistics 有缺陷但页面未 fetch，契约层曾完全漏掉",
    },
]

_READY_JS = r"""() => {
  const l = document.querySelector('#pageLoader, .page-loader, #preloader');
  if (l) {
    const s = getComputedStyle(l);
    if (s.display !== 'none' && s.visibility !== 'hidden' &&
        parseFloat(s.opacity || '1') > 0.02) return false;
  }
  return !!document.body && document.body.children.length > 3;
}"""


def derive_probe(item: dict) -> dict:
    """从 fetch 调用点附近的 FormData.append 代码反推探测参数。

    字面量字段直接记录值；变量字段标 <dynamic>，并把模板里所有
    xxx-to-yyy 字面量作为候选，供执行阶段逐条派生用例。
    """
    source = item.get("source", "")
    if "templates/" not in source or ":" not in source:
        return {"kind": "empty", "fields": {}, "type_candidates": []}
    relative, _, line_text = source.partition(":")
    relative = relative.replace("templates/", "", 1)
    path = ROOT / "templates" / relative
    if not path.exists():
        return {"kind": "empty", "fields": {}, "type_candidates": []}
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    try:
        line_no = int(line_text)
    except ValueError:
        line_no = 0
    near = "\n".join(lines[max(0, line_no - 25) : line_no + 45])
    fields: dict[str, str] = {}
    for name, value in re.findall(
        r"formData\.append\(\s*['\"](\w+)['\"]\s*,\s*([^)]*)\)", near
    ):
        literal = re.match(r"['\"]([^'\"]+)['\"]", value.strip())
        fields[name] = literal.group(1) if literal else "<dynamic>"
    candidates = sorted(set(re.findall(r"['\"]([a-z]+-to-[a-z]+)['\"]", text)))
    candidates.sort(key=lambda t: (not t.startswith("pdf-"), t))
    has_file = "file" in fields
    return {
        "kind": "multipart" if has_file else "form",
        "fields": fields,
        "type_candidates": candidates,
        "derived_from": source,
    }


# ---------------------------------------------------------------------------
# 代码分析层：把「读源码选场景」重新装回契约（R7 / R8 / R9）
# 早期版本只从页面 fetch 字面量派生端点 + 空载荷探测，导致 limit=abc、
# rating='5' 这类穿参缺陷完全落在视野外。这里改为读 view 源码派生变异场景。
# ---------------------------------------------------------------------------


def _urlconf_paths() -> list[str]:
    """枚举 URLConf 全量静态路径；跳过含 <converter> 的动态路径。"""
    setup_django()
    from django.urls import get_resolver

    found: list[str] = []

    def walk(patterns, prefix: str) -> None:
        for pattern in patterns:
            if hasattr(pattern, "url_patterns"):
                walk(pattern.url_patterns, prefix + str(pattern.pattern))
            else:
                found.append(prefix + str(pattern.pattern))

    walk(get_resolver().url_patterns, "/")
    return sorted({p for p in found if "<" not in p})


def _view_source(path: str) -> tuple[str, str, int]:
    """resolve 到 view，返回 (源码文本, 相对文件路径, 起始行号)。"""
    import inspect

    from django.urls import Resolver404, resolve

    try:
        # 解开 @csrf_exempt / @login_required 等装饰器，否则 inspect 会拿到
        # Django 的 wrapper 源码，修复意见里的文件与行号全是错的。
        func = inspect.unwrap(resolve(path).func)
        lines, start = inspect.getsourcelines(func)
        filename = inspect.getsourcefile(func) or ""
        try:
            rel = str(Path(filename).resolve().relative_to(ROOT))
        except (ValueError, TypeError):
            rel = filename
        return "".join(lines), rel, start
    except (Resolver404, OSError, TypeError):
        return "", "", 0


def _param_line(source: str, start: int, name: str) -> int:
    for offset, line in enumerate(source.splitlines(), start):
        if re.search(rf"""["']{re.escape(name)}["']""", line):
            return offset
    return start


def derive_mutations(path: str) -> list[dict]:
    """从 view 源码抽参数并派生变异场景。

    页面无关：参数名来自源码中的 request.GET / data.get 用法，
    变异类型由参数名语义与源码里的数值转换启发式决定，不写死任何页面字段。
    """
    source, rel, start = _view_source(path)
    if not source:
        return []

    numeric_get = set(
        re.findall(r"""int\(\s*request\.GET\.get\(\s*["'](\w+)["']""", source)
    )
    get_params = (
        set(re.findall(r"""request\.GET\.get\(\s*["'](\w+)["']""", source))
        | set(re.findall(r"""request\.GET\[\s*["'](\w+)["']\s*\]""", source))
        | numeric_get
    )
    json_params = set(re.findall(r"""data\.get\(\s*["'](\w+)["']""", source)) | set(
        re.findall(r"""\w+\s*=\s*data\.get\(\s*["'](\w+)["']""", source)
    )

    mutations: list[dict] = []

    def add(name: str, where: str, kind: str, value, note: str, rules: list[str]):
        mutations.append(
            {
                "id": f"M{len(mutations) + 1:02d}",
                "param": name,
                "where": where,
                "kind": kind,
                "value": value,
                "expect_status": [400, 404, 422],
                "note": note,
                "source": f"{rel}:{_param_line(source, start, name)}",
                "rules": rules,
            }
        )

    for name in sorted(get_params):
        line = f"{rel}:{_param_line(source, start, name)}"
        add(name, "get", "type_confusion", "not-a-number", "非法字符串应被校验为 400，不得冒泡成 500", ["R7", "R8"])
        add(name, "get", "boundary", -1, "越界值应有明确校验，不得 5xx", ["R7", "R8"])
        if name in numeric_get:
            add(name, "get", "boundary", 999999, "超大数值应有上限校验或分页保护", ["R7"])
    for name in sorted(json_params):
        add(name, "json", "type_confusion", "5", "字符串化的合法数值：检验是否做了类型而非仅值域判断", ["R7", "R8"])
        add(name, "json", "type_confusion", "not-a-number", "非法类型应有明确 400", ["R7", "R8"])
        lowered = name.lower()
        if "id" in lowered or "session" in lowered:
            add(name, "json", "unknown_ref", 99999999, "未知引用应 404，不得静默回退到最近记录", ["R7"])
        if any(k in lowered for k in ("rating", "score", "limit", "count", "page")):
            add(name, "json", "boundary", 0, "边界值应有明确响应", ["R7"])
    return mutations


def expand_endpoint_family(sources: list[dict]) -> list[dict]:
    """R9：把页面命中端点所在 URL 前缀族的其他端点纳入契约。

    /tools/api/food-randomizer/pure-random/ -> 同族 history / statistics / rate，
    后者有真实缺陷但页面未必 fetch，只扫页面字面量会整族漏测。
    """
    families = set()
    for item in sources:
        segments = item["path"].strip("/").split("/")
        # 只认「功能族」：/tools/api/food-randomizer/ 这类 >= 3 段前缀。
        # 像 /tools/api/ 这种通用前缀会把整站端点拉进来，必须排除。
        if len(segments) >= 4:
            families.add("/" + "/".join(segments[:-1]) + "/")
    if not families:
        return []

    existing = {(item["path"], item["method"]) for item in sources}
    per_family: dict[str, int] = {f: 0 for f in families}
    extras: list[dict] = []
    for path in _urlconf_paths():
        family = next(
            (
                f
                for f in families
                if path.startswith(f) and "/" not in path[len(f) :].strip("/") and path != f
            ),
            None,
        )
        if not family or per_family[family] >= 12:
            continue
        source, _, _ = _view_source(path)
        method = "POST" if "json.loads(request.body)" in source else "GET"
        if (path, method) in existing:
            continue
        existing.add((path, method))
        per_family[family] += 1
        extras.append(
            {
                "path": path,
                "method": method,
                "source": f"URLConf 同族端点派生 (R9)：{family}",
                "kind": "family",
            }
        )
    return extras


def build_api_contract(inventory: dict) -> dict:
    entries: list[dict] = []
    seen: set[tuple] = set()
    sources = list(inventory["static"]["endpoints"])
    for item in inventory["runtime"]["requests"]:
        sources.append(
            {
                "path": item["path"],
                "method": item["method"],
                "source": f"runtime XHR (status {item['status']})",
                "kind": "xhr",
            }
        )
    sources.extend(expand_endpoint_family(sources))
    for item in sources:
        key = (item["path"], item["method"], item["source"])
        if key in seen:
            continue
        seen.add(key)
        probe = derive_probe(item)
        probe["mutations"] = derive_mutations(item["path"])
        family = item.get("kind") == "family"
        rules = ["R1", "R2", "R7", "R8"] + (["R9"] if family else [])
        entries.append(
            {
                "id": f"API-{len(entries) + 1:02d}",
                "layer": "api",
                "path": item["path"],
                "method": item["method"],
                "auth": "required",
                "source": item["source"],
                "expect": {
                    "status_not_in": [404, 500, 502, 503, 504],
                    "mutation_no_5xx": True,
                    "no_exception_leak": True,
                    "note": "端点可用 + 非法参数不得 5xx/泄露异常（R1/R2/R7/R8）",
                },
                "probe": probe,
                "mutation_count": len(probe["mutations"]),
                "rules": rules,
            }
        )
    return {
        "version": 1,
        "page": inventory["page"]["url"],
        "generated_at": now(),
        "entries": entries,
    }


def derive_interaction(inventory: dict) -> dict:
    """从页面模板派生「网络异常分支 + 错误可见性」交互场景（R5/R6）。

    页面无关：端点取页面自身模板里的 POST fetch，触发按钮按 id / onclick 的
    动作词启发式选取（start/submit/generate/convert/random 或中文「开始/生成/转换」）。
    """
    chain = inventory["static"].get("template_chain") or []
    if not chain:
        return {}
    own = chain[0]
    own_name = Path(own).name
    path = ROOT / "templates" / own
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

    endpoints = [
        e
        for e in inventory["static"]["endpoints"]
        if e.get("method") == "POST" and own_name in (e.get("source") or "")
    ]
    trigger = ""
    match = re.search(
        r"""id=["']([\w-]*(?:start|submit|generate|convert|random)[\w-]*)["']""",
        text,
        re.I,
    )
    if match:
        trigger = "#" + match.group(1)
    else:
        match = re.search(
            r"""onclick=["']([\w]*?(?:start|submit|generate|convert|random)[\w]*)\s*\(""",
            text,
            re.I,
        )
        if match:
            trigger = f'[onclick^="{match.group(1)}("]'
    if not endpoints or not trigger:
        return {}
    return {
        "endpoint": endpoints[0]["path"],
        "trigger_selector": trigger,
        "source": f"templates/{own}（POST fetch + 动作按钮启发式）",
        "api_source": endpoints[0].get("source", ""),
    }


def build_ui_contract(inventory: dict) -> dict:
    snapshot = inventory["runtime"]["snapshot"] or {}
    groups = list((snapshot.get("groups") or {}).keys())
    selector = inventory["runtime"].get("main_selector") or ""
    clipped = snapshot.get("clippedText") or []
    entries = [
        {
            "id": "UI-01",
            "layer": "ui",
            "check": "main_container",
            "selector": selector,
            "expect": {"visible": True, "unique": True},
            "source": "runtime DOM 自动发现（唯一且可见的最大容器）",
            "rules": ["R3"],
        },
        {
            "id": "UI-02",
            "layer": "ui",
            "check": "geometry_alignment",
            "groups": groups,
            "expect": {"no_overlap": True, "row_top_aligned": True},
            "source": "runtime DOM 自动发现几何组",
            "rules": ["R4"],
        },
        {
            "id": "UI-03",
            "layer": "ui",
            "check": "text_clipped",
            "expect": {"max_clipped": 0},
            "observed_clipped": len(clipped),
            "source": "runtime DOM scrollWidth > clientWidth",
            "rules": ["R4"],
        },
        {
            "id": "UI-04",
            "layer": "ui",
            "check": "broken_image_and_js",
            "expect": {"broken_images": 0, "page_errors": 0},
            "source": "runtime console / pageerror / images",
            "rules": ["R3"],
        },
        {
            "id": "UI-05",
            "layer": "ui",
            "check": "terminal_screenshot",
            "expect": {"after_ready": True, "error_visible": True},
            "source": "qa/ui/conftest.py 证据规范",
            "rules": ["R5", "R6"],
        },
    ]
    interaction = derive_interaction(inventory)
    if interaction:
        entries.append(
            {
                "id": "UI-06",
                "layer": "ui",
                "check": "network_error_visible",
                "endpoint": interaction["endpoint"],
                "trigger_selector": interaction["trigger_selector"],
                "expect": {"dom_error_visible": True, "no_native_alert_only": True},
                "source": interaction["source"],
                "api_source": interaction["api_source"],
                "rules": ["R5", "R6"],
            }
        )
    return {
        "version": 1,
        "page": inventory["page"]["url"],
        "generated_at": now(),
        "main_selector": selector,
        "geometry_groups": groups,
        "entries": entries,
    }


def validate(api: dict, ui: dict, inventory: dict) -> dict:
    """闸门：只让依据成立的条目进入执行阶段。"""
    setup_django()
    from django.urls import Resolver404, resolve

    entries: list[dict] = []

    for item in api["entries"]:
        try:
            match = resolve(item["path"])
            status = "VALID"
            reason = "URLConf 可解析"
            evidence = f"view={match.func.__module__}.{getattr(match.func, '__name__', '?')}"
        except Resolver404:
            status = "INVALID"
            reason = "DEAD_ENDPOINT"
            evidence = "django.urls.resolve 抛 Resolver404；URLConf 全量路径中无匹配"
        except Exception as exc:  # 不吞异常，转为无效依据
            status = "INVALID"
            reason = "RESOLVE_ERROR"
            evidence = str(exc)[:220]
        entries.append(
            {
                "id": item["id"],
                "layer": "api",
                "target": f"{item['method']} {item['path']}",
                "source": item["source"],
                "status": status,
                "reason": reason,
                "evidence": evidence,
                "rules": item["rules"],
            }
        )

    sessionid, _ = login()
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", headless=True, args=["--no-sandbox"]
        )
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        context.add_cookies([cookie_for(BASE_URL, sessionid)])
        tab = context.new_page()
        tab.goto(
            BASE_URL + inventory["page"]["url"],
            wait_until="domcontentloaded",
            timeout=60000,
        )
        try:
            tab.wait_for_function(_READY_JS, timeout=15000)
        except Exception:
            pass

        for item in ui["entries"]:
            selector = item.get("selector") or ""
            if not selector:
                # 检查型条目：依据是可复用的确定性检查方法本身
                status, reason, evidence = (
                    "VALID",
                    "CHECK_METHOD",
                    "依据为确定性检查方法（probe / conftest），无外部定位依赖",
                )
            else:
                try:
                    locator = tab.locator(selector)
                    count = locator.count()
                    visible = locator.first.is_visible() if count else False
                    if count == 1 and visible:
                        status, reason = "VALID", "SELECTOR_UNIQUE_VISIBLE"
                        evidence = f"{selector} count=1 visible=True"
                    elif count == 0:
                        status, reason = "INVALID", "SELECTOR_NOT_FOUND"
                        evidence = f"{selector} count=0"
                    elif not visible:
                        status, reason = "INVALID", "SELECTOR_NOT_VISIBLE"
                        evidence = f"{selector} count={count} visible=False"
                    else:
                        status, reason = "INVALID", "SELECTOR_NOT_UNIQUE"
                        evidence = f"{selector} count={count}（不唯一）"
                except Exception as exc:
                    status, reason = "INVALID", "SELECTOR_ERROR"
                    evidence = str(exc)[:220]
            entries.append(
                {
                    "id": item["id"],
                    "layer": "ui",
                    "target": item["check"],
                    "source": item["source"],
                    "status": status,
                    "reason": reason,
                    "evidence": evidence,
                    "rules": item["rules"],
                }
            )
        browser.close()

    valid = [e for e in entries if e["status"] == "VALID"]
    invalid = [e for e in entries if e["status"] == "INVALID"]
    return {
        "generated_at": now(),
        "page": inventory["page"]["url"],
        "decision_rules": DECISION_RULES,
        "entries": entries,
        "summary": {
            "total": len(entries),
            "valid": len(valid),
            "invalid": len(invalid),
            "api_valid": len([e for e in valid if e["layer"] == "api"]),
            "ui_valid": len([e for e in valid if e["layer"] == "ui"]),
        },
        "api_valid_ids": [e["id"] for e in valid if e["layer"] == "api"],
        "ui_valid_ids": [e["id"] for e in valid if e["layer"] == "ui"],
        "invalid_details": invalid,
        "gate": "INVALID 条目不派生任何用例，仅在报告中单列并注明「依据不成立」",
    }


def build_req(inventory: dict, validation: dict, slug: str) -> str:
    static = inventory["static"]
    snapshot = inventory["runtime"]["snapshot"] or {}
    chain = " -> ".join(static["template_chain"]) or "(未定位)"
    dead = [e for e in validation["invalid_details"] if e["reason"] == "DEAD_ENDPOINT"]
    clipped = snapshot.get("clippedText") or []
    lines = [
        f"# REQ-{slug} — 页面测试需求（反推，非原始 PRD）",
        "",
        "> 本文件由 `page-test-orchestrator` 从代码 inventory 自动反推，",
        "> **不是**产品原始 PRD。AC 的依据是代码行与运行时事实，可追溯。",
        "",
        f"- 页面：`{inventory['page']['url']}`",
        f"- 登录：{inventory['login']['method']}",
        f"- view 模板：`{static['page_template']}`",
        f"- 继承链：`{chain}`",
        f"- 静态 fetch 端点：{len(static['endpoints'])} 条",
        f"- 运行时 XHR：{len(inventory['runtime']['requests'])} 条",
        f"- 自动发现几何组：{snapshot.get('discoveredGroupCount', 0)} 组",
        "",
        "**功能边界**",
        "",
        "页面自身功能 + 继承基座（base.html）注入的全局能力；不包含生产环境、",
        "不包含第三方服务真实送达、不包含 VLM 语义判定（当前无可用模型）。",
        "",
        "**验收标准 AC**",
        "",
        "| AC | 描述 | 类型 | 来源 | 对应契约 |",
        "|---|---|---|---|---|",
        "| AC-01 | 登录后页面可打开，主容器可见且唯一 | ui | runtime DOM | UI-01 |",
        "| AC-02 | 继承基座所有 fetch 端点在 URLConf 中存在 | api | base.html fetch 字面量 | API-* |",
        "| AC-03 | 页面自身 API 端点可用，不返回 404/5xx | api | 页面模板 fetch 字面量 | API-* |",
        "| AC-04 | 接口 5xx 时可追到依赖 / 动态 import 根因 | api | 决策表 R2 | API-* |",
        "| AC-05 | 几何组无重叠、无坐标错位、无文字截断 | ui | runtime DOM | UI-02/03 |",
        "| AC-06 | 无破图、无未捕获 JS 异常 | ui | console / pageerror | UI-04 |",
        "| AC-07 | 错误肉眼可见，截图在终态而非点击瞬间 | ui | qa/ui/conftest.py | UI-05 |",
        "",
        "**决策表命中**",
        "",
        "| 规则 | 触发条件 | 必测项 | 来源 bug |",
        "|---|---|---|---|",
    ]
    for rule in DECISION_RULES:
        lines.append(
            f"| {rule['id']} | {rule['when']} | {rule['must']} | {rule['from_bug']} |"
        )
    lines += [
        "",
        "**已发现偏差（自检阶段，非执行结论）**",
        "",
        "| 编号 | 现象 | 证据 |",
        "|---|---|---|",
        f"| D1 | {len(dead)} 个继承基座端点在 URLConf 中不存在 | "
        + ("; ".join(e["target"] for e in dead[:6]) or "无")
        + " |",
        f"| D2 | 运行时发现 {len(clipped)} 处文字截断 | "
        + ("; ".join(c["selector"] for c in clipped[:4]) or "无")
        + " |",
        "| D3 | 接口依赖可用性需在执行阶段探测（pdf2docx / PyMuPDF 告警） | 启动日志 |",
        "",
        "**诚实口径**",
        "",
        "契约自检只回答「依据是否成立」；端点行为是否正确由执行阶段回答。",
        "INVALID 不派生用例、不伪造通过。报告须区分：本地验证 / 第三方接受请求 /",
        "用户实际收到 / 生产验证。",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True)
    parser.add_argument("--name", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    slug = args.name or slugify(args.page)
    directory = out_dir(slug, args.out or None)
    inventory = read_json(directory / "inventory.json")

    api = build_api_contract(inventory)
    ui = build_ui_contract(inventory)
    validation = validate(api, ui, inventory)

    (directory / "contract-api.yaml").write_text(
        yaml.safe_dump(api, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    (directory / "contract-ui.yaml").write_text(
        yaml.safe_dump(ui, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    write_json(directory / "contract-validation.json", validation)
    (directory / f"REQ-{slug}.md").write_text(
        build_req(inventory, validation, slug), encoding="utf-8"
    )

    summary = validation["summary"]
    print(f"[contract] API 契约 {len(api['entries'])} 条 / UI 契约 {len(ui['entries'])} 条")
    print(
        f"[contract] 自检 VALID {summary['valid']} / INVALID {summary['invalid']} "
        f"(api {summary['api_valid']} / ui {summary['ui_valid']})"
    )
    for item in validation["invalid_details"]:
        print(f"[contract]   INVALID {item['id']} {item['target']} -> {item['reason']}")
    print(f"[contract] REQ-{slug}.md / contract-*.yaml / contract-validation.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
