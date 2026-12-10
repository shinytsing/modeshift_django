"""把 spec/cases/*.yaml 编译成可执行的 pytest 代码。

## 为什么要有这一层

直接让 AI 写 pytest，每次改一条断言都要重跑 AI，输出 200 行代码还可能跑不起来。
改成「YAML 是唯一真相源，代码由脚本生成」之后：

- 改断言 = 改 1 行 YAML，再跑一次 build
- 同一份 YAML 能同时产出 API 代码、UI 代码、Midscene 视觉用例
- 生成物整目录覆盖，不会出现「改了 YAML 但代码没跟上」

## 生成什么

    qa_framework/tests/generated/test_spec_api.py    API 用例（Django test client）
    qa/ui/generated/test_spec_ui.py                  UI 用例（Playwright 定位器）
    qa/midscene/generated/cases.yaml                 Midscene 视觉执行用例

## 校验先于生成

生成前先跑一遍结构校验。YAML 写错、字段缺失、UI 断言不可判定时直接报错退出，
不产出半成品代码——半成品代码跑起来会红，红得让人以为产品坏了。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

# --- 校验 -------------------------------------------------------------------

_COMMON_REQUIRED = {"id", "title", "type", "priority", "requirement", "acceptance"}
_API_REQUIRED = {"request", "expected"}
_UI_REQUIRED = {"page", "steps", "assertions"}

_VALID_AUTH = {"none", "user", "admin", "superuser"}
_VALID_METHODS = {"GET", "POST", "PATCH", "PUT", "DELETE"}

# UI 断言的禁用词：这些断言要么必然成立（等于没测），要么视觉 Agent 判定不了
_UI_WEAK = re.compile(r"地址|URL|url|路径包含|状态码|正常显示|正常访问|无报错|加载成功")
_UI_INVISIBLE = re.compile(r"标签页标题|标签栏|浏览器标题|browser title|tab title", re.I)
_UI_FRAGILE = re.compile(r"大标题|标题是|标题为")
_UI_SELECTOR = re.compile(r"#[A-Za-z][\w-]*|//\*|xpath=|css=")


def validate(cases: Any) -> list[str]:
    """结构 + 质量校验。返回错误列表，空表示通过。"""
    errors: list[str] = []
    if not isinstance(cases, list) or not cases:
        return ["顶层必须是至少含一条用例的数组"]

    seen: set[str] = set()
    for i, case in enumerate(cases):
        where = f"第 {i + 1} 条"
        if not isinstance(case, dict):
            errors.append(f"{where}：不是对象")
            continue

        missing = _COMMON_REQUIRED - set(case)
        if missing:
            errors.append(f"{where}：缺公共字段 {sorted(missing)}")
            continue

        cid = case["id"]
        if cid in seen:
            errors.append(f"{where}：id 重复 {cid}")
        seen.add(cid)
        where = f"{cid}"

        if case["type"] not in {"api", "ui"}:
            errors.append(f"{where}：type 必须是 api 或 ui，实际 {case['type']!r}")
            continue

        if case["priority"] not in {"P0", "P1", "P2"}:
            errors.append(f"{where}：priority 必须是 P0/P1/P2，实际 {case['priority']!r}")

        acc = case["acceptance"]
        if not isinstance(acc, list) or not acc:
            errors.append(f"{where}：acceptance 必须是非空数组（引用需求里的 AC 编号）")

        if case["type"] == "api":
            errors.extend(_validate_api(case, where))
        else:
            errors.extend(_validate_ui(case, where))

    return errors


def _validate_api(case: dict, where: str) -> list[str]:
    errors: list[str] = []
    missing = _API_REQUIRED - set(case)
    if missing:
        return [f"{where}：api 用例缺字段 {sorted(missing)}"]

    req = case["request"]
    if not isinstance(req, dict):
        return [f"{where}：request 必须是对象"]

    method = str(req.get("method", "")).upper()
    if method not in _VALID_METHODS:
        errors.append(f"{where}：request.method 必须是 {sorted(_VALID_METHODS)}，实际 {method!r}")
    if not str(req.get("path", "")).startswith("/"):
        errors.append(f"{where}：request.path 必须以 / 开头")

    auth = req.get("auth", "none")
    if auth not in _VALID_AUTH:
        errors.append(f"{where}：request.auth 必须是 {sorted(_VALID_AUTH)}，实际 {auth!r}")

    expected = case["expected"]
    if not isinstance(expected, dict):
        errors.append(f"{where}：expected 必须是对象")
    elif "status" not in expected:
        errors.append(f"{where}：expected.status 必填（状态码是用例的底线断言）")

    return errors


def _validate_ui(case: dict, where: str) -> list[str]:
    errors: list[str] = []
    missing = _UI_REQUIRED - set(case)
    if missing:
        return [f"{where}：ui 用例缺字段 {sorted(missing)}"]

    for field in ("steps", "assertions"):
        val = case[field]
        if not isinstance(val, list) or not val:
            errors.append(f"{where}：{field} 必须是非空数组")
            continue
        for item in val:
            if not isinstance(item, str) or not item.strip():
                errors.append(f"{where}：{field} 里有空项或非字符串")

    joined = " ".join(str(x) for x in case.get("steps", []))
    if _UI_SELECTOR.search(joined):
        errors.append(f"{where}：steps 里出现选择器（#id / xpath / css=），应改写成自然语言")

    for a in case.get("assertions", []):
        if not isinstance(a, str):
            continue
        if _UI_WEAK.search(a):
            errors.append(f"{where}：断言「{a}」太弱（描述 URL 或泛泛说正常），必须描述页面具体内容")
        elif _UI_INVISIBLE.search(a):
            errors.append(
                f"{where}：断言「{a}」视觉 Agent 判定不了——它只看页面截图，看不到标签栏。"
                f"请改成断言页面上可见的文字"
            )
        elif _UI_FRAGILE.search(a) and len(re.findall(r"[\u4e00-\u9fa5]", a)) >= 8:
            errors.append(
                f"{where}：断言「{a}」把多个文字连成长句，页面可能换行显示会误判。"
                f"请改成「同时能看到 A 和 B」"
            )

    return errors


# --- 生成 -------------------------------------------------------------------

_HEADER = '''"""{title}

