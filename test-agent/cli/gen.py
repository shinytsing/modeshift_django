"""第 2 轮（后半）：让 LLM 把候选场景写成 Midscene 可执行的 YAML 用例。

## 设计要点

**为什么自己校验，而不信 LLM 的 self-check。**
LLM 说「已生成合法 YAML」不等于 YAML 能被 `js-yaml` 解析，更不等于字段齐全。
所以生成完之后一定跑一遍结构校验，把具体错误回喂给它重试。最多 3 轮，
仍未通过就落盘到 `.rejected` 并如实报告，不静默失败。

**为什么只让它写断言，不让它写选择器。**
Midscene 是视觉驱动的，用例里写 `aiAct` / `aiAssert` 的自然语言描述，
不写 CSS/XPath。写选择器的用例会随改版腐烂，那正是我们要避免的。

**为什么一次只生成 3~5 条。**
一次要 40 条，LLM 会开始注水：复制模板、断言写成「页面加载成功」这种废话。
分批小量、每批明确场景，质量明显更好。

产物：
    qa/generated/cases/generated-ui.yaml   校验通过的用例
    qa/generated/cases/.rejected.json      校验失败的（含错误详情，供排查）
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

SYSTEM_PROMPT = """你是资深测试工程师，负责把「页面清单」变成可执行的 UI 测试用例。

输出要求：只输出 YAML 数组，不要 markdown 代码块，不要解释文字。

每条用例必须且只能包含这些字段：
  id:          形如 UI-001 的编号，全文件唯一
  title:       中文标题，说明测什么行为，不要写成「打开 xx 页面」
  type:        固定写 ui
  priority:    P0 / P1 / P2
  page:        页面路径，必须是清单里给出的 path，不要自己编
  needs_auth:  true / false，是否需要登录
  steps:       自然语言步骤数组，每步一个完整动作描述
  assertions:  自然语言断言数组，每条必须是「可被判真假的具体事实」

硬性规则：
1. steps 里不要提 CSS 选择器、XPath、元素 id。用用户能看到的文字描述操作，
   例如「点击页面上的"开始"按钮」而不是「点击 #startButton」。
2. assertions 禁止写「页面正常显示」「功能正常」这类无法判定真假的空话。
   要写「页面标题包含"测试手法"」「页面上能看到至少 3 张卡片」这种可验证的。
   **严禁使用「浏览器地址栏路径包含 xxx」**——页面能打开它必然成立，
   等于没测。断言必须描述页面**内容**，不能描述 URL。
3. 每条用例 2~5 个 steps，1~3 个 assertions。
4. 需要登录的页面，steps 第一步写「用户已登录，直接访问该页面」。
5. 不写删除、支付、登出这类破坏性操作。
6. 页面路径必须原样照抄清单里的 path 字段。

断言质量自检（输出前逐条过一遍）：
- 这条断言失败时，能说明页面出了什么具体问题吗？说不出就重写。
- 如果页面是白屏，这条断言会失败吗？不会失败就太重了，换成看具体内容。
- 断言描述的内容必须是「页面截图里可见」的文字或元素，不能是浏览器标签栏标题。
- 当要验证的文案可能分成多行显示时，**不要把它写成连续长句**。
  正确写法：「页面上同时能看到"高杰"和"测试开发工程师"这两个词」
  错误写法：「页面上能看到大标题"高杰测试开发工程师"」——页面可能换行或加间隔符，连续长句会误判失败。
- 好的例子：「页面上显示包含"测试"的标题」「能看到"PDF下载"按钮」
  「至少有 1 个可点击的导航链接，且文字非空」
  「导航栏里同时有"经历""质量路径""能力栈""教育"这几个入口」
- 坏的例子：「地址包含 /help/」「页面正常」「无报错」
  「浏览器标签页标题包含 xxx」「大标题是"高杰测试开发工程师"」
