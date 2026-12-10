"""视觉完整性探针：不依赖 VLM 的页面异常检测。

## 为什么需要这一层

用户要查的是「坐标不齐、白屏黑屏」这类**几何 / 渲染**异常。
Midscene 的 ``aiAssert`` 是视觉语言模型的语义判断：官方与行业实践都指出
模型对空间关系、数量、像素级对齐的判断是模糊的（见
``qa/midscene/README-视觉检查.md``）。把「坐标是否对齐」交给 VLM 会既慢又不稳。

所以这里用 Playwright + DOM 几何 + 像素统计做**确定性**检测：

============ ================================================ ==========
异常          判据                                             严重度
============ ================================================ ==========
白屏 / 黑屏   截图近乎纯色 + 页面可见文本极少                    critical
横向溢出      documentElement.scrollWidth > clientWidth        critical
元素重叠      关键元素两两 rect 交集超过阈值                    critical
坐标不齐      同一组卡片尺寸不一致 / 相邻间距不均 / 顶边不齐   warning
元素越界      关键元素超出父容器或视口                          warning
文字截断      scrollWidth > clientWidth 且溢出被裁切             warning
破图          img.complete && naturalWidth === 0                 critical
JS 异常       console error / pageerror / requestfailed         critical
============ ================================================ ==========

设计约束：

* **零第三方服务**：只用 Playwright + Pillow，离线可跑，结果可重复。
* **排除测试注入物**：``qa-error-mirror`` / ``qa-defect-mirror`` 是测试期
  注入的证据横幅，不能算进产品布局，否则重叠检测必然误报。
* **阈值保守宁可漏报也不误报**：作为门禁时，误报比漏报更贵。
* **反向可验收**：提供 ``inject_*`` 系列注入已知的坏状态，用来证明探针
  真的能抓到异常，而不是永远返回"一切正常"。
"""

from __future__ import annotations

import io
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from playwright.sync_api import Page

# 测试期注入的证据层，不参与产品布局评估
_TEST_OVERLAY_IDS = ("qa-error-mirror", "qa-defect-mirror")

# 需要做几何一致性检查的卡片组。同一组卡片理论上应当同宽同高、等间距、顶边对齐。
_GEOMETRY_GROUPS = {
    "餐种卡片": ".meal-option",
    "心情卡片": ".mood-option",
    "菜系卡片": ".cuisine-option",
    "价格卡片": ".price-option",
    "饮食禁忌卡片": ".restriction-option",
}

