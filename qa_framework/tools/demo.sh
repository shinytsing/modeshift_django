#!/usr/bin/env bash
# 一键演示：起服务 -> 跑接口契约 -> 跑 UI -> 收工。
#
# 用法：
#   ./qa_framework/tools/demo.sh            # 默认端口 8011
#   ./qa_framework/tools/demo.sh 8022
#
# 说明：
# - 用 qa_framework/tools/envfix 里的 sitecustomize 修复本机 Path.mkdir 缺陷，
#   否则被测项目在 import 阶段就会因为 cookies/ 已存在而起不来（详见该文件注释）。
# - UI 用系统 Chrome（--browser-channel=chrome），因为 Playwright 1.40 自带的
#   Chromium 120 在 macOS 27 上启动即崩（exit 133）。
set -uo pipefail

PORT="${1:-8011}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PY="$ROOT/.venv311/bin/python"
ENVFIX="$HERE/envfix"
BASE="http://127.0.0.1:$PORT"

cd "$ROOT"

echo "==> 1/4 启动服务 (127.0.0.1:$PORT)"
PYTHONPATH="$ENVFIX" "$PY" qa_framework/tools/dev_server.py "$PORT" >/tmp/modeshift-demo-server.log 2>&1 &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null' EXIT

for i in $(seq 1 40); do
  if curl -sf -o /dev/null "$BASE/health/"; then break; fi
  sleep 0.5
done
if ! curl -sf -o /dev/null "$BASE/health/"; then
  echo "!! 服务未起来，日志："; tail -20 /tmp/modeshift-demo-server.log; exit 1
fi
echo "    健康检查通过: $(curl -s "$BASE/health/")"

echo
echo "==> 2/4 接口契约测试（qa_framework，进程内 sqlite）"
cd "$ROOT/qa_framework" && "$PY" -m pytest --rootdir="$ROOT/qa_framework" "$ROOT/qa_framework/tests" -q
API_RC=$?

echo
echo "==> 3/4 接口契约测试（qa/api，对真实服务发 HTTP）"
rm -rf /var/folders/*/*/T/pytest-of-* 2>/dev/null
cd "$ROOT/qa" && BASE_URL="$BASE" PYTHONPATH="$ENVFIX" "$PY" -m pytest api -q --no-header
HTTP_API_RC=$?

echo
echo "==> 4/4 UI 测试（Playwright + 系统 Chrome）"
BASE_URL="$BASE" PYTHONPATH="$ENVFIX" "$PY" -m pytest ui -q --no-header --browser-channel=chrome
UI_RC=$?

echo
echo "==== 汇总 ===="
echo "qa_framework 接口契约 : $([ $API_RC -eq 0 ] && echo PASS || echo FAIL)"
echo "qa/api 真实 HTTP      : $([ $HTTP_API_RC -eq 0 ] && echo PASS || echo FAIL)"
echo "UI (Playwright)       : $([ $UI_RC -eq 0 ] && echo PASS || echo FAIL)"
echo "报告: qa_framework/reports/  与  qa/qa/artifacts/report.html"

[[ $API_RC -eq 0 && $HTTP_API_RC -eq 0 && $UI_RC -eq 0 ]]
