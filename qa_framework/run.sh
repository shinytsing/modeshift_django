#!/usr/bin/env bash
# 统一入口：避免每个人记不同的命令参数，也避免 pytest.ini 的 rootdir 推断差异。
# 用法：
#   ./run.sh            全量
#   ./run.sh -m smoke   只跑金路径
#   ./run.sh --cov      带覆盖率
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-$HERE/../.venv311/bin/python}"

# 允许 PYTHON 传裸命令名（CI 上常见 PYTHON=python）。
# [[ -x "python" ]] 检查的是当前目录下名为 python 的文件，裸命令名必然判失败，
# 所以先按 PATH 解析成绝对路径再交给下面的 -x 检查。
if [[ "$PYTHON" != */* ]]; then
  PYTHON="$(command -v "$PYTHON" 2>/dev/null || echo "$PYTHON")"
fi

if [[ ! -x "$PYTHON" ]]; then
  echo "[run.sh] 找不到解释器: $PYTHON" >&2
  echo "        可用 PYTHON=/path/to/python ./run.sh 覆盖" >&2
  exit 127
fi

cd "$HERE"
# 注意：不要在这里 mkdir reports。
# 本框架在 tests/utils/bootstrap.py 里把 CWD 切到了临时目录，任何「相对当前目录」的创建都会落进 tmp；
# 而 pytest 的 --junitxml 会在写文件时自动建父目录，所以这里只需保证路径是绝对的即可。

# 注意：报告路径必须是绝对路径。
# 本框架在 tests/utils/bootstrap.py 里把 CWD 切到了临时目录（绕开被测项目 import 期落盘），
# pytest 写入相对路径时会跟着 CWD 跑，做出来的报告会散落到 /var/folders 下找不到。
if [[ "${1:-}" == "--cov" ]]; then
  shift
  exec "$PYTHON" -m pytest --rootdir="$HERE" "$HERE/tests" "$@" \
    --cov="$HERE/../apps/grading" \
    --cov-report=term-missing \
    --cov-report="xml:$HERE/reports/coverage.xml" \
    --junitxml="$HERE/reports/junit.xml"
fi

exec "$PYTHON" -m pytest --rootdir="$HERE" "$HERE/tests" "$@"