# 采集脚本：只读，不修改页面。返回纯 JSON 可序列化结构。
_COLLECT_JS = r"""
(groups) => {
  const overlayIds = ['qa-error-mirror', 'qa-defect-mirror'];
  const rect = (el) => {
    const r = el.getBoundingClientRect();
    return {x: r.x, y: r.y, w: r.width, h: r.height, right: r.right, bottom: r.bottom};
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
    const cls = (el.className && typeof el.className === 'string')
      ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '';
    return (el.tagName || '?').toLowerCase() + id + cls;
  };

  const de = document.documentElement;
  const bodyText = (document.body && document.body.innerText || '').trim();
  const visibleEls = Array.from(document.body ? document.body.querySelectorAll('*') : [])
    .filter(isVisible);

  // 背景色，用于区分「深色主题黑屏」与「真的黑屏」
  const bodyBg = getComputedStyle(document.body || de).backgroundColor;
  const htmlBg = getComputedStyle(de).backgroundColor;

  // 破图：必须有非空 src 才算「加载失败」。
  // 页面里 #music-cover-img / #foodImage 初始是 src="" 的占位元素（出结果后才赋值），
  // 浏览器对空 src 也会给 complete=true、naturalWidth=0，但那不是破图，不能误报。
  const brokenImages = Array.from(document.images).filter(img => {
    if (overlayIds.includes(img.id)) return false;
    const src = (img.getAttribute('src') || '').trim();
    return src !== '' && img.complete && img.naturalWidth === 0;
  }).map(img => ({selector: label(img), src: (img.getAttribute('src') || '').slice(0, 200)}));

  // 文字被裁切（overflow hidden / ellipsis 且内容超宽）
  const clippedText = visibleEls.filter(el => {
    if (el.children.length > 0) return false;   // 只看叶子文本节点
    const s = getComputedStyle(el);
    if (s.overflowX === 'visible') return false;
    return el.scrollWidth > el.clientWidth + 2 && (el.innerText || '').trim().length > 1;
  }).slice(0, 20).map(el => ({
    selector: label(el),
    text: (el.innerText || '').trim().slice(0, 80),
    scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
  }));

  // 关键几何组：尺寸 / 顶边 / 相邻间距 / 越界
  const groupsOut = {};
  for (const [name, selector] of Object.entries(groups)) {
    const nodes = Array.from(document.querySelectorAll(selector)).filter(isVisible);
    if (nodes.length < 2) { groupsOut[name] = {count: nodes.length, items: []}; continue; }
    const rs = nodes.map(rect);
    const parent = nodes[0].parentElement;
    const pr = parent ? rect(parent) : null;
    groupsOut[name] = {
      count: nodes.length,
      items: nodes.map((n, i) => ({
        selector: label(n),
        text: (n.innerText || '').trim().slice(0, 40),
        ...rs[i],
        outsideParent: pr ? (rs[i].right > pr.right + 2 || rs[i].bottom > pr.bottom + 2
                          || rs[i].x < pr.x - 2 || rs[i].y < pr.y - 2) : false,
        outsideViewport: rs[i].right > innerWidth + 2 || rs[i].x < -2,
      })),
    };
  }

  // 关键元素两两重叠（只比同组，避免把正常的父子包含算成重叠）
  const overlaps = [];
  for (const [name, g] of Object.entries(groupsOut)) {
    const items = g.items || [];
    for (let i = 0; i < items.length; i++) {
      for (let j = i + 1; j < items.length; j++) {
        const a = items[i], b = items[j];
        const ow = Math.min(a.right, b.right) - Math.max(a.x, b.x);
        const oh = Math.min(a.bottom, b.bottom) - Math.max(a.y, b.y);
        if (ow > 4 && oh > 4) {
          overlaps.push({group: name, a: a.selector, b: b.selector,
                         overlapW: Math.round(ow), overlapH: Math.round(oh)});
        }
      }
    }
  }

  return {
    url: location.href,
    title: document.title,
    viewport: {w: innerWidth, h: innerHeight, dpr: devicePixelRatio},
    scroll: {docWidth: de.scrollWidth, clientWidth: de.clientWidth,
             docHeight: de.scrollHeight, clientHeight: de.clientHeight},
    bodyTextLength: bodyText.length,
    bodyTextHead: bodyText.slice(0, 200),
    visibleElementCount: visibleEls.length,
    background: {body: bodyBg, html: htmlBg},
    brokenImages,
    clippedText,
    groups: groupsOut,
    overlaps,
    mainContent: (() => {
      const el = document.querySelector('#food-randomizer-container, main, #app, .container');
      return el && isVisible(el) ? {selector: label(el), ...rect(el)} : null;
    })(),
  };
}
"""


# 渲染就绪：#pageLoader 在 DOMContentLoaded 后 1000ms 开始淡出、1500ms 才
# display:none（templates/base.html:5677）。domcontentloaded 立刻截图只会拍到
# 全屏「ModeShift 加载动画」，看不到真实页面 —— 这正是「截图时机不对」。
# 判定条件：loader 已隐藏 + 主容器可见且有实际尺寸 + 字体与两帧绘制完成。
_READY_JS = r"""
() => {
  // 反向注入把 body 清空成白屏/黑屏时，没有 loader 也没有主容器；
  // 这种状态本来就是要被探针判为异常的，不必等，直接放行。
  if (!document.body || document.body.children.length < 3) return true;
  const loader = document.getElementById('pageLoader');
  if (loader) {
    const s = getComputedStyle(loader);
    if (s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.02) {
      return false;
    }
  }
  const main = document.querySelector('#food-randomizer-container, main, #app, .container');
  if (!main) return false;
  const r = main.getBoundingClientRect();
  const s = getComputedStyle(main);
  if (s.display === 'none' || s.visibility === 'hidden') return false;
  return r.width > 200 && r.height > 200;
}
"""

_SETTLE_JS = r"""
() => new Promise((resolve) => {
  const done = () => requestAnimationFrame(() => requestAnimationFrame(resolve));
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(done, done);
  } else { done(); }
})
"""


def wait_ready(page: Page, timeout: int = 12000) -> None:
    """等页面真正渲染完成再采集/截图，而不是 goto 之后立刻拍。"""
    try:
        page.wait_for_function(_READY_JS, timeout=timeout)
    except Exception:
        # 超时不掩盖真实失败：探针仍会按当前状态判定（可能是真卡在 loading）
        pass
    try:
        page.evaluate(_SETTLE_JS)
    except Exception:
        pass


