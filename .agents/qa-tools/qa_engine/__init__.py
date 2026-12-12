"""qa_engine：契约驱动测试引擎（yaml 契约 → pytest 用例 → 兼容结果 JSON）。"""

from . import loader, models  # noqa: F401

__all__ = ["loader", "models"]
