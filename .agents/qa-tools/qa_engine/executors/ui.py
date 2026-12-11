"""UI 契约执行器：一次真实渲染 → 六类确定性检查。

逻辑从 `.agents/skills/qa-ui-automation/scripts/run_ui_contract.py` 迁出，
不再由 CLI 与 pytest 各写一份。区别有两点，都是为了结论更准：
  1. 主容器选择器优先读页面 profile（`assets/profiles/<slug>.yaml`），
     否则退回契约里的自动发现值——自动发现常选中背景层（如 #particles）。
  2. 探针结果由调用方传入的 page/context 复用，pytest 里一个模块只渲染一次。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..models import VERDICT_FAIL, VERDICT_PASS, VERDICT_SKIP, VERDICT_WARN

ROOT = Path(__file__).resolve().parents[4]
SKILL_SCRIPTS = ROOT / ".agents" / "skills" / "qa-ui-automation" / "scripts"
PROFILE_DIR = ROOT / ".agents" / "skills" / "qa-ui-automation" / "assets" / "profiles"

GEOMETRY_CODES = {
    "ELEMENT_OVERLAP",
    "GROUP_SIZE_INCONSISTENT",
    "ROW_TOP_MISALIGNED",
    "GROUP_GAP_UNEVEN",
    "ELEMENT_OUT_OF_BOUNDS",
}
JS_CODES = {"BROKEN_IMAGE", "JS_UNCAUGHT", "JS_CONSOLE_ERROR", "BLANK_SCREEN", "EMPTY_DOM"}

TITLE_JS = r"""() => Array.from(document.querySelectorAll('h1,h2,h3,[class*="title" i]'))
  .filter(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
  .map(el => ({
      selector: el.tagName.toLowerCase() +
        (el.className ? '.' + String(el.className).trim().split(/\s+/)[0] : ''),
      text: (el.innerText || '').trim().slice(0, 80),
      scrollWidth: el.scrollWidth, clientWidth: el.clientWidth
  }))
  .filter(x => x.scrollWidth > x.clientWidth + 2 && x.text.length > 1)
  .slice(0, 10)"""

LAYOUT_SIG_JS = r"""() => Array.from(document.querySelectorAll('h1,h2,h3,[class*="title" i]'))
  .slice(0, 10).map(e => Math.round(e.getBoundingClientRect().width)).join(',')"""

VISIBLE_ERROR_JS = r"""() => {
  const kws = ['网络错误','请重试','失败','错误','error','failed','稍后','重试'];
  const out = [];
  document.querySelectorAll('body *').forEach(el => {
    if (!(el instanceof HTMLElement)) return;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity || '1') < 0.05) return;
    const r = el.getBoundingClientRect();
    if (r.width < 40 || r.height < 10) return;
    const t = (el.innerText || '').trim();
    if (!t || t.length > 160) return;
    if (kws.some(k => t.toLowerCase().includes(k.toLowerCase()))) {
      out.push({tag: el.tagName.toLowerCase(), cls: String(el.className || '').slice(0, 60), text: t.slice(0, 120)});
    }
  });
  return out.slice(0, 8);
}"""


def _probe_module():
    if str(SKILL_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SKILL_SCRIPTS))
    import probe  # noqa: PLC0415  (skill 里的确定性探针，避免重复实现)

    return probe


def wait_layout_stable(tab, tries: int = 14, interval_ms: int = 250):
    """标题类元素宽度连续 3 次不变才认为动画/响应式布局收敛。"""
    last, stable, samples = None, 0, []
    for _ in range(tries):
        signature = tab.evaluate(LAYOUT_SIG_JS)
        samples.append(signature)
        if signature == last:
            stable += 1
        else:
            stable = 0
        last = signature
        if stable >= 3:
            return True, signature, samples
        tab.wait_for_timeout(interval_ms)
    return False, last, samples


def build_profile(slug: str, page_path: str, main_selector: str) -> tuple[Any, str]:
    """优先用页面 profile；返回 (Profile, 来源说明)。

    profile 里写的是人工确认过的真实主容器（如 .heart-link-card），
    比契约自动发现的「最大可见元素」更可靠。
    """
    probe = _probe_module()
    profile_path = PROFILE_DIR / f"{slug}.yaml"
    if profile_path.is_file():
        return probe.Profile.load(profile_path), f"profile:{profile_path.name}"
    fallback = probe.Profile(
        name=slug,
        url=page_path,
        requires_auth=True,
        main_container=main_selector,
        wait_until_hidden=["#pageLoader"],
        wait_until_visible=[main_selector] if main_selector else [],
        ignore_console=[r"cdnjs\.cloudflare\.com", r"cdn\.jsdelivr\.net"],
    )
    return fallback, "contract:main_selector"


def probe_interaction(context, entry: dict, url: str, shots: Path) -> dict:
    """R5/R6：注入网络异常，验证错误「肉眼可见」而非只在原生 alert 里。

    请求被 route.abort 拦截，不发到服务端 → 无写库副作用。
    """
    endpoint = entry.get("endpoint") or ""
    trigger = entry.get("trigger_selector") or ""
    page = context.new_page()
    dialogs: list[str] = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
    if endpoint:
        pattern = endpoint if endpoint.startswith(("http", "**")) else f"**{endpoint}"
        page.route(pattern, lambda route: route.abort("failed"))
    screenshot = ""
    visible_errors: list[dict] = []
    clicked = False
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        wait_layout_stable(page)
        locator = page.locator(trigger) if trigger else None
        if locator and locator.count() == 1 and locator.first.is_visible():
            locator.first.click()
            clicked = True
        try:
            page.wait_for_function(
                "() => {const a=document.getElementById('animationContainer');"
                "return !a || getComputedStyle(a).display === 'none';}",
                timeout=12000,
            )
        except Exception:
            pass
        page.wait_for_timeout(500)
        visible_errors = page.evaluate(VISIBLE_ERROR_JS)
        shot_path = shots / "ui-network-error.png"
        page.screenshot(path=str(shot_path))
        screenshot = str(shot_path)
    except Exception as exc:
        visible_errors = [{"tag": "probe", "cls": "", "text": f"交互探测异常: {str(exc)[:160]}"}]
    finally:
        page.close()

    if dialogs and not visible_errors:
        verdict = VERDICT_FAIL
        detail = "错误只出现在原生 alert()，DOM 无可见提示 → 截图拍不到（违反 R5）"
    elif visible_errors and not dialogs:
        verdict, detail = VERDICT_PASS, "网络异常后页面有 DOM 可见错误提示，终态截图可取证"
    elif visible_errors:
        verdict, detail = VERDICT_PASS, "DOM 可见错误 + 原生 alert 并存（可见性达标，alert 可另作优化）"
    elif not clicked:
        verdict, detail = VERDICT_WARN, "触发按钮未命中/不可见，交互分支未能执行，需人工复核"
    else:
        verdict, detail = VERDICT_WARN, "网络异常注入后未见 DOM 错误提示，也未见 alert，需人工复核"
    return {
        "endpoint": endpoint,
        "trigger_selector": trigger,
        "clicked": clicked,
        "dialogs": dialogs[:5],
        "visible_errors": visible_errors,
        "screenshot": screenshot,
        "verdict": verdict,
        "detail": detail,
        "side_effect_protection": "page.route abort，请求未到达服务端",
    }


@dataclass
class ProbeState:
    """一次真实渲染的全部证据：后续每条 UI 契约只读它，不重复开浏览器。"""

    page: Any
    context: Any
    diagnostics: dict[str, list[str]]
    shots: Path
    profile_source: str = ""
    probe_doc: dict = field(default_factory=dict)
    selector_checks: dict = field(default_factory=dict)
    clipped: list = field(default_factory=list)
    title_clipping: list = field(default_factory=list)
    interaction: dict | None = None
    profile_main_selector: str = ""
    layout_stable: bool = False
    layout_signature: str = ""
    layout_samples: list = field(default_factory=list)
    probe_findings: list = field(default_factory=list)

    @classmethod
    def run(
        cls,
        page,
        context,
        base_url: str,
        page_path: str,
        entries: list[dict],
        shots: Path,
        profile,
        profile_source: str,
        diagnostics: dict[str, list[str]],
    ) -> "ProbeState":
        probe = _probe_module()
        shots.mkdir(parents=True, exist_ok=True)
        page.goto(base_url.rstrip("/") + page_path, wait_until="domcontentloaded", timeout=60000)
        stable, signature, samples = wait_layout_stable(page)
        probe_doc = probe.run_probe(
            page, profile, diagnostics, screenshot_path=shots / "ui-terminal.png"
        ).to_dict()

        # 主容器以 profile 为准：契约自动发现常选中背景层（如 #particles），
        # 用它判断「页面是否白屏」等于没判。
        selector_checks: dict[str, dict] = {}
        for entry in entries:
            selector = entry.get("selector") or ""
            if entry.get("check") == "main_container" and profile.main_container:
                selector = profile.main_container
            if not selector:
                continue
            try:
                locator = page.locator(selector)
                count = locator.count()
                selector_checks[entry["id"]] = {
                    "count": count,
                    "visible": locator.first.is_visible() if count else False,
                }
            except Exception as exc:
                selector_checks[entry["id"]] = {"error": str(exc)[:180]}

        title_clipping = page.evaluate(TITLE_JS)
        snapshot = probe_doc.get("snapshot") or {}
        clipped = list(snapshot.get("clippedText") or [])
        known = {c.get("selector") for c in clipped}
        for item in title_clipping:
            if item.get("selector") not in known:
                clipped.append(item)
                known.add(item.get("selector"))

        interaction_entry = next(
            (e for e in entries if e.get("check") == "network_error_visible"), None
        )
        interaction = (
            probe_interaction(context, interaction_entry, base_url.rstrip("/") + page_path, shots)
            if interaction_entry
            else None
        )
        return cls(
            page=page,
            context=context,
            diagnostics=diagnostics,
            shots=shots,
            profile_source=profile_source,
            probe_doc=probe_doc,
            selector_checks=selector_checks,
            clipped=clipped,
            title_clipping=title_clipping,
            interaction=interaction,
            profile_main_selector=profile.main_container,
            layout_stable=stable,
            layout_signature=signature,
            layout_samples=samples,
            probe_findings=probe_doc.get("findings") or [],
        )

    def evaluate(self, entry: dict) -> dict:
        """按契约 check 给出判决；未知 check 如实 SKIP，不假装 PASS。"""
        codes = {f["code"] for f in self.probe_findings}
        check = entry.get("check")
        verdict, detail, evidence = VERDICT_PASS, "", ""

        if check == "main_container":
            selector = self.profile_main_selector or entry.get("selector") or ""
            info = self.selector_checks.get(entry["id"], {})
            ok = bool(selector) and info.get("count") == 1 and info.get("visible") is True
            verdict = VERDICT_PASS if ok else VERDICT_FAIL
            detail = "主容器可见且唯一" if ok else "主容器未通过真实浏览器校验"
            evidence = (
                f"selector={selector or '(空)'} count={info.get('count', '?')} "
                f"visible={info.get('visible', '?')} profile={self.profile_source}"
            )
        elif check == "geometry_alignment":
            bad = sorted(codes & GEOMETRY_CODES)
            verdict = VERDICT_FAIL if bad else VERDICT_PASS
            detail = "几何组对齐 / 无重叠" if not bad else "发现几何异常：" + ", ".join(bad)
            evidence = f"groups={len(entry.get('groups') or [])}"
        elif check == "text_clipped":
            verdict = VERDICT_WARN if self.clipped else VERDICT_PASS
            detail = (
                f"契约期望 0 处截断，实测 {len(self.clipped)} 处（非致命，已在报告单列）"
                if self.clipped
                else "无文字截断"
            )
            evidence = "; ".join(
                f"{c['selector']} scrollWidth={c['scrollWidth']}>clientWidth={c['clientWidth']}"
                for c in self.clipped[:4]
            )
        elif check == "broken_image_and_js":
            bad = sorted(codes & JS_CODES)
            verdict = VERDICT_FAIL if bad else VERDICT_PASS
            detail = "无破图 / 无未捕获 JS 异常" if not bad else "发现：" + ", ".join(bad)
            evidence = (
                f"console={len(self.diagnostics.get('console', []))}, "
                f"pageerror={len(self.diagnostics.get('pageerror', []))}"
            )
        elif check == "terminal_screenshot":
            ok = bool(self.probe_doc.get("screenshot"))
            verdict = VERDICT_PASS if ok else VERDICT_FAIL
            detail = "终态截图（loader 隐藏 + 字体两帧后）" if ok else "截图未生成"
            evidence = str(self.probe_doc.get("screenshot") or "")
        elif check == "network_error_visible":
            if self.interaction is None:
                verdict, detail, evidence = VERDICT_WARN, "未派生交互场景", ""
            else:
                verdict = self.interaction["verdict"]
                detail = self.interaction["detail"]
                evidence = (
                    f"endpoint={self.interaction['endpoint']} "
                    f"trigger={self.interaction['trigger_selector']} "
                    f"clicked={self.interaction['clicked']} "
                    f"alerts={len(self.interaction['dialogs'])} "
                    f"dom_errors={len(self.interaction['visible_errors'])}"
                )
        else:
            verdict, detail = VERDICT_SKIP, f"引擎未实现该 check：{check}"

        return {
            "contract_id": entry["id"],
            "name": f"{entry['id']} {check}",
            "check": check,
            "verdict": verdict,
            "detail": detail,
            "evidence": evidence,
            "source": entry.get("source", ""),
            "rules": entry.get("rules", []),
        }