@dataclass
class Finding:
    code: str
    severity: str  # critical | warning | info
    title: str
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class VisualReport:
    url: str
    captured_at: str
    engine: str = "deterministic-playwright"
    model_used: bool = False
    snapshot: dict[str, Any] = field(default_factory=dict)
    pixel: dict[str, Any] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    screenshot: str = ""

    @property
    def critical(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "critical"]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["summary"] = {
            "total": len(self.findings),
            "critical": len(self.critical),
            "warning": sum(1 for f in self.findings if f.severity == "warning"),
            "info": sum(1 for f in self.findings if f.severity == "info"),
        }
        return d


def _pixel_stats(png_bytes: bytes) -> dict[str, Any]:
    """把截图缩到 160x100 后统计亮度分布，判断是不是近乎纯色。"""
    from PIL import Image, ImageStat

    im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    small = im.resize((160, 100))
    grayscale = small.convert("L")
    stat = ImageStat.Stat(grayscale)
    mean = stat.mean[0]
    stddev = stat.stddev[0]
    colors = small.getcolors(maxcolors=160 * 100) or []
    dominant = max(colors, key=lambda c: c[0]) if colors else (0, (0, 0, 0))
    dominant_ratio = dominant[0] / (160 * 100)
    rgb = ImageStat.Stat(small).mean
    return {
        "size": list(im.size),
        "luma_mean": round(mean, 2),
        "luma_stddev": round(stddev, 2),
        "unique_colors": len(colors),
        "dominant_rgb": list(dominant[1]),
        "dominant_ratio": round(dominant_ratio, 4),
        "rgb_mean": [round(v, 1) for v in rgb],
    }


def collect(page: Page) -> dict[str, Any]:
    """只读采集页面几何与渲染指标。"""
    return page.evaluate(_COLLECT_JS, _GEOMETRY_GROUPS)


