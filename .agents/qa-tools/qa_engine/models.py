"""引擎数据模型：契约条目 → 可执行的用例对象。

只放结构与判定常量，不放执行逻辑。判决口径集中在 VERDICTS，
pytest 结果映射（PASS/WARN/FAIL/SKIP → passed/warned/failed/skipped）由 plugin 负责。
"""

from __future__ import annotations

from dataclasses import dataclass, field

VERDICT_PASS = "PASS"
VERDICT_WARN = "WARN"
VERDICT_FAIL = "FAIL"
VERDICT_DEFECT = "DEFECT"  # 参数变异确认的产品缺陷，旧结果 JSON 口径
VERDICT_SKIP = "SKIP"

# 只有 FAIL 会让 pytest 变红；WARN 必须保留在结果里，不能折叠成 PASS。
VERDICT_TO_OUTCOME = {
    VERDICT_PASS: "passed",
    VERDICT_WARN: "warned",
    VERDICT_FAIL: "failed",
    VERDICT_DEFECT: "failed",
    VERDICT_SKIP: "skipped",
}


@dataclass(frozen=True)
class ApiCase:
    """一条 API 契约执行单元：endpoint 探测或参数变异。"""

    id: str
    contract_id: str
    kind: str  # probe | mutation
    entry: dict
    mutation: dict | None = None
    conversion_type: str | None = None

    @property
    def title(self) -> str:
        method, path = self.entry.get("method", "?"), self.entry.get("path", "?")
        if self.kind == "mutation" and self.mutation:
            return (
                f"{self.contract_id}-{self.mutation['id']} {method} {path} "
                f"[{self.mutation['kind']}:{self.mutation['param']}]"
            )
        suffix = f" [{self.conversion_type}]" if self.conversion_type else ""
        return f"{self.contract_id} {method} {path}{suffix}"


@dataclass(frozen=True)
class UiCase:
    """一条 UI 契约执行单元：一项 check。"""

    id: str
    contract_id: str
    entry: dict

    @property
    def title(self) -> str:
        return f"{self.contract_id} {self.entry.get('check', '?')}"


@dataclass
class ApiCaseResult:
    """执行结果，字段与原 api-results.json 的 case 完全兼容。"""

    case: dict

    @property
    def verdict(self) -> str:
        return self.case.get("verdict", VERDICT_WARN)

    @property
    def code(self) -> str:
        return self.case.get("code") or self.case.get("probe_kind", "")

    @property
    def detail(self) -> str:
        return self.case.get("detail", "")

    @property
    def fix(self) -> str:
        return self.case.get("fix", "")


@dataclass
class UiCaseResult:
    case: dict

    @property
    def verdict(self) -> str:
        return self.case.get("verdict", VERDICT_WARN)

    @property
    def detail(self) -> str:
        return self.case.get("detail", "")

    @property
    def evidence(self) -> str:
        return self.case.get("evidence", "")


@dataclass
class RunLedger:
    """一次 pytest 会话内的执行账本，sessionfinish 时落盘成兼容 JSON。"""

    page: str = ""
    contract_dir: str = ""
    api_cases: list[dict] = field(default_factory=list)
    api_mutations: list[dict] = field(default_factory=list)
    ui_cases: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)

    def add(self, layer: str, case: dict) -> None:
        if layer == "api":
            if case.get("mutation_id"):
                self.api_mutations.append(case)
            else:
                self.api_cases.append(case)
        elif layer == "ui":
            self.ui_cases.append(case)
