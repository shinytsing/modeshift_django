"""契约加载：把一个产物目录里的 yaml 契约变成可参数化的用例列表。

单一事实源：
  contract-api.yaml + contract-validation.json → list[ApiCase]
  contract-ui.yaml  + contract-validation.json → list[UiCase]

INVALID 契约（依据不成立）不派生用例，按契约自检结论单列，与旧脚本口径一致。
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from .models import ApiCase, UiCase


class ContractError(RuntimeError):
    """契约缺失或不可解析：直接暴露给收集期，不要伪装成 skip。"""


def _read_yaml(path: Path) -> dict:
    if not path.is_file():
        raise ContractError(f"契约文件不存在：{path}")
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(doc, dict):
        raise ContractError(f"契约文件结构不是 mapping：{path}")
    return doc


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _valid_ids(directory: Path) -> tuple[set[str] | None, set[str] | None]:
    """返回 (api_valid_ids, ui_valid_ids)；没有自检产物时返回 None 表示不过滤。"""
    doc = _read_json(directory / "contract-validation.json")
    if not doc:
        return None, None
    return set(doc.get("api_valid_ids") or []), set(doc.get("ui_valid_ids") or [])


def load_api_cases(directory: Path) -> list[ApiCase]:
    doc = _read_yaml(directory / "contract-api.yaml")
    valid, _ = _valid_ids(directory)
    cases: list[ApiCase] = []
    for entry in doc.get("entries") or []:
        if valid is not None and entry.get("id") not in valid:
            continue
        probe = entry.get("probe") or {}
        candidates = (
            probe.get("type_candidates") or ["pdf-to-word"]
            if entry.get("method") == "POST" and probe.get("kind") == "multipart"
            else [None]
        )
        for conversion_type in candidates:
            cases.append(
                ApiCase(
                    id=entry["id"] if not conversion_type else f"{entry['id']}[{conversion_type}]",
                    contract_id=entry["id"],
                    kind="probe",
                    entry=entry,
                    conversion_type=conversion_type,
                )
            )
        for mutation in probe.get("mutations") or []:
            cases.append(
                ApiCase(
                    id=f"{entry['id']}-{mutation['id']}",
                    contract_id=entry["id"],
                    kind="mutation",
                    entry=entry,
                    mutation=mutation,
                )
            )
    return cases


def load_ui_cases(directory: Path) -> list[UiCase]:
    doc = _read_yaml(directory / "contract-ui.yaml")
    _, valid = _valid_ids(directory)
    cases: list[UiCase] = []
    for entry in doc.get("entries") or []:
        if valid is not None and entry.get("id") not in valid:
            continue
        cases.append(UiCase(id=entry["id"], contract_id=entry["id"], entry=entry))
    return cases


def load_page(directory: Path) -> str:
    for name in ("contract-ui.yaml", "contract-api.yaml"):
        path = directory / name
        if path.is_file():
            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if doc.get("page"):
                return str(doc["page"])
    return ""


def load_main_selector(directory: Path) -> str:
    """契约里的主容器选择器；自动发现可能是背景层，profile 可覆盖。"""
    path = directory / "contract-ui.yaml"
    if not path.is_file():
        return ""
    return str((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("main_selector") or "")