def analyze(snapshot: dict[str, Any], pixel: dict[str, Any], diagnostics: dict[str, list[str]] | None = None) -> list[Finding]:
    """把原始指标转成可读的异常清单。阈值保守，宁可漏报不误报。"""
    findings: list[Finding] = []
    diag = diagnostics or {}

    # --- 白屏 / 黑屏：像素近乎纯色 + 可见文本极少，双重条件避免误伤浅色主题 ---
    text_len = snapshot.get("bodyTextLength", 0)
    luma = pixel.get("luma_mean", 128)
    stddev = pixel.get("luma_stddev", 99)
    flat = stddev < 9 and pixel.get("dominant_ratio", 0) > 0.9
    if flat and text_len < 60:
        kind = "白屏" if luma > 235 else ("黑屏" if luma < 20 else "纯色空屏")
        findings.append(
            Finding(
                code="BLANK_SCREEN",
                severity="critical",
                title=f"疑似{kind}",
                detail=f"截图近乎纯色（亮度均值 {luma}、标准差 {stddev}、主色占比 "
                f"{pixel.get('dominant_ratio')}），且页面可见文本仅 {text_len} 字。",
                evidence={
                    "luma_mean": luma,
                    "luma_stddev": stddev,
                    "bodyTextLength": text_len,
                    "dominant_rgb": pixel.get("dominant_rgb"),
                },
            )
        )
    elif text_len < 20 and snapshot.get("visibleElementCount", 0) < 5:
        findings.append(
            Finding(
                code="EMPTY_DOM",
                severity="critical",
                title="页面几乎没有可见内容",
                detail=f"可见文本 {text_len} 字、可见元素 {snapshot.get('visibleElementCount')} 个，"
                "通常意味着渲染中断或未挂载。",
                evidence={"bodyTextLength": text_len, "visibleElementCount": snapshot.get("visibleElementCount")},
            )
        )

    # --- 横向溢出 ---
    scroll = snapshot.get("scroll", {})
    overflow = scroll.get("docWidth", 0) - scroll.get("clientWidth", 0)
    if overflow > 4:
        findings.append(
            Finding(
                code="HORIZONTAL_OVERFLOW",
                severity="critical",
                title="页面出现横向溢出",
                detail=f"documentElement.scrollWidth={scroll.get('docWidth')} 超出 "
                f"clientWidth={scroll.get('clientWidth')} 共 {overflow}px，"
                "窄屏下会出现横向滚动条或内容被裁掉。",
                evidence=dict(scroll),
            )
        )

    # --- 主内容区缺失 / 尺寸异常 ---
    main = snapshot.get("mainContent")
    vp = snapshot.get("viewport", {})
    if not main:
        findings.append(
            Finding(
                code="MAIN_CONTENT_MISSING",
                severity="critical",
                title="主内容容器不可见",
                detail="找不到可见的 #food-randomizer-container / main / #app / .container。",
                evidence={},
            )
        )
    elif vp.get("h") and main.get("h", 0) < vp["h"] * 0.15:
        findings.append(
            Finding(
                code="MAIN_CONTENT_TOO_SMALL",
                severity="warning",
                title="主内容区高度异常偏小",
                detail=f"主内容 {main.get('selector')} 高度仅 {round(main.get('h', 0))}px，" f"视口高 {vp['h']}px。",
                evidence=main,
            )
        )

    # --- 元素重叠 ---
    for ov in snapshot.get("overlaps", []):
        findings.append(
            Finding(
                code="ELEMENT_OVERLAP",
                severity="critical",
                title="同组元素发生重叠",
                detail=f"{ov['group']}：{ov['a']} 与 {ov['b']} 重叠 "
                f"{ov['overlapW']}×{ov['overlapH']}px，属于肉眼可见的坐标错位。",
                evidence=ov,
            )
        )

    # --- 坐标不齐：同组尺寸不一致 / 顶边不齐 / 相邻间距不均 / 越界 ---
    for name, group in (snapshot.get("groups") or {}).items():
        items = group.get("items") or []
        if len(items) < 2:
            continue
        widths = [i["w"] for i in items]
        heights = [i["h"] for i in items]
        if max(widths) - min(widths) > 6 or max(heights) - min(heights) > 6:
            findings.append(
                Finding(
                    code="GROUP_SIZE_INCONSISTENT",
                    severity="warning",
                    title=f"{name}尺寸不一致",
                    detail=f"宽度范围 {round(min(widths))}~{round(max(widths))}px、"
                    f"高度范围 {round(min(heights))}~{round(max(heights))}px，"
                    "同组卡片本应同宽同高。",
                    evidence={"group": name, "widths": [round(w) for w in widths], "heights": [round(h) for h in heights]},
                )
            )
        # 同一视觉行内顶边偏差：按 y 聚成行后再比较，避免把 flex 换行误判
        rows: dict[int, list[float]] = {}
        for i in items:
            key = round(i["y"] / 12)
            rows.setdefault(key, []).append(i["y"])
        for row_tops in rows.values():
            if len(row_tops) > 1 and max(row_tops) - min(row_tops) > 8:
                findings.append(
                    Finding(
                        code="ROW_TOP_MISALIGNED",
                        severity="warning",
                        title=f"{name}同一行顶边不齐",
                        detail=f"同行卡片 top 偏差 {round(max(row_tops) - min(row_tops))}px，" "肉眼可见参差。",
                        evidence={"group": name, "tops": [round(t) for t in row_tops]},
                    )
                )
                break
        # 相邻卡片水平间距不均
        sorted_items = sorted(items, key=lambda i: (i["y"], i["x"]))
        gaps = []
        for a, b in zip(sorted_items, sorted_items[1:]):
            if abs(a["y"] - b["y"]) < 12:
                gaps.append(round(b["x"] - a["right"], 1))
        if len(gaps) >= 2 and max(gaps) - min(gaps) > 10:
            findings.append(
                Finding(
                    code="GROUP_GAP_UNEVEN",
                    severity="warning",
                    title=f"{name}间距不均",
                    detail=f"相邻卡片水平间距 {gaps}px，差异 " f"{round(max(gaps) - min(gaps))}px，属于坐标不齐。",
                    evidence={"group": name, "gaps": gaps},
                )
            )
        for i in items:
            if i.get("outsideParent") or i.get("outsideViewport"):
                findings.append(
                    Finding(
                        code="ELEMENT_OUT_OF_BOUNDS",
                        severity="warning",
                        title=f"{name}元素越界",
                        detail=f"{i['selector']} 超出父容器或视口边界 "
                        f"(x={round(i['x'])}, right={round(i['right'])}"
                        f", viewport={vp.get('w')})。",
                        evidence=i,
                    )
                )
                break

    # --- 破图 ---
    for img in snapshot.get("brokenImages", []):
        findings.append(
            Finding(
                code="BROKEN_IMAGE",
                severity="critical",
                title="存在加载失败的图片",
                detail=f"{img['selector']} 的 src={img['src']!r} 未成功加载"
                "（complete=true 且 naturalWidth=0），页面会显示破图占位。",
                evidence=img,
            )
        )

    # --- 文字截断 ---
    for t in snapshot.get("clippedText", []):
        findings.append(
            Finding(
                code="TEXT_CLIPPED",
                severity="warning",
                title="文字被容器裁切",
                detail=f"{t['selector']} 文本 {t['text']!r} 的 scrollWidth={t['scrollWidth']} "
                f"> clientWidth={t['clientWidth']}，且 overflow 非 visible。",
                evidence=t,
            )
        )

    # --- JS 异常 / 失败请求 ---
    for kind, code, title in (
        ("pageerror", "JS_UNCAUGHT", "存在未捕获的页面异常"),
        ("console", "JS_CONSOLE_ERROR", "控制台出现 error"),
        ("requestfailed", "REQUEST_FAILED", "存在请求失败"),
    ):
        msgs = diag.get(kind) or []
        if msgs:
            findings.append(
                Finding(
                    code=code,
                    severity="critical" if kind != "requestfailed" else "warning",
                    title=title,
                    detail=f"共 {len(msgs)} 条，前 3 条：" + " | ".join(m[:160] for m in msgs[:3]),
                    evidence={"count": len(msgs), "samples": msgs[:10]},
                )
            )

    if not findings:
        findings.append(
            Finding(
                code="NO_ANOMALY",
                severity="info",
                title="未发现视觉完整性异常",
                detail=f"像素统计与 {len(snapshot.get('groups') or {})} 组几何检查均通过；"
                f"可见文本 {text_len} 字、可见元素 "
                f"{snapshot.get('visibleElementCount')} 个。",
                evidence={"luma_stddev": stddev, "bodyTextLength": text_len},
            )
        )
    return findings


