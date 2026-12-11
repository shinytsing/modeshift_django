"""midscene-test 工具模块步骤 1：从已校验契约自动派生语义用例。

不再手写 visual-anomaly-cases.yaml。每条用例都带 source（契约 ID / 规则 / 代码行），
可追溯到「根据代码生成的东西」。同时产出 JSON 供 Node 执行器消费。

产物：semantic-cases.yaml、semantic-cases.json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
_TOOLS = ROOT / ".agents" / "qa-tools"
sys.path.insert(0, str(_TOOLS / "page-test-orchestrator" / "scripts"))
from common import now, out_dir, read_json, slugify, write_json  # noqa: E402

DERIVATION_RULES = [
    "UI 契约 main_container → aiAssert 主体渲染",
    "UI 契约 geometry_alignment → aiAssert 布局 + aiQuery 分组标题",
    "UI 契约 text_clipped → aiAssert 标题完整可见",
    "UI 契约 broken_image_and_js → aiAssert 无破图 / 无可见报错",
    "UI 契约 terminal_screenshot → aiAssert 已进入稳定终态",
    "决策表 R5 → aiAssert 错误在 DOM 中肉眼可见",
    "契约自检 INVALID 条目 → aiAssert 页面无可见接口失败提示",
]


def derive(ui: dict, validation: dict) -> list[dict]:
    cases: list[dict] = []
    valid_ui = set(validation["ui_valid_ids"])

    def add(case_id: str, kind: str, prompt: str, source: str, rule: str) -> None:
        cases.append(
            {
                "id": case_id,
                "type": kind,
                "prompt": prompt,
                "source": source,
                "rule": rule,
            }
        )

    for entry in ui["entries"]:
        if entry["id"] not in valid_ui:
            continue
        check = entry["check"]
        if check == "main_container":
            add(
                "VIS-01",
                "assert",
                "页面主体内容已正常渲染，主容器可见，没有白屏、黑屏或大面积空白",
                f"{entry['id']} / {entry.get('source','')}",
                "R3",
            )
        elif check == "geometry_alignment":
            add(
                "VIS-02",
                "assert",
                "页面上的卡片分组排列整齐，没有明显重叠、错位或坐标不齐",
                f"{entry['id']} / groups={len(entry.get('groups') or [])}",
                "R4",
            )
            add(
                "VIS-Q01",
                "query",
                "提取页面上所有卡片分组的标题文字，按出现顺序返回字符串数组",
                f"{entry['id']} / runtime DOM 自动发现几何组",
                "R4",
            )
        elif check == "text_clipped":
            add(
                "VIS-03",
                "assert",
                "页面主标题文字完整可见，没有被截断、没有显示省略号",
                f"{entry['id']} / runtime scrollWidth>clientWidth",
                "R4",
            )
        elif check == "broken_image_and_js":
            add(
                "VIS-04",
                "assert",
                "页面上没有破图占位，也没有可见的 JavaScript 报错或调试堆栈",
                f"{entry['id']} / console + pageerror",
                "R3",
            )
        elif check == "terminal_screenshot":
            add(
                "VIS-05",
                "assert",
                "页面没有停留在加载动画中间态，主要内容已进入稳定终态",
                f"{entry['id']} / qa/ui/conftest.py 证据规范",
                "R6",
            )
            add(
                "VIS-06",
                "assert",
                "页面的关键操作控件完整可见且没有被其它元素遮挡",
                f"{entry['id']} / 决策表 R5、R6",
                "R5",
            )

    invalid = validation["invalid_details"]
    if invalid:
        add(
            "VIS-07",
            "assert",
            "页面上没有可见的接口请求失败提示（例如 404、500 或请求失败文字）",
            f"contract-validation.json / {len(invalid)} 条 INVALID 端点",
            "R1",
        )
    return cases


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", required=True)
    parser.add_argument("--name", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    slug = args.name or slugify(args.page)
    directory = out_dir(slug, args.out or None)
    ui = yaml.safe_load((directory / "contract-ui.yaml").read_text(encoding="utf-8"))
    validation = read_json(directory / "contract-validation.json")
    cases = derive(ui, validation)

    doc = {
        "version": 1,
        "engine": "contract-derived-semantic-cases",
        "generated_at": now(),
        "page": args.page,
        "derived_from": [
            "contract-ui.yaml",
            "contract-validation.json",
            "page-test-orchestrator/scripts/build_contract.py:DECISION_RULES",
        ],
        "derivation_rules": DERIVATION_RULES,
        "cases": cases,
    }
    (directory / "semantic-cases.yaml").write_text(
        yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    write_json(directory / "semantic-cases.json", doc)

    print(f"[midscene-gen] 从契约自动派生 {len(cases)} 条语义用例（非手写）")
    for case in cases:
        print(f"[midscene-gen]   {case['id']} {case['type']:6} <- {case['source'][:64]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