"""

USER_TEMPLATE = """请为下面这些页面各写 1 条 UI 测试用例，输出 YAML 数组。

页面清单（JSON）：
{scenarios}

另外补充这些已知信息，写断言时用得上：
{context}

只输出 YAML。"""


def _probe_page(base_url: str, path: str, timeout: int = 8) -> dict:
    """抓真实页面的 title 与 h1，给 LLM 当事实依据。

    不这样做，LLM 会凭想象编断言——实测就出过「断言首页标题含"测试"」，
    而首页实际标题是 `ModeShift`，用例一跑就红，且红得没有意义。

    同时**不跟随重定向**：需要登录的页面会被跳走，跟随之后抓到的
    是登录页或首页的标题，会让 needs_auth 判错、断言写歪。
    """

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise urllib.error.HTTPError(req.full_url, code, f"redirect to {newurl}", headers, fp)

    opener = urllib.request.build_opener(_NoRedirect)
    url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
    try:
        with opener.open(url, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            # 被重定向 = 需要登录或该页不可直连，原始标题拿不到
            location = e.headers.get("Location", "") if e.headers else ""
            return {
                "path": path,
                "reachable": False,
                "redirected": True,
                "location": location[:100],
                "error": f"重定向到 {location[:80]}（通常表示需要登录）",
            }
        return {"path": path, "reachable": False, "redirected": False,
                "error": f"HTTP {e.code}"}
    except (urllib.error.URLError, TimeoutError) as e:
        return {"path": path, "reachable": False, "redirected": False, "error": str(e)[:120]}

    def pick(pattern: str) -> str:
        m = re.search(pattern, html, re.S | re.I)
        if not m:
            return ""
        text = re.sub(r"<[^>]+>", "", m.group(1))
        return " ".join(text.split())[:80]

    # 抓页面内所有可见文本链接，帮助 LLM 写导航/入口类断言
    nav_links: list[str] = []
    for m in re.finditer(r'<a[^>]*href=["\'][^"\']*["\'][^>]*>(.*?)</a>', html, re.S | re.I):
        text = re.sub(r"<[^>]+>", "", m.group(1))
        text = " ".join(text.split())
        if text and len(text) <= 30:
            nav_links.append(text)
    # 去重并保持顺序
    seen: set[str] = set()
    unique_links: list[str] = []
    for t in nav_links:
        if t not in seen:
            seen.add(t)
            unique_links.append(t)

    return {
        "path": path,
        "reachable": True,
        "redirected": False,
        "title": pick(r"<title[^>]*>(.*?)</title>"),
        "h1": pick(r"<h1[^>]*>(.*?)</h1>"),
        "nav_links": unique_links[:12],
    }


def _load_env_file(path: Path) -> None:
    """把 .env 里的键读进 os.environ（不覆盖已存在的）。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _proxy_opener(proxy: str | None):
    """按需返回走代理的 opener。

    本机环境变量里的 HTTPS_PROXY 指向 59700（实测返回 502，是坏代理），
    所以这里不盲目继承环境变量，而是由调用方显式传 MIDSCENE_PROXY / GEMINI_PROXY。
    """
    if not proxy:
        return urllib.request.build_opener()
    handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    return urllib.request.build_opener(handler)


def _chat(messages: list[dict], model: str, timeout: int = 180) -> str:
    """调模型。优先 Gemini，其次 DeepSeek。

    两家都是 OpenAI 兼容协议，差别只在 base_url / 环境变量名 / 是否需要代理。
    Gemini 需要科学上网，走 MIDSCENE_PROXY（默认 7890）。
    """
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")

    if gemini_key and (model.startswith("gemini") or not os.getenv("DEEPSEEK_API_KEY")):
        url = ("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
        api_key = gemini_key
        proxy = os.getenv("MIDSCENE_PROXY") or os.getenv("GEMINI_PROXY") or "http://127.0.0.1:7890"
    else:
        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key:
            raise RuntimeError("缺少模型凭据（GEMINI_API_KEY 或 DEEPSEEK_API_KEY）")
        url = "https://api.deepseek.com/chat/completions"
        proxy = None

    body = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": 8000,
    }).encode()

    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    opener = _proxy_opener(proxy)
    try:
        with opener.open(req, timeout=timeout) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read()[:500].decode('utf-8', 'replace')}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络不可达：{e.reason}") from e

    choices = payload.get("choices") or []
    if not choices:
        raise RuntimeError(f"响应无 choices：{json.dumps(payload)[:400]}")
    return choices[0]["message"]["content"]


