"""构建好看的 Allure 报告：补齐空面板 + 跨次保留 Trend。

## 为什么需要这个脚本

`allure generate --single-file` 默认只读测试结果，于是报告首页会出现四个空盒子：

- **TREND** —— 没有历史数据
- **CATEGORIES** —— 没提供 `categories.json`
- **ENVIRONMENT** —— 没提供 `environment.properties`
- **EXECUTORS** —— 没提供 `executor.json`

看起来像「报告没做完」。这个脚本在 generate 之前把这些元数据写进结果目录，
并把上一次的 `history/` 喂回去，让 Trend 从第二次运行起就有曲线。

## 用法

    python qa/tools/allure_build.py                 # 同时生成单文件版 + 普通版
    python qa/tools/allure_build.py --open          # 生成后直接打开单文件版

## 两种报告的区别

| 产物 | 用途 | 打开方式 |
|---|---|---|
| `qa/artifacts/allure-report/index.html` | 单文件，方便分享/双击打开 | 直接双击 |
| `qa/artifacts/allure-report-normal/` | 普通版，看用例详情和截图更清晰 | `python -m http.server 8123` 后用浏览器打开 |
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import webbrowser
from datetime import datetime
from pathlib import Path

QA = Path(__file__).resolve().parent.parent
ARTIFACTS = QA / "qa" / "artifacts"
RESULTS = ARTIFACTS / "allure-results"
REPORT_SINGLE = ARTIFACTS / "allure-report"
REPORT_NORMAL = ARTIFACTS / "allure-report-normal"
# 跨次保留的历史，放在 artifacts 下但不叫 allure-report，避免被 --clean 清掉
HISTORY_STORE = ARTIFACTS / ".allure-history"


def _write_environment() -> None:
    """填 ENVIRONMENT 面板。

    坑：Allure 用 Java 的 Properties 读这个文件，按 ISO-8859-1 解码，
    写中文会变成 `éi'ç ®` 这种乱码。所以 key 和 value 一律用 ASCII，
    需要中文说明的地方挪到 executor.json（JSON 按 UTF-8 读，没问题）。
    """
    import django

    rows = {
        "Project": "modeshift_django / QAToolBox",
        "Target URL": os.getenv("BASE_URL", "http://127.0.0.1:8000"),
        "Browser": "Google Chrome (system installed)",
        "Python": platform.python_version(),
        "Django": django.get_version(),
        "Platform": f"{platform.system()} {platform.release()}",
        "Run at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "Runner": "test-agent / qa_framework",
    }
    text = "\n".join(f"{k}={v}" for k, v in rows.items())
    (RESULTS / "environment.properties").write_text(text, encoding="iso-8859-1")


def _write_categories() -> None:
    """填 CATEGORIES 面板。分类口径按「该谁修」来分，不是按技术类型。"""
    categories = [
        {
            "name": "产品缺陷",
            "matchedStatuses": ["failed"],
            "messageRegex": ".*AssertionError.*",
        },
        {
            "name": "环境/依赖问题",
            "matchedStatuses": ["broken"],
            "messageRegex": ".*(OperationalError|ConnectionError|Timeout|no such table).*",
        },
        {
            "name": "用例自身问题",
            "matchedStatuses": ["broken", "failed"],
            "messageRegex": ".*(Locator|strict mode violation|TimeoutError).*",
        },
        {
            "name": "已忽略",
            "matchedStatuses": ["skipped"],
        },
    ]
    (RESULTS / "categories.json").write_text(
        json.dumps(categories, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _write_executor() -> None:
    """填 EXECUTORS 面板。"""
    executor = {
        "name": "test-agent",
        "type": "local",
        "buildName": f"local-{datetime.now():%Y%m%d-%H%M}",
        "buildUrl": "",
        "reportName": "QAToolBox 自动化测试报告",
    }
    (RESULTS / "executor.json").write_text(
        json.dumps(executor, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _restore_history() -> None:
    """把上次的 history 喂回结果目录，Trend 才有数据。"""
    if not HISTORY_STORE.exists():
        print("  · 首次运行，Trend 从下次开始有曲线")
        return
    target = RESULTS / "history"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(HISTORY_STORE, target)
    print(f"  · 已载入历史：{len(list(target.iterdir()))} 个文件")


def _save_history(full_report: Path) -> None:
    """把本次生成的 history 存起来，供下次使用。"""
    src = full_report / "history"
    if not src.exists():
        return
    if HISTORY_STORE.exists():
        shutil.rmtree(HISTORY_STORE)
    shutil.copytree(src, HISTORY_STORE)
    print(f"  · 已保存历史：{len(list(HISTORY_STORE.iterdir()))} 个文件")


def build(open_after: bool = False) -> int:
    if not RESULTS.exists() or not any(RESULTS.glob("*-result.json")):
        print("没有测试结果。先跑一次：")
        print("  cd qa && pytest ui --browser-channel=chrome")
        return 1

    print("构建 Allure 报告")
    print("  · 写入环境信息 / 分类 / 执行者")
    _write_environment()
    _write_categories()
    _write_executor()
    _restore_history()

    # 先出完整版，目的是拿到它生成的 history/
    tmp_full = ARTIFACTS / ".allure-full"
    if tmp_full.exists():
        shutil.rmtree(tmp_full)

    print("  · 生成完整版（用于提取 history）")
    r = subprocess.run(
        ["allure", "generate", str(RESULTS), "-o", str(tmp_full), "--clean"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        print(r.stderr[-800:])
        return r.returncode

    _save_history(tmp_full)

    # 保留一份普通版：本地看详情、截图附件更完整
    if REPORT_NORMAL.exists():
        shutil.rmtree(REPORT_NORMAL)
    shutil.copytree(tmp_full, REPORT_NORMAL)
    print("  · 已生成普通版（本地 http 服务查看）")

    shutil.rmtree(tmp_full, ignore_errors=True)

    # 再出单文件版，给用户直接双击打开
    print("  · 生成单文件版")
    r = subprocess.run(
        ["allure", "generate", str(RESULTS), "-o", str(REPORT_SINGLE), "--clean", "--single-file"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        print(r.stderr[-800:])
        return r.returncode

    single_mb = (REPORT_SINGLE / "index.html").stat().st_size / 1024 / 1024
    normal_mb = sum(f.stat().st_size for f in REPORT_NORMAL.rglob("*") if f.is_file()) / 1024 / 1024
    print(f"\n完成：")
    print(f"  单文件版：{REPORT_SINGLE / 'index.html'} ({single_mb:.1f} MB，双击打开）")
    print(f"  普通版：  {REPORT_NORMAL} ({normal_mb:.1f} MB，建议 http 服务查看详情）")

    if open_after:
        webbrowser.open((REPORT_SINGLE / "index.html").as_uri())
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 Allure 报告")
    parser.add_argument("--open", action="store_true", help="生成后打开")
    args = parser.parse_args()
    return build(args.open)


if __name__ == "__main__":
    sys.exit(main())
