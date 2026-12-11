"""pytest 插件：把契约 yaml 变成可参数化的测试项，并写出兼容旧产物的结果 JSON。

用法（项目侧只留薄壳测试函数）：
    # qa/contract/conftest.py
    pytest_plugins = ["qa_engine.plugin"]

    # qa/contract/test_contract_api.py
    def test_api_contract(api_case, contract_api_client, contract_ledger, record_property):
        ...

入口参数：
    --contract-dir   契约产物目录（默认取环境变量 QA_CONTRACT_DIR）
    --contract-layer api | ui | all
    --contract-slug  页面 slug，用于挑 profile 与结果文件名（默认取目录名）

判决映射（不伪造）：
    PASS → passed，WARN → passed + 警告（结果 JSON 保留 WARN），
    FAIL → failed（真缺陷必须红），SKIP → skipped 并写原因。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

from . import loader
from .executors import api as api_exec
from .executors import ui as ui_exec
from .models import (
    VERDICT_DEFECT,
    VERDICT_FAIL,
    VERDICT_SKIP,
    VERDICT_WARN,
    ApiCase,
    RunLedger,
    UiCase,
)

_META_KEY = "qa_contract_meta"
_LEDGER_KEY = "qa_contract_ledger"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("qa-contract", "契约驱动测试")
    group.addoption(
        "--contract-dir",
        action="store",
        default="",
        help="契约产物目录（含 contract-api.yaml / contract-ui.yaml）",
    )
    group.addoption(
        "--contract-layer",
        action="store",
        default="all",
        choices=("api", "ui", "all"),
        help="只执行某一层契约",
    )
    group.addoption(
        "--contract-slug",
        action="store",
        default="",
        help="页面 slug，用于选择 assets/profiles/<slug>.yaml",
    )


def pytest_configure(config: pytest.Config) -> None:
    for name, desc in (
        ("contract_api", "契约驱动的 API 探测与参数变异"),
        ("contract_ui", "契约驱动的 UI 确定性检查"),
    ):
        config.addinivalue_line("markers", f"{name}: {desc}")
    directory = config.getoption("--contract-dir") or ""
    import os

    directory = directory or os.environ.get("QA_CONTRACT_DIR", "")
    meta = {
        "dir": Path(directory).resolve() if directory else None,
        "layer": config.getoption("--contract-layer"),
        "slug": config.getoption("--contract-slug"),
        "page": "",
        "profile_source": "",
    }
    if meta["dir"] and meta["dir"].is_dir():
        meta["slug"] = meta["slug"] or meta["dir"].name
        try:
            meta["page"] = loader.load_page(meta["dir"])
        except loader.ContractError:
            meta["page"] = ""
    setattr(config, _META_KEY, meta)
    setattr(config, _LEDGER_KEY, RunLedger(page=meta["page"] or "", contract_dir=str(meta["dir"] or "")))


def _meta(config: pytest.Config) -> dict:
    return getattr(config, _META_KEY)


def _ledger(config: pytest.Config) -> RunLedger:
    return getattr(config, _LEDGER_KEY)


def _wanted(config: pytest.Config, layer: str) -> bool:
    wanted = _meta(config)["layer"]
    return wanted in ("all", layer)


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """按契约条目参数化，而不是为每条契约手写一个函数。"""
    config = metafunc.config
    if "api_case" in metafunc.fixturenames:
        if not _wanted(config, "api"):
            metafunc.parametrize("api_case", [], ids=[])
            return
        directory = _meta(config)["dir"]
        if directory is None:
            metafunc.parametrize(
                "api_case",
                [],
                ids=[],
            )
            return
        cases = loader.load_api_cases(directory)
        metafunc.parametrize("api_case", cases, ids=[c.id for c in cases])
    elif "ui_case" in metafunc.fixturenames:
        if not _wanted(config, "ui"):
            metafunc.parametrize("ui_case", [], ids=[])
            return
        directory = _meta(config)["dir"]
        if directory is None:
            metafunc.parametrize("ui_case", [], ids=[])
            return
        cases = loader.load_ui_cases(directory)
        metafunc.parametrize("ui_case", cases, ids=[c.id for c in cases])


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """契约目录缺失 / 服务不可达时整层明确 skip，不留「0 用例也绿」的假象。"""
    directory = _meta(config)["dir"]
    missing = pytest.mark.skip(
        reason="缺少 --contract-dir（或 QA_CONTRACT_DIR）：没有契约就没有可执行用例"
    )
    api_items = [i for i in items if i.get_closest_marker("contract_api")]
    ui_items = [i for i in items if i.get_closest_marker("contract_ui")]
    if directory is None or not directory.is_dir():
        for item in api_items + ui_items:
            item.add_marker(missing)
        return
    if ui_items:
        ok, detail = _server_alive(config)
        if not ok:
            skip = pytest.mark.skip(reason=f"UI 契约需要真实浏览器目标：{detail}")
            for item in ui_items:
                item.add_marker(skip)


_ALIVE_CACHE: dict[str, tuple[bool, str]] = {}


def _server_alive(config: pytest.Config) -> tuple[bool, str]:
    import os

    base = (os.environ.get("BASE_URL") or os.environ.get("PAGE_TEST_BASE_URL") or "").rstrip("/")
    if not base:
        return False, "未提供 BASE_URL"
    if base in _ALIVE_CACHE:
        return _ALIVE_CACHE[base]
    try:
        with urllib.request.urlopen(base + "/health/", timeout=5) as resp:
            ok, detail = resp.status == 200, f"/health/ 返回 {resp.status}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        ok, detail = False, f"/health/ 不可达：{exc}"
    _ALIVE_CACHE[base] = (ok, detail)
    return ok, detail


# ---------------------------------------------------------------- fixtures


@pytest.fixture(scope="session")
def contract_ledger(pytestconfig: pytest.Config) -> RunLedger:
    return _ledger(pytestconfig)


@pytest.fixture(scope="session")
def contract_meta(pytestconfig: pytest.Config) -> dict:
    return _meta(pytestconfig)


class _UnblockedAtomic:
    """transaction.atomic() + 允许 pytest-django 下的库访问；退出强制回滚。"""

    def __init__(self, blocker):
        self._blocker = blocker

    def __enter__(self):
        from django.db import transaction

        self._unblock = self._blocker.unblock()
        self._unblock.__enter__()
        self._tx = transaction.atomic()
        self._tx.__enter__()
        return self

    def __exit__(self, *exc):
        from django.db import transaction

        try:
            transaction.set_rollback(True)
        finally:
            self._tx.__exit__(*exc)
            self._unblock.__exit__(*exc)
        return False


class ContractApiClient:
    """把 django.test.Client 包成「每次调用都允许库访问 + 可显式回滚」的客户端。"""

    def __init__(self, client, blocker):
        self._client = client
        self._blocker = blocker

    def get(self, *args, **kwargs):
        with self._blocker.unblock():
            return self._client.get(*args, **kwargs)

    def post(self, *args, **kwargs):
        with self._blocker.unblock():
            return self._client.post(*args, **kwargs)

    def atomic(self):
        return _UnblockedAtomic(self._blocker)


@pytest.fixture
def contract_api_client(django_db_blocker):
    """真实开发库上的一次性登录客户端（不使用 django_db，不建测试库）。"""
    from django.contrib.auth import get_user_model
    from django.test import Client

    # Playwright 的 sync API 会在本线程留下事件循环，之后任何 ORM 调用都会被
    # 判成「async context」。这是测试编排自身造成的，不是被测代码的问题，
    # 用 Django 官方开关放行；只在契约用例执行期间生效，结束时还原。
    previous = os.environ.get("DJANGO_ALLOW_ASYNC_UNSAFE")
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    ident = f"{int(time.time() * 1000) % 10**12}"
    with django_db_blocker.unblock():
        user = get_user_model().objects.create_user(
            username=f"qa-contract-{ident}",
            email=f"qa-contract-{ident}@example.invalid",
            password="qa-contract-only",
        )
        client = Client()
        client.force_login(user)
    yield ContractApiClient(client, django_db_blocker)
    with django_db_blocker.unblock():
        get_user_model().objects.filter(pk=user.pk).delete()
    if previous is None:
        os.environ.pop("DJANGO_ALLOW_ASYNC_UNSAFE", None)
    else:
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = previous


@pytest.fixture(scope="module")
def contract_ui_probe(browser, base_url, django_db_blocker, request):
    """一个模块只渲染一次：探针证据复用给该模块内所有 UI 契约。"""
    meta = _meta(request.config)
    directory = meta["dir"]
    if directory is None:
        pytest.skip("缺少契约目录")
    page_path = meta["page"] or "/"
    main_selector = loader.load_main_selector(directory)
    profile, profile_source = ui_exec.build_profile(meta["slug"], page_path, main_selector)
    entries = [case.entry for case in loader.load_ui_cases(directory)]

    pk, sessionid = _real_db_session()
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    context.add_cookies([{"name": "sessionid", "value": sessionid, "url": base_url}])
    page = context.new_page()
    diagnostics: dict[str, list[str]] = {"console": [], "pageerror": [], "requestfailed": []}
    page.on(
        "console",
        lambda m: diagnostics["console"].append(m.text) if m.type == "error" else None,
    )
    page.on("pageerror", lambda e: diagnostics["pageerror"].append(str(e)))
    page.on("requestfailed", lambda r: diagnostics["requestfailed"].append(f"{r.url} {r.failure}"))

    shots = directory / "shots"
    state = ui_exec.ProbeState.run(
        page=page,
        context=context,
        base_url=base_url,
        page_path=page_path,
        entries=entries,
        shots=shots,
        profile=profile,
        profile_source=profile_source,
        diagnostics=diagnostics,
    )
    setattr(request.config, _META_KEY, {**meta, "profile_source": profile_source})
    setattr(request.config, "qa_contract_ui_state", state)
    yield state
    context.close()
    _delete_user(pk)


ROOT = Path(__file__).resolve().parents[3]


def _manage_shell(code: str) -> str:
    """用独立进程跑 ORM，确保落在真实开发库。

    pytest-django 一旦因 `django_db` 用例建过测试库，就会把当前连接的库名
    改成 test_xxx；此时在进程内建用户，runserver（真实库）看不到该会话，
    页面直接跳登录页——这类「假失败」必须从机制上排除。
    """
    import subprocess
    import sys

    env = {**os.environ, "PYTHONPATH": ""}
    env.pop("DJANGO_SETTINGS_MODULE", None)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "manage.py"), "shell", "-c", code],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"manage.py shell 失败：{proc.stderr[-800:]}")
    return (proc.stdout or "").strip().splitlines()[-1] if proc.stdout.strip() else ""


def _real_db_session() -> tuple[int, str]:
    """在真实开发库建一次性登录会话；模块结束时删除该用户。"""
    code = (
        "from uuid import uuid4\n"
        "from django.contrib.auth import get_user_model\n"
        "from django.test import Client\n"
        "ident = uuid4().hex\n"
        "user = get_user_model().objects.create_user("
        "username=f'qa-contract-ui-{ident[:12]}', "
        "email=f'qa-contract-ui-{ident}@example.invalid', password='qa-contract-ui-only')\n"
        "client = Client(); client.force_login(user)\n"
        "print(f'{user.pk}|{client.cookies[\"sessionid\"].value}')\n"
    )
    raw = _manage_shell(code)
    pk, sessionid = raw.split("|", 1)
    return int(pk), sessionid


def _delete_user(pk: int) -> None:
    _manage_shell(
        "from django.contrib.auth import get_user_model\n"
        f"get_user_model().objects.filter(pk={pk}).delete()\n"
    )


# ---------------------------------------------------------------- 结果落盘


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """写回与原 CLI 完全同构的 results JSON，报告与追溯矩阵不用改读取逻辑。"""
    config = session.config
    meta = _meta(config)
    ledger = _ledger(config)
    directory = meta["dir"]
    if directory is None or not ledger.api_cases + ledger.api_mutations + ledger.ui_cases:
        return
    if ledger.api_cases or ledger.api_mutations:
        defects = [c for c in ledger.api_mutations if c.get("verdict") == VERDICT_DEFECT]
        doc = {
            "engine": "pytest+qa_engine(contract-probe + source-derived-mutations)",
            "generated_at": _now(),
            "page": ledger.page,
            "scope": "pytest 进程内 Django Client 探测（走完整 WSGI 栈，非真实网络/非生产）；变异探测在事务中强制回滚",
            "cases": ledger.api_cases,
            "mutation_cases": ledger.api_mutations,
            "defects": defects,
            "dependency_findings": [
                {**c["dependency_finding"], "case": c.get("name", "")}
                for c in ledger.api_cases
                if c.get("dependency_finding")
            ],
            "invalid_contract_ids": [],
            "summary": {
                "total": len(ledger.api_cases),
                "passed": sum(1 for c in ledger.api_cases if c["verdict"] == "PASS"),
                "failed": sum(1 for c in ledger.api_cases if c["verdict"] == VERDICT_FAIL),
                "invalid_skipped": 0,
                "contract_valid": len({c["contract_id"] for c in ledger.api_cases + ledger.api_mutations}),
                "mutation_cases": len(ledger.api_mutations),
                "defects": len(defects),
                "silent_accepts": sum(1 for c in ledger.api_mutations if c.get("code") == "SILENT_ACCEPT"),
            },
        }
        (directory / "api-results.json").write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if ledger.ui_cases:
        state = getattr(config, "qa_contract_ui_state", None)
        doc = {
            "engine": "pytest+qa_engine(contract-probe + deterministic-playwright)",
            "generated_at": _now(),
            "page": ledger.page,
            "scope": "本地 Chrome 真实渲染；VLM 未参与",
            "profile_source": meta.get("profile_source", ""),
            "cases": ledger.ui_cases,
            "summary": {
                "total": len(ledger.ui_cases),
                "passed": sum(1 for c in ledger.ui_cases if c["verdict"] == "PASS"),
                "warned": sum(1 for c in ledger.ui_cases if c["verdict"] == VERDICT_WARN),
                "failed": sum(1 for c in ledger.ui_cases if c["verdict"] == VERDICT_FAIL),
                "invalid_skipped": 0,
            },
        }
        if state is not None:
            doc["layout_stability"] = {
                "stable": state.layout_stable,
                "signature": state.layout_signature,
                "samples": state.layout_samples,
            }
            doc["interaction"] = state.interaction
            doc["probe_findings"] = state.probe_findings
            doc["snapshot"] = {
                "clippedText": state.clipped,
                "discoveredGroupCount": (state.probe_doc.get("snapshot") or {}).get(
                    "discoveredGroupCount"
                ),
            }
            doc["selector_checks"] = state.selector_checks
            doc["screenshot"] = state.probe_doc.get("screenshot") or ""
        (directory / "ui-results.json").write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
        )


__all__ = [
    "ApiCase",
    "UiCase",
    "pytest_addoption",
    "pytest_configure",
    "pytest_generate_tests",
    "pytest_collection_modifyitems",
    "pytest_sessionfinish",
]
