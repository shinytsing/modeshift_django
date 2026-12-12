"""Start a local Django server when needed, then execute the isolated QA suite."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from argparse import ArgumentParser
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from apps.tools.services.testcase_pipeline import evaluate_case_document, evaluate_execution_report


DEFAULT_BASE_URL = "http://127.0.0.1:8000"
ARTIFACTS_DIRECTORY = PROJECT_ROOT / "qa" / "artifacts"
REPORT_SCRIPT = PROJECT_ROOT / ".agents" / "qa-tools" / "qa-html-report" / "scripts" / "render_report.py"


def reset_artifacts() -> None:
    """Rebuild only the gitignored QA evidence directory for a fresh test conclusion."""
    if ARTIFACTS_DIRECTORY.exists():
        shutil.rmtree(ARTIFACTS_DIRECTORY)
    ARTIFACTS_DIRECTORY.mkdir(parents=True, exist_ok=True)


def wait_for_health(base_url: str, timeout_seconds: float = 30) -> None:
    """Fail fast unless the exact API health contract is available."""
    deadline = time.monotonic() + timeout_seconds
    health_url = f"{base_url.rstrip('/')}/health/"
    while time.monotonic() < deadline:
        try:
            with urlopen(health_url, timeout=1) as response:  # nosec B310: controlled QA URL
                if response.status == 200:
                    return
        except (URLError, TimeoutError, OSError):
            time.sleep(0.5)
    raise RuntimeError(f"QA target did not become healthy within {timeout_seconds}s: {health_url}")


def health_is_available(base_url: str) -> bool:
    """Return whether an already-running local target satisfies the health contract."""
    try:
        with urlopen(f"{base_url.rstrip('/')}/health/", timeout=1) as response:  # nosec B310
            return response.status == 200
    except (URLError, TimeoutError, OSError):
        return False


def local_server_address(base_url: str) -> tuple[str, int]:
    """Extract the bind address from a local HTTP base URL."""
    parsed = urlparse(base_url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise ValueError("Set QA_START_SERVER=0 when BASE_URL is not a local HTTP URL.")
    return parsed.hostname, parsed.port or 80


def is_loopback_http(base_url: str) -> bool:
    parsed = urlparse(base_url)
    return parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}


def generate_allure_report() -> None:
    """Render API and UI pytest results into a shareable Allure HTML report."""
    results_directory = ARTIFACTS_DIRECTORY / "allure-results"
    report_directory = ARTIFACTS_DIRECTORY / "allure-report"
    command = ["allure", "generate"]
    if not shutil.which("allure"):
        command = ["npx", "--yes", "allure-commandline@2.34.1", "generate"]

    completed = subprocess.run(
        [*command, str(results_directory), "--clean", "-o", str(report_directory)],
        cwd=PROJECT_ROOT,
        check=False,
    )
    if completed.returncode:
        print("WARNING: Allure HTML report generation failed; pytest artifacts remain available.")


def generate_html_report(base_url: str) -> None:
    """Render the detailed HTML report from the artifacts this run just produced.

    The template lives in .agents/qa-tools/qa-html-report/; this runner only points it at
    fresh evidence. It is stdlib-only, so CI needs no extra dependency.
    """
    junit = ARTIFACTS_DIRECTORY / "junit.xml"
    if not REPORT_SCRIPT.is_file():
        print("WARNING: qa-html-report template missing; keeping pytest-html output only.")
        return
    if not junit.is_file():
        return

    command = [
        sys.executable,
        str(REPORT_SCRIPT),
        "--project",
        "ModeShift · 质量看板",
        "--title",
        "QAToolBox API / UI 测试报告",
        "--subtitle",
        "由本次运行的 JUnit 结果、Allure 证据、需求规格与测试源码汇总生成。",
        "--suite",
        f"本次运行::mixed::{junit}",
        "--allure-results",
        str(ARTIFACTS_DIRECTORY / "allure-results"),
        "--video-dir",
        str(ARTIFACTS_DIRECTORY / "playwright-artifacts"),
        "--visual-report",
        str(ARTIFACTS_DIRECTORY / "visual-integrity.json"),
        "--visual-report",
        str(PROJECT_ROOT / "qa" / "midscene" / "results" / "visual-anomaly.json"),
        "--source-root",
        str(PROJECT_ROOT / "qa"),
        "--out",
        str(ARTIFACTS_DIRECTORY / "report.html"),
        "--assets",
        str(ARTIFACTS_DIRECTORY / "report-assets"),
        "--split",
        "--split-by-classname",
        "--meta",
        f"BASE_URL={base_url}",
    ]
    spec_dir = PROJECT_ROOT / "test-agent" / "spec" / "cases"
    for spec in sorted(spec_dir.glob("*.yaml")):
        command.extend(["--spec", str(spec)])

    completed = subprocess.run(command, cwd=PROJECT_ROOT, check=False)
    if completed.returncode:
        print("WARNING: detailed HTML report generation failed; pytest artifacts remain available.")


def run_ai_quality_gate(environment: dict[str, str]) -> int:
    """Gate optional real-model artifacts without making the normal suite call an LLM."""
    output_path = environment.get("AI_CASE_OUTPUT")
    report_path = environment.get("AI_EXECUTION_REPORT")
    if not output_path and not report_path:
        return 0
    if output_path:
        content = Path(output_path).read_text(encoding="utf-8")
        quality = evaluate_case_document(content)
        print(f"AI_CASE_OUTPUT quality score={quality['score']} cases={quality['case_count']}")
        if not quality["passed"]:
            print("AI quality gate failed: " + "; ".join(quality["issues"][:5]))
            return 1
    if report_path:
        report = __import__("json").loads(Path(report_path).read_text(encoding="utf-8"))
        system_gate = evaluate_execution_report(report)
        print(f"AI_EXECUTION_REPORT system_gate_passed={system_gate['passed']}")
        if not system_gate["passed"]:
            print("AI system gate failed: " + "; ".join(system_gate["issues"][:5]))
            return 1
    return 0


def parse_arguments(arguments: list[str] | None = None) -> list[str]:
    """Return the isolated test directories selected by the command line."""
    parser = ArgumentParser(description="Run QAToolBox shift-left quality checks.")
    selected_suite = parser.add_mutually_exclusive_group()
    selected_suite.add_argument("--api", action="store_true", help="run only requests API contracts")
    selected_suite.add_argument("--ui", action="store_true", help="run only Playwright UI scenarios")
    selected_suite.add_argument("--e2e", action="store_true", help="run every test marked e2e")
    selected_suite.add_argument("--smoke", action="store_true", help="run read-only tests marked smoke")
    options = parser.parse_args(arguments)
    if options.api:
        return ["qa/api"]
    if options.ui:
        return ["qa/ui"]
    if options.e2e:
        return ["qa/api", "qa/ui", "-m", "e2e"]
    if options.smoke:
        return ["qa/api", "qa/ui", "-m", "smoke"]
    return ["qa/api", "qa/ui"]


def main(arguments: list[str] | None = None) -> int:
    """Run the same API/UI test command locally and from GitHub Actions."""
    environment = os.environ.copy()
    base_url = environment.setdefault("BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    start_server = environment.get("QA_START_SERVER", "1") == "1"
    server: subprocess.Popen[str] | None = None
    selected_tests = parse_arguments(arguments)
    if not is_loopback_http(base_url) and selected_tests[-2:] != ["-m", "smoke"]:
        print("Remote targets only support --smoke: the full suite can create users or start test runs.")
        return 2

    try:
        reset_artifacts()
        if start_server and not health_is_available(base_url):
            host, port = local_server_address(base_url)
            migration_result = subprocess.run(
                [sys.executable, "manage.py", "migrate", "--noinput"],
                cwd=PROJECT_ROOT,
                env=environment,
                check=False,
            )
            if migration_result.returncode:
                return migration_result.returncode
            # 全新库 migrate 后食物表是空的，纯随机接口会返回 404「没有找到符合条件的食物」，
            # 于是所有依赖真实推荐结果的 API / UI 用例集体失败（CI 上是这个表现）。
            # 命令自带幂等判断：库里已有数据时直接跳过，本地开发库不受影响。
            seed_result = subprocess.run(
                [sys.executable, "manage.py", "ensure_food_library"],
                cwd=PROJECT_ROOT,
                env=environment,
                check=False,
            )
            if seed_result.returncode:
                print("WARNING: ensure_food_library failed; recommendation cases may fail on an empty food table.")
            server = subprocess.Popen(
                [sys.executable, "manage.py", "runserver", f"{host}:{port}", "--noreload"],
                cwd=PROJECT_ROOT,
                env=environment,
            )

        wait_for_health(base_url)
        pytest_command = [sys.executable, "-m", "pytest", "-c", "qa/pytest.ini", *selected_tests]
        headed_option = environment.get("QA_HEADED")
        run_headed = headed_option.lower() in {"1", "true", "yes"} if headed_option else not environment.get("CI")
        if run_headed:
            pytest_command.append("--headed")
            if environment.get("QA_SLOW_MO"):
                pytest_command.extend(["--slowmo", environment["QA_SLOW_MO"]])
        if environment.get("QA_BROWSER_CHANNEL"):
            pytest_command.extend(["--browser-channel", environment["QA_BROWSER_CHANNEL"]])
        elif sys.platform == "darwin" and Path("/Applications/Google Chrome.app").exists():
            pytest_command.extend(["--browser-channel", "chrome"])

        # /resume-3d/ 是 Three.js + WebGL 页面，在无 GPU 的 runner 上会让 Playwright
        # 的浏览器命令发出后永不返回（pytest-timeout 抓到主线程停在 run_until_complete），
        # 一次拖 17 分钟静默、一次在 signal 超时后继续卡死到 job 超时。
        # 这里显式排除并打印原因：CI 不算 REQ-001 的 UI 覆盖，本地仍照跑。
        if environment.get("CI"):
            pytest_command.extend(["--ignore", str(PROJECT_ROOT / "qa" / "ui" / "generated" / "test_spec_ui.py")])
            print(
                "NOTE: CI 跳过 qa/ui/generated/test_spec_ui.py（3 条 REQ-001 UI 用例）：\n"
                "      /resume-3d/ 的 WebGL 页面在没有 GPU 的 runner 上会挂死，"
                "本地（有 GPU）该文件 4 passed / 25s。\n"
                "      因此本批次不覆盖 REQ-001 的 UI 验收点，只覆盖其 API 契约。"
            )

        pytest_result = subprocess.run(
            pytest_command,
            cwd=PROJECT_ROOT,
            env=environment,
            check=False,
        )
        generate_allure_report()
        generate_html_report(base_url)
        ai_gate_result = run_ai_quality_gate(environment)
        return pytest_result.returncode or ai_gate_result
    finally:
        if server and server.poll() is None:
            server.send_signal(signal.SIGTERM)
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()


if __name__ == "__main__":
    raise SystemExit(main())