def probe(
    page: Page, diagnostics: dict[str, list[str]] | None = None, *, screenshot_path: str | Path | None = None
) -> VisualReport:
    """完整探针：等渲染就绪 → 采集 → 截图 → 像素分析 → 判定。"""
    wait_ready(page)
    snapshot = collect(page)
    png = page.screenshot(type="png", full_page=False)
    pixel = _pixel_stats(png)

    shot = ""
    if screenshot_path:
        p = Path(screenshot_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(png)
        shot = str(p)

    return VisualReport(
        url=snapshot.get("url", ""),
        captured_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        snapshot=snapshot,
        pixel=pixel,
        findings=analyze(snapshot, pixel, diagnostics),
        screenshot=shot,
    )


# --------------------------------------------------------------------------- #
# 反向验收：注入已知的坏状态，证明探针确实能抓到（而不是恒返回"正常"）
# --------------------------------------------------------------------------- #
INJECT_BLANK = """() => {
  document.body.innerHTML = '';
  document.body.style.background = '#ffffff';
}"""

INJECT_BLACK = """() => {
  document.body.innerHTML = '';
  document.body.style.background = '#000000';
}"""

INJECT_MISALIGN = """() => {
  const cards = document.querySelectorAll('.cuisine-option');
  if (cards[1]) {
    cards[1].style.transform = 'translate(38px, 26px)';
    cards[1].style.position = 'relative';
  }
  if (cards[2]) cards[2].style.width = '160px';
}"""

INJECT_OVERFLOW = """() => {
  const d = document.createElement('div');
  d.id = 'qa-injected-overflow';
  d.style.cssText = 'position:absolute;left:0;top:0;width:5000px;height:20px;background:red';
  document.body.appendChild(d);
}"""

INJECT_BROKEN_IMAGE = """() => {
  const img = document.createElement('img');
  img.id = 'qa-injected-broken';
  img.src = '/static/definitely-not-exist-visual-probe.png';
  img.style.cssText = 'width:120px;height:120px';
  document.body.appendChild(img);
}"""


def inject(page: Page, kind: str) -> None:
    scripts = {
        "blank": INJECT_BLANK,
        "black": INJECT_BLACK,
        "misalign": INJECT_MISALIGN,
        "overflow": INJECT_OVERFLOW,
        "broken_image": INJECT_BROKEN_IMAGE,
    }
    if kind not in scripts:
        raise ValueError(f"未知注入类型: {kind}")
    page.evaluate(scripts[kind])
    if kind == "broken_image":
        # 等浏览器把 404 走完，complete 才会变 true
        page.wait_for_timeout(600)


def write_json(reports: list[VisualReport], path: str | Path) -> Path:
    """把一批探针结果写成报告脚本可消费的 JSON。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "engine": "deterministic-playwright",
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "model_used": False,
                "scenarios": [r.to_dict() for r in reports],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return p
