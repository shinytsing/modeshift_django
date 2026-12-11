"""页面无关的视觉完整性探针（通用工具箱核心）。

## 和项目专属版的区别

`qa/ui/visual_integrity.py` 把 5 组选择器、主容器、loader 都写死在
food_randomizer 页面上。本模块把这些全部变成 **profile 配置**，并且：

* **自动发现几何组**：不给 `geometry_groups` 时，扫描页面上同 tag+class、
  同父容器、数量 3~24、尺寸合理的重复元素，自动作为「本应对齐」的卡片组。
  这是能用在新页面上的关键 —— 不需要先读一遍页面源码。
* **可配置就绪条件**：`ready.wait_until_hidden` / `wait_until_visible`，
  默认还会自动处理常见的全屏 loader（`#pageLoader` / `.page-loader`）。
* **已知噪声白名单**：`ignore_console` 正则过滤掉已知的死链/轮询报错，
  但过滤掉的内容会单独记进 `known_issues`，不悄悄吞掉。
* **输出兼容**：`engine=deterministic-playwright` + `scenarios[]`，
  可直接喂给 `.agents/qa-tools/qa-html-report/scripts/render_report.py --visual-report`。

不依赖 VLM、不依赖 pytest、不依赖 Django，只需要 Playwright + Pillow。
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from playwright.sync_api import Page

_TEST_OVERLAY_IDS = ("qa-error-mirror", "qa-defect-mirror")

# 采集脚本。groups 为 null 时自动发现；否则用 profile 指定的选择器。
_COLLECT_JS = r"""
(cfg) => {
  const overlayIds = ['qa-error-mirror', 'qa-defect-mirror'];
  const rect = (el) => {
    const r = el.getBoundingClientRect();
    return {x:r.x, y:r.y, w:r.width, h:r.height, right:r.right, bottom:r.bottom};
  };
  const isVisible = (el) => {
    if (overlayIds.includes(el.id)) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) < 0.05) return false;
    const r = rect(el);
    return r.w > 1 && r.h > 1;
  };
  const label = (el) => {
    const id = el.id ? '#' + el.id : '';
    const cls = (typeof el.className === 'string' && el.className.trim())
      ? '.' + el.className.trim().split(/\s+/).slice(0,2).join('.') : '';
    return (el.tagName || '?').toLowerCase() + id + cls;
  };
  const nodesOf = (sel) => {
    try { return Array.from(document.querySelectorAll(sel)).filter(isVisible); }
    catch (e) { return []; }
  };

  // --- 几何组：显式配置优先，否则自动发现重复卡片 ---
  let groupDefs = cfg.groups || null;
  if (!groupDefs) {
    const buckets = {};
    document.querySelectorAll('body *').forEach(el => {
      if (!isVisible(el) || overlayIds.includes(el.id)) return;
      if (typeof el.className !== 'string' || !el.className.trim()) return;
      const cls = el.className.trim().split(/\s+/).slice(0, 2).join('.');
      const key = (el.tagName || '').toLowerCase() + '.' + cls;
      (buckets[key] = buckets[key] || []).push(el);
    });
    groupDefs = {};
    Object.entries(buckets).forEach(([key, els]) => {
      if (els.length < 3 || els.length > 24) return;
      const parents = new Set(els.map(e => e.parentElement));
      if (parents.size > 3) return;                    // 同父才算一组，避免全站同 class 串味
      const rs = els.map(rect);
      if (rs.some(r => r.w < 30 || r.h < 20)) return; // 图标/小圆点不算卡片
      groupDefs['自动发现 ' + key] = {selector: key, nodes: els.map((n, i) => ({
        selector: label(n), text: (n.innerText || '').trim().slice(0, 40), ...rs[i]
      })), parentRects: Array.from(parents).filter(Boolean).map(rect)};
    });
  } else {
    const out = {};
    for (const [name, sel] of Object.entries(groupDefs)) {
      const ns = nodesOf(sel);
      const rs = ns.map(rect);
      const parents = [...new Set(ns.map(n => n.parentElement))].filter(Boolean);
      out[name] = {selector: sel, nodes: ns.map((n, i) => ({
        selector: label(n), text: (n.innerText || '').trim().slice(0, 40), ...rs[i]
      })), parentRects: parents.map(rect)};
    }
    groupDefs = out;
  }

  // 为每个组补上越界标记、重叠、间距统计
  const groupsOut = {};
  const overlaps = [];
  for (const [name, g] of Object.entries(groupDefs)) {
    const items = g.nodes || [];
    const pr = (g.parentRects || [])[0] || null;
    const enriched = items.map(i => ({
      ...i,
      outsideParent: pr ? (i.right > pr.right + 2 || i.bottom > pr.bottom + 2
                        || i.x < pr.x - 2 || i.y < pr.y - 2) : false,
      outsideViewport: i.right > innerWidth + 2 || i.x < -2,
    }));
    for (let a = 0; a < enriched.length; a++) {
      for (let b = a + 1; b < enriched.length; b++) {
        const A = enriched[a], B = enriched[b];
        const ow = Math.min(A.right, B.right) - Math.max(A.x, B.x);
        const oh = Math.min(A.bottom, B.bottom) - Math.max(A.y, B.y);
        if (ow > 4 && oh > 4) overlaps.push({group:name, a:A.selector, b:B.selector,
                                              overlapW:Math.round(ow), overlapH:Math.round(oh)});
      }
    }
    groupsOut[name] = {count: enriched.length, selector: g.selector, items: enriched};
  }

  const de = document.documentElement;
  const bodyText = ((document.body && document.body.innerText) || '').trim();
  const visibleEls = Array.from(document.body ? document.body.querySelectorAll('*') : []).filter(isVisible);
  const brokenImages = Array.from(document.images).filter(img => {
    if (overlayIds.includes(img.id)) return false;
    const src = (img.getAttribute('src') || '').trim();
    return src !== '' && img.complete && img.naturalWidth === 0;   // 空 src 是占位，不算破图
  }).map(img => ({selector: label(img), src: (img.getAttribute('src')||'').slice(0,200)}));
  const clippedText = visibleEls.filter(el => {
    if (el.children.length > 0) return false;
    const s = getComputedStyle(el);
    if (s.overflowX === 'visible') return false;
    return el.scrollWidth > el.clientWidth + 2 && (el.innerText||'').trim().length > 1;
  }).slice(0, 20).map(el => ({selector:label(el), text:(el.innerText||'').trim().slice(0,80),
                              scrollWidth:el.scrollWidth, clientWidth:el.clientWidth}));

  let mainContent = null;
  if (cfg.mainContainer) {
    const el = document.querySelector(cfg.mainContainer);
    if (el && isVisible(el)) mainContent = {selector: label(el), ...rect(el)};
  }
  if (!mainContent) {
    // 必须遍历候选找「第一个可见且尺寸够」的：querySelector 只取第一个，
    // 而第一个常常是 opacity:0 / 0×0 的 .container-fluid 或隐藏弹窗容器，
    // 会误报 MAIN_CONTENT_MISSING。
    const cand = Array.from(document.querySelectorAll(
      'main, #app, .container, [id*="container" i], [class*="container" i]'));
    const el = cand.find(e => { const r = rect(e); return isVisible(e) && r.w > 200 && r.h > 200; });
    if (el) mainContent = {selector: label(el), ...rect(el)};
  }

  return {
    url: location.href, title: document.title,
    viewport: {w:innerWidth, h:innerHeight, dpr:devicePixelRatio},
    scroll: {docWidth:de.scrollWidth, clientWidth:de.clientWidth,
             docHeight:de.scrollHeight, clientHeight:de.clientHeight},
    bodyTextLength: bodyText.length, bodyTextHead: bodyText.slice(0,200),
    visibleElementCount: visibleEls.length,
    background: {body:getComputedStyle(document.body||de).backgroundColor,
                 html:getComputedStyle(de).backgroundColor},
    brokenImages, clippedText, groups: groupsOut, overlaps, mainContent,
    discoveredGroupCount: Object.keys(groupsOut).length,
  };
}
"""

# 默认就绪：常见全屏 loader 隐藏 + 主容器可见 + 字体/两帧
_READY_JS = r"""
(cfg) => {
  if (!document.body || document.body.children.length < 3) return true; // 白屏注入直接放行
  const hiddenSelectors = (cfg.waitUntilHidden || []).concat(
    ['#pageLoader', '.page-loader', '#preloader', '.preloader', '#loading-overlay']);
  for (const sel of hiddenSelectors) {
    let el = null;
    try { el = document.querySelector(sel); } catch (e) { continue; }
    if (!el) continue;
    const s = getComputedStyle(el);
    if (s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.02) return false;
  }
  for (const sel of (cfg.waitUntilVisible || [])) {
    let el = null;
    try { el = document.querySelector(sel); } catch (e) { return false; }
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || r.width < 200 || r.height < 100) return false;
  }
  if (!cfg.waitUntilVisible || !cfg.waitUntilVisible.length) {
    const main = document.querySelector('main, #app, .container, [id*="container" i]');
    if (!main) return false;
    const r = main.getBoundingClientRect();
    if (r.width < 200 || r.height < 200) return false;
  }
  return true;
}
"""

_SETTLE_JS = r"""
() => new Promise((resolve) => {
  const done = () => requestAnimationFrame(() => requestAnimationFrame(resolve));
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(done, done);
  else done();
})
"""


@dataclass
class Profile:
    name: str
    url: str
    requires_auth: bool = True
    main_container: str = ""
    groups: dict[str, str] = field(default_factory=dict)
    wait_until_hidden: list[str] = field(default_factory=list)
    wait_until_visible: list[str] = field(default_factory=list)
    ignore_console: list[str] = field(default_factory=list)
    enabled_checks: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> "Profile":
        import yaml  # 仅在加载 profile 时需要

        d = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls(
            name=d.get("name") or Path(path).stem,
            url=d.get("url") or "/",
            requires_auth=bool(d.get("requires_auth", True)),
            main_container=d.get("main_container", "") or "",
            groups=d.get("geometry_groups") or {},
            wait_until_hidden=(d.get("ready") or {}).get("wait_until_hidden") or [],
            wait_until_visible=(d.get("ready") or {}).get("wait_until_visible") or [],
            ignore_console=d.get("ignore_console") or [],
            enabled_checks=d.get("checks") or [],
        )

    def to_js_cfg(self) -> dict:
        return {
            "groups": self.groups or None,
            "mainContainer": self.main_container or None,
            "waitUntilHidden": self.wait_until_hidden,
            "waitUntilVisible": self.wait_until_visible,
        }


@dataclass
class Finding:
    code: str
    severity: str
    title: str
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class AuditResult:
    profile: str
    url: str
    captured_at: str
    engine: str = "deterministic-playwright"
    model_used: bool = False
    snapshot: dict[str, Any] = field(default_factory=dict)
    pixel: dict[str, Any] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    known_issues: list[dict] = field(default_factory=list)
    screenshot: str = ""

    @property
    def critical(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "critical"]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["summary"] = {
            "total": len(self.findings),
            "critical": len(self.critical),
            "warning": sum(1 for f in self.findings if f.severity == "warning"),
            "info": sum(1 for f in self.findings if f.severity == "info"),
        }
        return d


def _pixel_stats(png: bytes) -> dict[str, Any]:
    from PIL import Image, ImageStat

    im = Image.open(io.BytesIO(png)).convert("RGB")
    small = im.resize((160, 100))
    gray = small.convert("L")
    st = ImageStat.Stat(gray)
    colors = small.getcolors(maxcolors=160 * 100) or []
    dom = max(colors, key=lambda c: c[0]) if colors else (0, (0, 0, 0))
    return {
        "size": list(im.size),
        "luma_mean": round(st.mean[0], 2),
        "luma_stddev": round(st.stddev[0], 2),
        "unique_colors": len(colors),
        "dominant_rgb": list(dom[1]),
        "dominant_ratio": round(dom[0] / 16000, 4),
        "rgb_mean": [round(v, 1) for v in ImageStat.Stat(small).mean],
    }


def wait_ready(page: Page, profile: Profile, timeout: int = 15000) -> None:
    try:
        page.wait_for_function(_READY_JS, arg=profile.to_js_cfg(), timeout=timeout)
    except Exception:
        pass  # 超时不掩盖问题，按当前状态判定
    try:
        page.evaluate(_SETTLE_JS)
    except Exception:
        pass


def collect(page: Page, profile: Profile) -> dict[str, Any]:
    return page.evaluate(_COLLECT_JS, profile.to_js_cfg())


def analyze(
    snapshot: dict, pixel: dict, diagnostics: dict[str, list[str]], profile: Profile
) -> tuple[list[Finding], list[dict]]:
    """返回 (findings, known_issues)。known_issues 是被白名单过滤掉的已知问题。"""
    findings: list[Finding] = []
    known: list[dict] = []
    enabled = set(profile.enabled_checks) or None  # 空 = 全部启用
    ignore = [re.compile(p, re.I) for p in profile.ignore_console]

    def on(code: str) -> bool:
        return enabled is None or code in enabled

    # --- 白屏 / 黑屏 ---
    text_len = snapshot.get("bodyTextLength", 0)
    luma, stddev = pixel.get("luma_mean", 128), pixel.get("luma_stddev", 99)
    flat = stddev < 9 and pixel.get("dominant_ratio", 0) > 0.9
    if on("BLANK_SCREEN") and flat and text_len < 60:
        kind = "白屏" if luma > 235 else ("黑屏" if luma < 20 else "纯色空屏")
        findings.append(
            Finding(
                "BLANK_SCREEN",
                "critical",
                f"疑似{kind}",
                f"截图近乎纯色（亮度均值 {luma}、标准差 {stddev}、主色占比 "
                f"{pixel.get('dominant_ratio')}），可见文本仅 {text_len} 字。",
                {"luma_mean": luma, "luma_stddev": stddev, "bodyTextLength": text_len},
            )
        )
    elif on("EMPTY_DOM") and text_len < 20 and snapshot.get("visibleElementCount", 0) < 5:
        findings.append(
            Finding(
                "EMPTY_DOM",
                "critical",
                "页面几乎没有可见内容",
                f"可见文本 {text_len} 字、可见元素 {snapshot.get('visibleElementCount')} 个。",
                {"bodyTextLength": text_len},
            )
        )

    # --- 横向溢出 ---
    scroll = snapshot.get("scroll", {})
    over = scroll.get("docWidth", 0) - scroll.get("clientWidth", 0)
    if on("HORIZONTAL_OVERFLOW") and over > 4:
        findings.append(
            Finding(
                "HORIZONTAL_OVERFLOW",
                "critical",
                "页面出现横向溢出",
                f"scrollWidth={scroll.get('docWidth')} 超出 clientWidth=" f"{scroll.get('clientWidth')} 共 {over}px。",
                dict(scroll),
            )
        )

    # --- 主内容 ---
    main, vp = snapshot.get("mainContent"), snapshot.get("viewport", {})
    if on("MAIN_CONTENT_MISSING") and not main:
        findings.append(
            Finding(
                "MAIN_CONTENT_MISSING",
                "critical",
                "主内容容器不可见",
                "找不到可见的 main / #app / .container / 配置的 main_container。",
                {},
            )
        )
    elif main and vp.get("h") and main.get("h", 0) < vp["h"] * 0.15:
        findings.append(
            Finding(
                "MAIN_CONTENT_TOO_SMALL",
                "warning",
                "主内容区高度异常偏小",
                f"{main.get('selector')} 高度仅 {round(main.get('h', 0))}px / 视口 {vp['h']}px。",
                main,
            )
        )

    # --- 重叠 ---
    if on("ELEMENT_OVERLAP"):
        for ov in snapshot.get("overlaps", []):
            findings.append(
                Finding(
                    "ELEMENT_OVERLAP",
                    "critical",
                    "同组元素发生重叠",
                    f"{ov['group']}：{ov['a']} 与 {ov['b']} 重叠 " f"{ov['overlapW']}×{ov['overlapH']}px。",
                    ov,
                )
            )

    # --- 坐标不齐（自动发现的组也适用） ---
    for name, group in (snapshot.get("groups") or {}).items():
        items = group.get("items") or []
        if len(items) < 2:
            continue
        ws, hs = [i["w"] for i in items], [i["h"] for i in items]
        if on("GROUP_SIZE_INCONSISTENT") and (max(ws) - min(ws) > 6 or max(hs) - min(hs) > 6):
            findings.append(
                Finding(
                    "GROUP_SIZE_INCONSISTENT",
                    "warning",
                    f"{name} 尺寸不一致",
                    f"宽度 {round(min(ws))}~{round(max(ws))}px、高度 "
                    f"{round(min(hs))}~{round(max(hs))}px，同组卡片本应同宽同高。",
                    {"group": name, "widths": [round(w) for w in ws]},
                )
            )
        rows: dict[int, list[float]] = {}
        for i in items:
            rows.setdefault(round(i["y"] / 12), []).append(i["y"])
        for tops in rows.values():
            if on("ROW_TOP_MISALIGNED") and len(tops) > 1 and max(tops) - min(tops) > 8:
                findings.append(
                    Finding(
                        "ROW_TOP_MISALIGNED",
                        "warning",
                        f"{name} 同一行顶边不齐",
                        f"同行卡片 top 偏差 {round(max(tops) - min(tops))}px。",
                        {"group": name, "tops": [round(t) for t in tops]},
                    )
                )
                break
        ordered = sorted(items, key=lambda i: (i["y"], i["x"]))
        gaps = [round(b["x"] - a["right"], 1) for a, b in zip(ordered, ordered[1:]) if abs(a["y"] - b["y"]) < 12]
        if on("GROUP_GAP_UNEVEN") and len(gaps) >= 2 and max(gaps) - min(gaps) > 10:
            findings.append(
                Finding(
                    "GROUP_GAP_UNEVEN",
                    "warning",
                    f"{name} 间距不均",
                    f"相邻间距 {gaps}px，差异 {round(max(gaps)-min(gaps))}px。",
                    {"group": name, "gaps": gaps},
                )
            )
        for i in items:
            if on("ELEMENT_OUT_OF_BOUNDS") and (i.get("outsideParent") or i.get("outsideViewport")):
                findings.append(
                    Finding(
                        "ELEMENT_OUT_OF_BOUNDS",
                        "warning",
                        f"{name} 元素越界",
                        f"{i['selector']} 超出父容器或视口 (x={round(i['x'])}, "
                        f"right={round(i['right'])}, viewport={vp.get('w')})。",
                        i,
                    )
                )
                break

    # --- 破图 / 文字截断 ---
    if on("BROKEN_IMAGE"):
        for img in snapshot.get("brokenImages", []):
            findings.append(
                Finding(
                    "BROKEN_IMAGE",
                    "critical",
                    "存在加载失败的图片",
                    f"{img['selector']} 的 src={img['src']!r} 未成功加载。",
                    img,
                )
            )
    if on("TEXT_CLIPPED"):
        for t in snapshot.get("clippedText", []):
            findings.append(
                Finding(
                    "TEXT_CLIPPED",
                    "warning",
                    "文字被容器裁切",
                    f"{t['selector']} 文本 {t['text']!r} 的 scrollWidth={t['scrollWidth']} "
                    f"> clientWidth={t['clientWidth']}。",
                    t,
                )
            )

    # --- 浏览器诊断（白名单过滤，但过滤项单独登记，不悄悄吞掉） ---
    # console error 要区分「JS 真报错」和「资源加载失败」：后者通常是
    # 外部 CDN / 网络不通（浏览器控制台文本只有 "Failed to load resource"，
    # 不带 URL），把它算成 critical 会让本地验收永远红，属于误报。
    def split_msgs(kind: str, msgs: list[str] | None = None) -> tuple[list[str], list[str]]:
        kept, ignored = [], []
        for m in (msgs if msgs is not None else diagnostics.get(kind) or []):
            (ignored if any(p.search(m) for p in ignore) else kept).append(m)
        return kept, ignored

    def emit(kind: str, code: str, title: str, sev: str, msgs: list[str]) -> None:
        if on(code) and msgs:
            findings.append(
                Finding(
                    code,
                    sev,
                    title,
                    f"共 {len(msgs)} 条，前 3 条：" + " | ".join(m[:160] for m in msgs[:3]),
                    {"count": len(msgs), "samples": msgs[:10]},
                )
            )

    for kind, code, title, sev in (
        ("pageerror", "JS_UNCAUGHT", "存在未捕获的页面异常", "critical"),
        ("requestfailed", "REQUEST_FAILED", "存在请求失败", "warning"),
    ):
        kept, ignored = split_msgs(kind)
        if ignored:
            known.append(
                {"kind": kind, "count": len(ignored), "samples": ignored[:5], "reason": "命中 profile.ignore_console 白名单"}
            )
        emit(kind, code, title, sev, kept)

    # 浏览器对每个资源加载失败会额外打印一条 *不带 URL* 的通用 console 文本
    # "Failed to load resource: net::ERR_*"；而 requestfailed 事件带 URL 和原因，
    # 且能吃 profile 白名单。若两条都记，同一事件会既算 warning 又算已知问题，
    # 白名单对 console 通道还会因缺 URL 而失效。这里在有 requestfailed 记录时
    # 丢弃冗余 console 文本，资源失败统一由信息更全的通道负责；没有该事件时
    # 仍保留降级 warning（防御不丢证据）。
    raw_console = list(diagnostics.get("console") or [])
    if diagnostics.get("requestfailed"):
        raw_console = [
            m for m in raw_console if "Failed to load resource" not in m and "net::ERR_" not in m
        ]
    console_kept, console_ignored = split_msgs("console", raw_console)
    if console_ignored:
        known.append(
            {
                "kind": "console",
                "count": len(console_ignored),
                "samples": console_ignored[:5],
                "reason": "命中 profile.ignore_console 白名单",
            }
        )
    js_errors = [m for m in console_kept if "Failed to load resource" not in m and "net::ERR_" not in m]
    resource_errors = [m for m in console_kept if m not in js_errors]
    emit("console", "JS_CONSOLE_ERROR", "控制台出现 error", "critical", js_errors)
    emit("console", "RESOURCE_LOAD_FAILED", "外部资源加载失败（多为 CDN / 网络）", "warning", resource_errors)

    if not findings:
        findings.append(
            Finding(
                "NO_ANOMALY",
                "info",
                "未发现视觉完整性异常",
                f"像素统计与 {snapshot.get('discoveredGroupCount', 0)} 组几何检查均通过；"
                f"可见文本 {text_len} 字、可见元素 {snapshot.get('visibleElementCount')} 个。",
                {"luma_stddev": stddev, "bodyTextLength": text_len},
            )
        )
    return findings, known


# --- 反向注入：证明探针真的能抓到异常 ------------------------------------- #
INJECTORS: dict[str, str] = {
    "blank": "() => { document.body.innerHTML=''; document.body.style.background='#ffffff'; }",
    "black": "() => { document.body.innerHTML=''; document.body.style.background='#000000'; }",
    "overflow": """() => { const d=document.createElement('div');
        d.style.cssText='position:absolute;left:0;top:0;width:5000px;height:20px;background:red';
        document.body.appendChild(d); }""",
    "broken_image": """() => { const i=document.createElement('img');
        i.src='/static/__visual_audit_missing__.png';
        i.style.cssText='width:120px;height:120px'; document.body.appendChild(i); }""",
    "misalign": """() => { const sel = %s;
        const ns=document.querySelectorAll(sel);
        if(ns[1]){ns[1].style.transform='translate(38px,26px)';ns[1].style.position='relative';}
        if(ns[2]) ns[2].style.width='180px'; }""",
}

EXPECTED = {
    "blank": "BLANK_SCREEN",
    "black": "BLANK_SCREEN",
    "overflow": "HORIZONTAL_OVERFLOW",
    "broken_image": "BROKEN_IMAGE",
    "misalign": "GROUP_SIZE_INCONSISTENT",
}


def inject(page: Page, kind: str, misalign_selector: str = ".type-card-modern") -> None:
    js = INJECTORS[kind]
    if "%s" in js:
        js = js % json.dumps(misalign_selector)
    page.evaluate(js)
    if kind == "broken_image":
        page.wait_for_timeout(600)


def run_probe(
    page: Page, profile: Profile, diagnostics: dict[str, list[str]] | None = None, screenshot_path: str | Path | None = None
) -> AuditResult:
    wait_ready(page, profile)
    snapshot = collect(page, profile)
    png = page.screenshot(type="png", full_page=False)
    pixel = _pixel_stats(png)
    findings, known = analyze(snapshot, pixel, diagnostics or {}, profile)
    shot = ""
    if screenshot_path:
        p = Path(screenshot_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(png)
        shot = str(p)
    return AuditResult(
        profile=profile.name,
        url=snapshot.get("url", ""),
        captured_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        snapshot=snapshot,
        pixel=pixel,
        findings=findings,
        known_issues=known,
        screenshot=shot,
    )


def write_json(results: list[AuditResult], profile: Profile, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "engine": "deterministic-playwright",
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "model_used": False,
                "profile": asdict(profile),
                "scenarios": [r.to_dict() for r in results],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return p
