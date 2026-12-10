"""三层断言的第二层：响应结构与错误码契约。

为什么单独抽出来：
- 只断言 `status_code == 200` 是假绿 —— 接口返回空 body 也能过。
- 只断言完整 body 又太脆 —— 加个字段就红。
- 折中做法：断言「必含字段 + 字段类型」，用 jsonschema 描述。

用法：
    assert_json_schema(response.json(), SUBMISSION_DETAIL_SCHEMA)
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft7Validator


class SchemaAssertionError(AssertionError):
    """把 jsonschema 的报错整理成「哪个字段错了」，避免一屏噪音。"""


def assert_json_schema(payload: Any, schema: dict, context: str = "") -> None:
    errors = sorted(Draft7Validator(schema).iter_errors(payload), key=lambda e: list(e.path))
    if not errors:
        return

    lines = [f"响应结构不符合契约{f'（{context}）' if context else ''}："]
    for err in errors:
        path = ".".join(str(p) for p in err.path) or "<root>"
        lines.append(f"  - {path}: {err.message}")
    raise SchemaAssertionError("\n".join(lines))


def assert_error_envelope(payload: dict, *, code: str | None = None, detail_required: bool = True) -> None:
    """断言写接口失败的「业务错误信封」。

    项目的 DRF ValidationError 走默认 envelope：{"field": ["msg"]}；
    手动 return 的失败走 {"success": False, "error"|"errors": ...}。
    两种形态都要能被这个函数识别，否则用例会为了迁就实现而写死细节。
    """
    assert isinstance(payload, dict), f"错误响应必须是 JSON object，实际是 {type(payload).__name__}"

    drf_style = isinstance(payload, dict) and all(isinstance(v, (list, str)) for v in payload.values()) and payload
    project_style = payload.get("success") is False

    assert drf_style or project_style, f"错误响应不符合任何已知信封: {payload!r}"
    if detail_required:
        assert payload, "错误响应不能是空对象"
    if code is not None:
        text = repr(payload)
        assert code in text, f"错误响应里找不到业务码 {code!r}: {payload!r}"
