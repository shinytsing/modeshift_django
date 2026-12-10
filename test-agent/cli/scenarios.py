"""第 2 轮（前半）：从 explore 的路由清单里筛出「能当 UI 测试场景」的页面。

## 为什么单独做这一步

explore 扫出 808 条路由，绝大多数不能拿来做 UI 测试：
静态文件、DRF 的 API 端点、admin 内部页面、带参数的详情页……

直接把这 808 条丢给 LLM，它会写出一堆没法执行的用例。所以先按硬规则筛一遍，
让人和 LLM 都只面对「点开就能看到东西的页面」。

## 筛什么

留下：GET、无路径参数、非 API、非 admin、非静态、非登出/删除这类破坏性动作。
排除理由会写进产物，方便回头核对规则是否过严。

产物：
    qa/generated/scenarios/candidates.json   机器可读，喂给 gen
    qa/generated/scenarios/candidates.md     人看，review 用
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

# 破坏性 / 无意义的路径片段：登出、删除、支付、回调、静态资源
_DENY_PATTERNS = [
    (re.compile(r"logout|signout|注销|登出"), "登出类，调用即失效"),
    (re.compile(r"delete|remove|destroy"), "删除类，破坏数据"),
    (re.compile(r"pay|checkout|order"), "支付类，涉及真实事务"),
    (re.compile(r"callback|webhook|notify"), "回调类，依赖外部触发"),
    (re.compile(r"admin/"), "Django admin 内部页面"),
    (re.compile(r"__debug__|silk|debug-toolbar"), "调试工具页面"),
    (re.compile(r"captcha|verification-code"), "验证码，自动化不可控"),
    (re.compile(r"\.(css|js|png|jpg|jpeg|svg|ico|woff2?|map|txt|xml)$"), "静态资源"),
    # 以下是实测发现要收紧的：返回 JSON/文件、依赖外部 OAuth、调试动画页
    (re.compile(r"\.json$"), "返回 JSON 而非页面"),
    (re.compile(r"manifest\.json|service-worker|sw\.js"), "PWA 元数据，非页面"),
    (re.compile(r"oauth|sso|third-party"), "第三方 OAuth 流程，自动化不可控"),
    (re.compile(r"error-animation|animation-test|test-geek|demo-test"), "纯调试/演示页，非业务"),
    (re.compile(r"^metrics/|^status/|^ping/|^robots\.txt"), "运维探针，非页面"),
    (re.compile(r"^health/?$"), "健康检查返回 JSON，非页面"),
    (re.compile(r"^accounts/|^auth/"), "allauth 认证页，不属于业务功能"),
    (re.compile(r"^reports/"), "报告查看页，非业务功能"),
]

# 需要登录才有意义的页面（登录后才有内容，Mock 登录成本高，先标注出来）
_AUTH_HINT = re.compile(r"dashboard|management|profile|settings|我的|管理|account/")

# 路径里出现这些前缀，基本是接口而非页面
_API_PREFIX = re.compile(r"^(api/|.*/api/)")

# 真正的核心业务页：只有这些才给 P0
_CORE_PAGES = re.compile(
    r"^(|testing-learning/|testing-dashboard/|resume-3d/|tools/)$"
)


@dataclass
class Candidate:
    """一个候选 UI 场景。字段刻意保持扁平，方便直接序列化给 LLM。"""

    path: str
    url: str
    view: str
    app: str
    needs_auth: bool
    priority: str
    reason: str


@dataclass
class Rejected:
    path: str
    view: str
    reason: str


def parse_inventory(md_path: Path) -> list[dict]:
    """从 route-inventory.md 的「全量路由」表格里还原结构化路由。

    只依赖 explore 写出的固定格式：| `path` | `view` | kind | `app` |
    换别的格式就解析不出来——这是刻意的，宁可报错也不猜。
    """
    text = md_path.read_text(encoding="utf-8")
    section = text.split("## 全量路由", 1)
    if len(section) != 2:
        raise ValueError(f"{md_path} 缺少「## 全量路由」小节，先跑 explore")

    rows: list[dict] = []
    row_re = re.compile(r"^\|\s*`([^`]*)`\s*\|\s*`([^`]*)`\s*\|\s*(\w+)\s*\|\s*`([^`]*)`\s*\|$")
    for line in section[1].splitlines():
        m = row_re.match(line.strip())
        if m:
            path, view, kind, app = m.groups()
            rows.append({"path": path, "view": view, "kind": kind, "app": app})
    if not rows:
        raise ValueError(f"{md_path} 的全量路由表解析为空，检查格式是否被改动")
    return rows


def classify(row: dict, base: str) -> tuple[Candidate | None, Rejected | None]:
    """单条路由的判定。返回 (候选, None) 或 (None, 排除原因)。"""
    path = row["path"].strip()
    view = row["view"]
    app = row["app"]

    # 1) 带路径参数的一律先排除：没有真实 ID 就没法点开
    if "<" in path or "(" in path or re.search(r":[a-z_]+>", path):
        return None, Rejected(path, view, "含路径参数，缺真实 ID 无法访问")

    # 2) API 路由
    if _API_PREFIX.match(path) or "api" in app.lower():
        return None, Rejected(path, view, "API 端点，不属于 UI 场景")

    # 3) 明确的黑名单
    lowered = path.lower()
    for pattern, reason in _DENY_PATTERNS:
        if pattern.search(lowered):
            return None, Rejected(path, view, reason)

    # 4) 只留普通页面视图，排除 viewset
    if row["kind"] == "viewset":
        return None, Rejected(path, view, "viewset，通常是接口")

    needs_auth = bool(_AUTH_HINT.search(lowered))
    if _CORE_PAGES.match(path):
        priority = "P0"
    elif not needs_auth:
        priority = "P1"
    else:
        priority = "P2"

    reason = "公开页面" if not needs_auth else "需要登录态"
    return Candidate(
        path=path,
        url=f"{base.rstrip('/')}/{path.lstrip('/')}",
        view=view,
        app=app,
        needs_auth=needs_auth,
        priority=priority,
        reason=reason,
    ), None


def build(inventory: Path, out_dir: Path, base: str, limit: int = 40) -> dict:
    """跑完整个筛选，写两份产物，返回统计。"""
    rows = parse_inventory(inventory)
    candidates: list[Candidate] = []
    rejected: list[Rejected] = []

    for row in rows:
        cand, rej = classify(row, base)
        if cand:
            candidates.append(cand)
        elif rej:
            rejected.append(rej)

    # P0 优先、其次 P1、最后 P2；同级按路径长度（浅层页面先测）
    order = {"P0": 0, "P1": 1, "P2": 2}
    candidates.sort(key=lambda c: (order[c.priority], c.path.count("/"), c.path))
    candidates = candidates[:limit]

    out_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "base_url": base,
        "total_routes": len(rows),
        "candidate_count": len(candidates),
        "rejected_count": len(rejected),
        "candidates": [asdict(c) for c in candidates],
    }
    (out_dir / "candidates.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        "# 候选 UI 测试场景（自动筛选，请人工 review）",
        "",
        f"- 源清单路由数：**{len(rows)}**",
        f"- 筛出候选：**{len(candidates)}**",
        f"- 排除：**{len(rejected)}**",
        "",
        "## 为什么排除",
        "",
        "| 原因 | 数量 |",
        "| --- | --- |",
    ]
    from collections import Counter

    for reason, n in Counter(r.reason for r in rejected).most_common():
        lines.append(f"| {reason} | {n} |")

    lines += [
        "",
        "## 候选场景",
        "",
        "| 优先级 | 路径 | 视图 | 需登录 |",
        "| --- | --- | --- | --- |",
    ]
    for c in candidates:
        lines.append(
            f"| {c.priority} | `{c.path}` | `{c.view}` | {'是' if c.needs_auth else '否'} |"
        )

    (out_dir / "candidates.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    return payload