自动生成，请勿手改。改 spec/cases/{source} 后重新跑：
    python -m cli build

来源：spec/cases/{source}
生成条数：{count}
"""

from __future__ import annotations

import pytest
'''


def _yaml_str(value: Any) -> str:
    """把 Python 值渲染成合法 YAML 字面量（给 Midscene 用例用）。"""
    return yaml.safe_dump(value, allow_unicode=True, sort_keys=False, default_flow_style=False)


def _render_api(api_cases: list[dict], source: str) -> str:
    """生成 API pytest 代码。"""
    lines = [_HEADER.format(title="spec 生成的 API 用例", source=source, count=len(api_cases))]

    lines.append("from tests.utils.schema import assert_json_schema")
    lines.append("")
    lines.append("")

    for case in api_cases:
        req = case["request"]
        exp = case["expected"]
        method = str(req.get("method", "GET")).upper()
        path = req["path"]
        auth = req.get("auth", "none")

        fixture = {
            "none": "client_anon",
            "user": "auth_client",
            "admin": "admin_client",
            "superuser": "superuser_client",
        }[auth]

        # 函数名用中文更可读，但要转成合法标识符
        func_name = "test_" + re.sub(r"[^\w]", "_", case["id"].replace("-", "_"))

        lines.append("")
        lines.append(f"# {case['requirement']} {case['acceptance']}")
        lines.append(f'@pytest.mark.parametrize("_", [None], ids=["{case["id"]}"])')
        for tag in case.get("tags") or []:
            lines.append(f"@pytest.mark.{tag}")
        lines.append(f"def {func_name}({fixture}, _):")
        lines.append(f'    """{case["id"]} {case["title"]}"""')

        # 构造请求
        if method == "GET":
            params = req.get("params")
            if params:
                call = f"{fixture}.get({path!r}, **{params!r})"
            else:
                call = f"{fixture}.get({path!r})"
        elif method == "POST":
            if req.get("json") is not None:
                call = f"{fixture}.post_json({path!r}, {req['json']!r})"
            else:
                call = f"{fixture}.post_form({path!r}, {req.get('form') or {}})"
        elif method == "PATCH":
            call = f"{fixture}.patch_json({path!r}, {req.get('json') or {}})"
        elif method == "DELETE":
            call = f"{fixture}.delete({path!r})"
        else:
            call = f"{fixture}.{method.lower()}({path!r})"

        lines.append(f"    result = {call}")
        lines.append("")

        # 状态码
        status = exp["status"]
        if isinstance(status, list):
            lines.append(f"    assert result.status in {tuple(status)!r}, \\")
            lines.append(f'        f"期望状态码 {status}，实际 {{result.status}}：{{result.payload!r}}"')
        else:
            lines.append(f"    assert result.status == {status}, \\")
            lines.append(f'        f"期望 {status}，实际 {{result.status}}：{{result.payload!r}}"')

        # 字段精确匹配
        for field_path, want in (exp.get("json") or {}).items():
            expr = "result.payload"
            for part in str(field_path).split("."):
                expr += f"[{part!r}]"
            lines.append(f"    assert {expr} == {want!r}, f\"字段 {field_path} 期望 {want!r}，实际 {{{expr}!r}}\"")

        # 结构校验
        schema = exp.get("json_schema")
        if schema:
            schema_literal = repr(schema)
            lines.append(f"    assert_json_schema(result.payload, {schema_literal})")

        # 包含 / 不包含
        for sub in exp.get("contains") or []:
            lines.append(f"    assert {sub!r} in result.text, f\"响应应包含 {sub!r}：{{result.text[:300]}}\"")
        for sub in exp.get("not_contains") or []:
            lines.append(f"    assert {sub!r} not in result.text, f\"响应不应泄露 {sub!r}\"")

        lines.append("")

    return "\n".join(lines) + "\n"


def _render_ui(ui_cases: list[dict], source: str) -> str:
    """生成 UI pytest 代码（Playwright）。

    UI 断言走「可见文字」策略：断言里的中文关键词会被提取成 text 定位，
    这样 Playwright 能确定性地判真假，不依赖视觉模型。
    """
    lines = [_HEADER.format(title="spec 生成的 UI 用例", source=source, count=len(ui_cases))]
    lines.append("")
    lines.append("from playwright.sync_api import Page, expect")
    lines.append("")
    lines.append("")

    for case in ui_cases:
        func_name = "test_" + re.sub(r"[^\w]", "_", case["id"].replace("-", "_"))
        page_path = case["page"]

        lines.append(f"# {case['requirement']} {case['acceptance']}")
        lines.append(f'@pytest.mark.parametrize("_", [None], ids=["{case["id"]}"])')
        for tag in case.get("tags") or []:
            lines.append(f"@pytest.mark.{tag}")
        lines.append(f"def {func_name}(page: Page, base_url: str, _):")
        lines.append(f'    """{case["id"]} {case["title"]}"""')
        lines.append(f'    page.goto(f"{{base_url}}/{page_path.lstrip("/")}", wait_until="domcontentloaded")')
        lines.append("    page.wait_for_timeout(2000)  # 给前端渲染留时间")
        lines.append("")

        for a in case["assertions"]:
            words = re.findall(r"[\"“]([^\"”]+)[\"”]", a)
            if not words:
                # 没有引号关键词的断言，退化为整句文本查找
                lines.append(f'    expect(page.get_by_text({a!r}, exact=False).first).to_be_visible(timeout=15000)')
                continue
            if len(words) == 1:
                lines.append(f'    expect(page.get_by_text({words[0]!r}, exact=False).first).to_be_visible(timeout=15000)')
            else:
                # 「同时能看到 A 和 B」→ 逐个断言可见
                for w in words:
                    lines.append(f'    expect(page.get_by_text({w!r}, exact=False).first).to_be_visible(timeout=15000)')
        lines.append("")

    return "\n".join(lines) + "\n"


def _render_midscene(ui_cases: list[dict]) -> str:
    """生成 Midscene 视觉执行用例（YAML）。"""
    payload = []
    for case in ui_cases:
        payload.append({
            "id": case["id"],
            "title": case["title"],
            "type": "ui",
            "priority": case["priority"],
            "requirement": case["requirement"],
            "page": case["page"],
            "needs_auth": False,
            "steps": case["steps"],
            "assertions": case["assertions"],
        })
    header = (
        "# 由 spec/cases 生成，供 Midscene 视觉 Agent 执行。\n"
        "# 自动生成，请勿手改。改 YAML 源头后重新跑：python -m cli build\n"
    )
    return header + yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)


def build(spec_dir: Path, project: Path) -> dict:
    """读全部用例、校验、生成三类产物。返回统计。"""
    cases_dir = spec_dir / "cases"
    files = sorted(cases_dir.glob("*.yaml"))
    if not files:
        raise FileNotFoundError(f"{cases_dir} 下没有 *.yaml 用例文件")

    all_cases: list[dict] = []
    per_file: dict[str, int] = {}
    for f in files:
        loaded = yaml.safe_load(f.read_text(encoding="utf-8"))
        errors = validate(loaded)
        if errors:
            raise ValueError(f"{f.name} 校验失败：\n  " + "\n  ".join(errors))
        all_cases.extend(loaded)
        per_file[f.name] = len(loaded)

    api_cases = [c for c in all_cases if c["type"] == "api"]
    ui_cases = [c for c in all_cases if c["type"] == "ui"]

    # 生成 API 代码
    api_dir = project / "qa_framework" / "tests" / "generated"
    api_dir.mkdir(parents=True, exist_ok=True)
    api_file = api_dir / "test_spec_api.py"
    if api_cases:
        api_file.write_text(_render_api(api_cases, ", ".join(per_file)), encoding="utf-8")

    # 生成 UI 代码
    ui_dir = project / "qa" / "ui" / "generated"
    ui_dir.mkdir(parents=True, exist_ok=True)
    ui_file = ui_dir / "test_spec_ui.py"
    if ui_cases:
        ui_file.write_text(_render_ui(ui_cases, ", ".join(per_file)), encoding="utf-8")

    # 生成 Midscene 用例
    ms_dir = project / "qa" / "midscene" / "generated"
    ms_dir.mkdir(parents=True, exist_ok=True)
    ms_file = ms_dir / "cases.yaml"
    if ui_cases:
        ms_file.write_text(_render_midscene(ui_cases), encoding="utf-8")

    # __init__.py 让 pytest 能识别包
    for d in (api_dir, ui_dir):
        init = d / "__init__.py"
        if not init.exists():
            init.write_text("", encoding="utf-8")

    return {
        "total": len(all_cases),
        "api": len(api_cases),
        "ui": len(ui_cases),
        "files": per_file,
        "outputs": {
            "api": api_file if api_cases else None,
            "ui": ui_file if ui_cases else None,
            "midscene": ms_file if ui_cases else None,
        },
    }