def _strip_fence(text: str) -> str:
    """LLM 经常裹一层 ```yaml，剥掉。"""
    text = text.strip()
    m = re.search(r"```(?:ya?ml)?\s*(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip()


def validate(cases: object) -> list[str]:
    """结构校验。返回错误列表，空列表表示通过。"""
    errors: list[str] = []
    if not isinstance(cases, list) or not cases:
        return ["顶层必须是至少含一条用例的数组"]

    # 公共字段只有这四个。page/steps/assertions 是 ui 专属，
    # request/expected 是 api 专属——原来这里无条件要求 UI 字段，
    # 导致从需求生成的 API 用例必然被判失败，跟 AI 输出质量无关。
    required = {"id", "title", "type", "priority"}
    seen_ids: set[str] = set()

    for i, case in enumerate(cases):
        where = f"第 {i + 1} 条"
        if not isinstance(case, dict):
            errors.append(f"{where}：不是对象")
            continue

        missing = required - set(case)
        if missing:
            errors.append(f"{where}：缺字段 {sorted(missing)}")
            continue

        ctype = case["type"]
        if ctype not in {"ui", "api"}:
            errors.append(f"{where}：type 必须是 ui 或 api，实际 {ctype!r}")
            continue
        type_specific = {"request", "expected"} if ctype == "api" else {"page", "steps", "assertions"}
        missing = type_specific - set(case)
        if missing:
            errors.append(f"{where}（{ctype}）：缺字段 {sorted(missing)}")
            continue

        cid = case["id"]
        if cid in seen_ids:
            errors.append(f"{where}：id 重复 {cid}")
        seen_ids.add(cid)

        if case["priority"] not in {"P0", "P1", "P2"}:
            errors.append(f"{where}：priority 必须是 P0/P1/P2，实际 {case['priority']!r}")

        if ctype == "ui":
            for field in ("steps", "assertions"):
                val = case[field]
                if not isinstance(val, list) or not val:
                    errors.append(f"{where}：{field} 必须是非空数组")
                    continue
                for item in val:
                    if not isinstance(item, str) or not item.strip():
                        errors.append(f"{where}：{field} 里有空项或非字符串")

            # 选择器污染检查：UI 用例不该出现 CSS/XPath
            joined = " ".join(str(x) for x in case.get("steps", []))
            if re.search(r"#[A-Za-z][\w-]*|//\*|xpath=|css=|\.[a-z]+-[a-z]+-", joined):
                errors.append(f"{where}：steps 里出现选择器（#id / xpath / css=），应改写成自然语言")

            # 弱断言检查：URL/状态码类断言必然通过，等于没测
            weak = re.compile(r"地址|URL|url|路径包含|状态码|正常显示|正常访问|无报错|加载成功")
            # 视觉 Agent 看不到浏览器标签栏，这类断言原理上无法判定，
            # 会随机通过/失败（实测同一用例两轮结果不同），必须拦掉。
            invisible = re.compile(r"标签页标题|标签栏|浏览器标题|browser title|tab title", re.I)
            # 对可能换行/分开展示的文案，禁止把多个词连成长句断言。
            fragile_long = re.compile(r"大标题|标题是|标题为")
            for a in case["assertions"]:
                if not isinstance(a, str):
                    continue
                if weak.search(a):
                    errors.append(
                        f"{where}：断言「{a}」太弱（描述 URL 或泛泛说正常），"
                        f"必须改成描述页面具体内容"
                    )
                elif invisible.search(a):
                    errors.append(
                        f"{where}：断言「{a}」无法被视觉 Agent 判定——"
                        f"它只能看页面截图，看不到浏览器标签栏。"
                        f"请改成断言页面上可见的文字"
                    )
                elif fragile_long.search(a) and len(re.findall(r"[\u4e00-\u9fa5]", a)) >= 8:
                    errors.append(
                        f"{where}：断言「{a}」把多个文字连成长句，"
                        f"但页面实际可能换行或加间隔符显示，容易误判失败。"
                        f"请改成「页面上同时能看到 A 和 B」的形式"
                    )

    return errors


def generate(
    candidates: list[dict],
    out_path: Path,
    rejected_path: Path,
    per_batch: int = 4,
    model: str = "deepseek-v4-pro",
    base_url: str = "http://127.0.0.1:8000",
) -> dict:
    """分批生成，逐批校验。返回统计。"""
    all_cases: list[dict] = []
    failures: list[dict] = []

    batches = [candidates[i:i + per_batch] for i in range(0, len(candidates), per_batch)]

    for bi, batch in enumerate(batches, 1):
        # 先抓真实页面事实，让断言有依据
        slim = []
        for c in batch:
            facts = _probe_page(base_url, c["path"])
            if facts.get("redirected"):
                # 被重定向说明需要登录态，此时无法拿到真实标题
                slim.append({
                    "path": c["path"],
                    "needs_auth": True,
                    "实际标题": "（需登录，未取到）",
                    "实际主标题h1": "（需登录，未取到）",
                })
            elif facts.get("reachable"):
                slim.append({
                    "path": c["path"],
                    "needs_auth": c["needs_auth"],
                    "实际标题": facts.get("title") or "（无 title 标签）",
                    "实际主标题h1": facts.get("h1") or "（页面无 h1）",
                    "页面内可见链接": facts.get("nav_links") or [],
                })
            else:
                slim.append({
                    "path": c["path"],
                    "needs_auth": c["needs_auth"],
                    "实际标题": f"（取不到：{facts.get('error', '')}）",
                    "实际主标题h1": "（取不到）",
                    "页面内可见链接": [],
                })

        unreachable = [s for s in slim if "取不到" in str(s.get("实际标题"))]
        if unreachable:
            print(f"  [{bi}/{len(batches)}] 注意：{len(unreachable)} 个页面内容取不到，"
                  f"断言会写得保守")

        context = (
            "上面给出的「实际标题」「实际主标题h1」「页面内可见链接」是从真实响应里抓的，"
            "写断言时必须以此为准，不要凭想象编造页面上不存在的内容。"
            "标注「无 title 标签」的页面，不要断言标签页标题；"
            "标注「页面无 h1」的，不要断言它有大标题；"
            "标注「需登录，未取到」的，needs_auth 必须写 true，"
            "断言只写登录后页面应有的通用特征（如可见导航入口），"
            "不要编造具体标题文字。"
            "断言的文字要与真实标题里的词对应，不要张冠李戴。"
            "\n\n【硬约束 1】绝对不要断言「浏览器标签页标题」。"
            "执行用例的是视觉 Agent，它只看得到页面截图，看不到浏览器标签栏。"
            "写了这类断言会随机通过或失败，比不写更糟。"
            "要验证 title 里的文字，请改成断言「页面上可见的某个文字」。"
            "\n\n【硬约束 2】不要把多个可能分开显示的文字连成一个长句断言。"
            "例如不要写「页面上能看到大标题\"高杰测试开发工程师\"」，"
            "因为页面可能显示为\"高杰 · 测试开发工程师\"或分在不同行。"
            "正确写法：「页面上同时能看到\"高杰\"和\"测试开发工程师\"这两个词」"
            "或「导航栏里同时有\"经历\"\"质量路径\"\"能力栈\"\"教育\"这几个入口」。"
        )

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_TEMPLATE.format(
                scenarios=json.dumps(slim, ensure_ascii=False, indent=2),
                context=context,
            )},
        ]

        print(f"  [{bi}/{len(batches)}] 生成 {len(batch)} 条 ...", end="", flush=True)
        started = time.time()

        for attempt in range(3):
            try:
                raw = _strip_fence(_chat(messages, model=model))
            except RuntimeError as e:
                print(f" 调用失败：{e}")
                failures.append({"batch": bi, "paths": [c["path"] for c in batch],
                                 "stage": "api", "error": str(e)})
                break

            try:
                import yaml

                parsed = yaml.safe_load(raw)
            except Exception as e:  # noqa: BLE001
                problems = [f"YAML 解析失败：{e}"]
            else:
                problems = validate(parsed)

            if not problems:
                all_cases.extend(parsed)
                print(f" 通过（{len(parsed)} 条，{time.time() - started:.1f}s）")
                break

            print(f" 第 {attempt + 1} 次不合格，重试 ...", end="", flush=True)
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content":
                             "上面输出有问题，请修正后重新输出完整 YAML 数组：\n"
                             + "\n".join(f"- {p}" for p in problems)})
        else:
            print(f" 放弃（3 次均不合格）")
            failures.append({"batch": bi, "paths": [c["path"] for c in batch],
                             "stage": "validate", "error": problems})

    # 兜底：去掉 LLM 可能重复的 id
    deduped: list[dict] = []
    used: set[str] = set()
    for c in all_cases:
        if c["id"] in used:
            c["id"] = f"{c['id']}-dup"
        used.add(c["id"])
        deduped.append(c)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if deduped:
        import yaml

        header = (
            "# 由 test-agent gen 自动生成，请人工 review 后再入库。\n"
            "# 生成器：DeepSeek，视觉执行：Midscene\n"
        )
        out_path.write_text(
            header + yaml.safe_dump(deduped, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    if failures:
        rejected_path.write_text(
            json.dumps(failures, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    return {
        "cases": len(deduped),
        "failures": len(failures),
        "out": out_path,
        "batches": len(batches),
    }


# --- 从需求文件生成 spec/cases/<需求id>.yaml --------------------------------

_REQ_SYSTEM_PROMPT = """你是资深测试工程师。把「需求 + 验收标准」变成可执行的测试用例 YAML。

只输出 YAML 数组，不要 markdown 代码块，不要解释文字。

每条用例字段：
  id:          <需求id>-01 这样的编号，全文件唯一
  title:       测什么行为
  type:        api 或 ui
  priority:    P0 / P1 / P2
  requirement: 需求 id，原样照抄
  acceptance:  覆盖的验收标准编号数组，如 [AC-1]，必须是给定的 AC 之一
  page:        ui 用例必填，页面路径
  steps:       ui 用例必填，自然语言步骤
  assertions:  ui 用例必填，自然语言断言
  request:     api 用例必填，对象：method/path/auth(json 或 none/user/admin/superuser)
  expected:    api 用例必填，对象：status / json / json_schema / contains / not_contains

硬性规则：
1. 每条给定的 AC 至少被一条用例覆盖，不要漏，也不要引用不存在的 AC。
2. 断言必须描述页面可见内容或接口响应事实，禁止「页面正常」「地址包含 xxx」
   「浏览器标签页标题」这类无法判定或必然成立的断言。
3. 禁止把可能换行/带分隔符的文字连成长句，写成「同时能看到 A 和 B」。
4. 不写删除、支付、登出这类破坏性操作，除非需求明确要求。
5. api 用例的 path 必须来自需求里的「涉及接口」表，不要自己编。
6. ui 用例的 page 必须来自需求里的「涉及页面」表，不要自己编。
7. type 的判定是硬规则，不要搞混：
   - 测接口（有 request/expected 字段）→ type 必须写 api，不要写 ui，也不要写 page/steps/assertions
   - 测页面（有 page/steps/assertions 字段）→ type 必须写 ui，不要写 api，也不要写 request/expected

输出示例（严格照这个字段组合写）：

- id: REQ-001-01
  title: 页面能看到姓名与职位
  type: ui
  priority: P0
  requirement: REQ-001
  acceptance: [AC-1]
  page: /
  steps:
    - 访问页面
  assertions:
    - 页面上同时能看到"甲"和"开发工程师"这两个词
- id: REQ-001-02
  title: 健康检查返回 healthy
  type: api
  priority: P0
  requirement: REQ-001
  acceptance: [AC-2]
  request:
    method: GET
    path: /health/
    auth: none
  expected:
    status: 200
    json:
      status: healthy
"""

_REQ_USER_TEMPLATE = """需求文件：{req_id}.md

{requirement_text}

页面事实（从真实响应抓取，写 UI 断言时必须以此为准）：
{pages_json}

接口清单（来自需求的「涉及接口」小节）：
{apis_json}

请输出 YAML 数组，覆盖上面每一条验收标准。只输出 YAML。"""


def _parse_requirement(md_path: Path) -> dict:
    """从需求 Markdown 里解析 AC、涉及页面、涉及接口。

    格式约定见 spec/README.md。格式不符直接报错，不猜——
    猜出来的 AC 关联会让追溯报告失去意义。
    """
    text = md_path.read_text(encoding="utf-8")
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    m = re.match(r"^#\s*([A-Z]+-\d+)\s*(.*)$", first)
    if not m:
        raise ValueError(f"{md_path.name} 首行必须是「# REQ-xxx 标题」")
    req_id, title = m.group(1), m.group(2).strip()

    ac_line = re.compile(r"^\s*-\s*\[\s*[x ]?\s*\]\s*(AC-\d+)\s*(.+)$", re.M)
    acs = [{"id": a, "text": t.strip()} for a, t in ac_line.findall(text)]
    if not acs:
        raise ValueError(f"{md_path.name} 没有找到「- [ ] AC-n 描述」格式的验收标准")

    def section(name: str) -> str:
        parts = re.split(r"^##\s+", text, flags=re.M)
        for part in parts[1:]:
            if part.startswith(name):
                return part
        return ""

    pages: list[str] = []
    for path in re.findall(r"`(/[^`]*)`", section("涉及页面")):
        if path not in pages:
            pages.append(path)

    apis: list[dict] = []
    for line in section("涉及接口").splitlines():
        cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and re.fullmatch(r"(GET|POST|PATCH|PUT|DELETE)", cells[0], re.I):
            apis.append({"method": cells[0].upper(), "path": cells[1]})

    if not pages and not apis:
        raise ValueError(f"{md_path.name} 的「涉及页面」「涉及接口」都是空的，无法生成用例")

    return {"id": req_id, "title": title, "acs": acs, "pages": pages, "apis": apis, "text": text}


def generate_from_requirement(
    req_id: str,
    spec_dir: Path,
    model: str,
    base_url: str = "http://127.0.0.1:8000",
) -> dict:
    """从 spec/requirements/<req_id>.md 生成 spec/cases/<req_id>.yaml。

    与 ``generate()``（从路由清单生成）的区别：这里的需求 id、AC 关联、
    来源字段都是强制注入的，AI 只负责写用例内容，不能编造需求关系。
    """
    req_file = spec_dir / "requirements" / f"{req_id}.md"
    if not req_file.exists():
        raise FileNotFoundError(f"找不到需求文件：{req_file}")

    req = _parse_requirement(req_file)
    ac_ids = {a["id"] for a in req["acs"]}

    # 抓真实页面事实，避免 AI 凭想象编断言
    page_facts = [_probe_page(base_url, p.lstrip("/")) for p in req["pages"]]
    slim_pages = [
        {
            "path": p.get("path"),
            "reachable": p.get("reachable", False),
            "title": p.get("title", ""),
            "h1": p.get("h1", ""),
            "nav_links": p.get("nav_links", []),
        }
        for p in page_facts
    ]

    messages = [
        {"role": "system", "content": _REQ_SYSTEM_PROMPT},
        {"role": "user", "content": _REQ_USER_TEMPLATE.format(
            req_id=req_id,
            requirement_text=req["text"],
            pages_json=json.dumps(slim_pages, ensure_ascii=False, indent=2),
            apis_json=json.dumps(req["apis"], ensure_ascii=False, indent=2),
        )},
    ]

    last_problems: list[str] = []
    parsed: list[dict] = []
    for attempt in range(3):
        raw = _strip_fence(_chat(messages, model=model))
        try:
            import yaml

            parsed = yaml.safe_load(raw)
        except Exception as e:  # noqa: BLE001
            last_problems = [f"YAML 解析失败：{e}"]
        else:
            problems = validate(parsed)
            # 额外校验：AI 不能编造 AC，也不能漏 AC
            covered: set[str] = set()
            for c in parsed if isinstance(parsed, list) else []:
                if not isinstance(c, dict):
                    continue
                bad = [a for a in (c.get("acceptance") or []) if a not in ac_ids]
                if bad:
                    problems.append(f"{c.get('id')}：引用了不存在的 AC {bad}")
                covered.update(c.get("acceptance") or [])
            missing = sorted(ac_ids - covered)
            if missing:
                problems.append(f"以下 AC 没有被任何用例覆盖：{missing}")
            last_problems = problems

        if not last_problems:
            break

        print(f"  第 {attempt + 1} 次不合格，重试 ...")
        messages.append({"role": "assistant", "content": raw})
        messages.append({
            "role": "user",
            "content": "上面输出有问题，请修正后重新输出完整 YAML 数组：\n"
                       + "\n".join(f"- {p}" for p in last_problems),
        })
    else:
        raise RuntimeError(f"三次重试后仍不合格：\n  " + "\n  ".join(last_problems))

    # 强制注入追溯字段，AI 写错也不影响需求关联
    out_cases: list[dict] = []
    for i, c in enumerate(parsed, 1):
        c["id"] = f"{req_id}-{i:02d}"
        c["requirement"] = req_id
        c["source"] = f"ai:{model}"
        c["generated_from"] = f"spec/requirements/{req_id}.md"
        c["code_files"] = (
            {"api": "qa_framework/tests/generated/test_spec_api.py"}
            if c["type"] == "api"
            else {
                "ui": "qa/ui/generated/test_spec_ui.py",
                "ai": "qa/midscene/generated/cases.yaml",
            }
        )
        out_cases.append(c)

    import yaml

    out_file = spec_dir / "cases" / f"{req_id}.yaml"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    header = (
        f"# 由 cli gen --from-requirement {req_id} 自动生成，请人工 review。\n"
        f"# 需求：spec/requirements/{req_id}.md\n"
        f"# 模型：{model}\n"
        f"# 生成物由 cli build 覆盖，改用例只改本文件。\n\n"
    )
    out_file.write_text(
        header + yaml.safe_dump(out_cases, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    covered = sorted({a for c in out_cases for a in c.get("acceptance") or []})
    return {
        "requirement": req_id,
        "cases": len(out_cases),
        "api": sum(1 for c in out_cases if c["type"] == "api"),
        "ui": sum(1 for c in out_cases if c["type"] == "ui"),
        "ac_total": len(ac_ids),
        "ac_covered": len(covered),
        "out": out_file,
        "source": f"ai:{model}",
    }
