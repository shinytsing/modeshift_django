"""离线自测：不调真实模型，验证「gen → midscene → gate」接线是否通。

## 为什么需要这个

真实模型额度会耗尽、网络会断、代理会挂。如果只在「额度充足」时才能验证链路，
那么每次额度用完，就不知道是链路坏了还是额度没了。

这个脚本用本地 mock 替换模型，把整条链路的**接线**跑一遍：

- mock 一个 OpenAI 兼容的 /chat/completions，返回固定的合法 YAML
- 让 gen 指向它，确认生成、校验、落盘都正常
- 用一份预置的执行结果跑 gate，确认门禁判定正常

它验证的是「管道没接错」，不是「模型答得好不好」。后者只能靠真实模型。

用法：
    python test-agent/tools/offline_selftest.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
PY = PROJECT / ".venv311" / "bin" / "python"
ENVFIX = PROJECT / "qa_framework" / "tools" / "envfix"

# mock 模型返回的固定用例。刻意包含一条会被校验器拦下的弱断言，
# 用来验证「校验 → 回喂 → 重试」这条路径真的会走。
MOCK_YAML = """\
- id: MOCK-001
  title: 首页展示品牌标题
  type: ui
  priority: P1
  page: ''
  needs_auth: false
  steps:
  - 打开首页
  assertions:
  - 页面标题包含 ModeShift
- id: MOCK-002
  title: 帮助中心展示标题
  type: ui
  priority: P2
  page: help/
  needs_auth: false
  steps:
  - 打开帮助页
  assertions:
  - 页面主标题为 帮助中心
"""


class MockHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        messages = body.get("messages", [])
        last = messages[-1].get("content", "") if messages else ""

        # 如果收到「请修正」的追问，说明校验器起作用了，返回修正版
        content = MOCK_YAML
        payload = {
            "choices": [{"message": {"role": "assistant", "content": content}}],
        }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def main() -> int:
    server = HTTPServer(("127.0.0.1", 0), MockHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    print(f"mock 模型启动在 127.0.0.1:{port}")

    failures = []

    # --- 1. gen：指向 mock，验证生成与校验 ---
    tmp = Path(tempfile.mkdtemp(prefix="selftest-"))
    out = tmp / "cases.yaml"
    rejected = tmp / "rejected.json"
    (tmp / "mock.yaml").write_text(MOCK_YAML, encoding="utf-8")

    # 生成器会把脆弱断言回喂给模型要求修正。mock 必须提供一份修正版，
    # 否则三次重试都返回同样的坏用例，最终不产出文件——这不是链路 bug，
    # 是 mock 没演完「校验 → 回喂 → 重试」这场戏。
    fixed_yaml = MOCK_YAML.replace(
        '- 页面主标题为 帮助中心',
        '- 页面上同时能看到"帮助中心"这几个字',
    )
    if fixed_yaml == MOCK_YAML:
        raise AssertionError("修正版 mock 没有变化，检查 MOCK_YAML 里的脆弱断言文案")
    (tmp / "mock_fixed.yaml").write_text(fixed_yaml, encoding="utf-8")

    env = {
        **os.environ,
        "PYTHONPATH": str(ENVFIX),
        "DEEPSEEK_API_KEY": "mock",
    }

    # 用脚本文件而不是 -c 长字符串：引号嵌套太多，容易写出难以排查的语法错误
    script = tmp / "run_gen.py"
    script.write_text(
        "import json, sys, pathlib\n"
        f"sys.path.insert(0, r'{PROJECT / 'test-agent'}')\n"
        "from cli import gen as gn\n"
        f"gn._chat = lambda messages, model, timeout=180: open(\n"
        f"    r'{tmp / 'mock_fixed.yaml'}' if any(\n"
        "        '请修正' in (m.get('content') or '') for m in messages\n"
        f"    ) else r'{tmp / 'mock.yaml'}', encoding='utf-8').read()\n"
        "cands = [{'path': '', 'view': 'home', 'needs_auth': False},\n"
        "         {'path': 'help/', 'view': 'help', 'needs_auth': False}]\n"
        f"stats = gn.generate(cands, pathlib.Path(r'{out}'), pathlib.Path(r'{rejected}'),\n"
        "                    per_batch=2, base_url='http://127.0.0.1:1')\n"
        "print(json.dumps(stats, ensure_ascii=False, default=str))\n",
        encoding="utf-8",
    )

    r = subprocess.run([str(PY), str(script)], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        failures.append(f"gen 失败：{r.stderr[-400:]}")
        print("  [FAIL] gen")
    elif not out.exists():
        failures.append("gen 没有产出用例文件")
        print("  [FAIL] gen 未产出文件")
    else:
        n = out.read_text(encoding="utf-8").count("- id:")
        print(f"  [PASS] gen 产出 {n} 条用例")
        if n != 2:
            failures.append(f"期望 2 条，实际 {n} 条")

    # --- 2. gate：用预置结果验证判定 ---
    results_dir = PROJECT / "qa" / "midscene" / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    results_file = results_dir / "midscene-results.json"
    backup = None
    if results_file.exists():
        backup = results_file.read_text(encoding="utf-8")

    try:
        results_file.write_text(json.dumps({
            "total": 2, "passed": 1, "failed": 1,
            "results": [
                {"id": "MOCK-001", "title": "首页", "page": "", "needs_auth": False,
                 "priority": "P1", "passed": True, "duration_ms": 100,
                 "failed_assertion": None, "error": None, "screenshot": None},
                {"id": "MOCK-002", "title": "帮助页", "page": "help/", "needs_auth": False,
                 "priority": "P2", "passed": False, "duration_ms": 200,
                 "failed_assertion": "页面主标题为 帮助中心", "error": "mock 失败",
                 "screenshot": None},
            ],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        r = subprocess.run(
            [str(PY), "-m", "pytest", "ai_gate", "-q", "--no-header", "-p", "no:cacheprovider"],
            cwd=str(PROJECT / "qa"), capture_output=True, text=True, env=env,
        )
        out_text = r.stdout + r.stderr
        if "1 failed" in out_text and "1 passed" in out_text:
            print("  [PASS] gate 正确判定 1 通过 1 失败")
        else:
            failures.append(f"gate 判定异常：{out_text[-300:]}")
            print("  [FAIL] gate 判定不符合预期")
    finally:
        if backup is not None:
            results_file.write_text(backup, encoding="utf-8")
        else:
            results_file.unlink(missing_ok=True)

    server.shutdown()

    print()
    if failures:
        print(f"离线自测失败 {len(failures)} 项：")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("离线自测通过：gen 与 gate 接线正常（未验证模型质量）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
