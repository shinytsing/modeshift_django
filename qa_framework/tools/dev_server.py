"""本地开发服务器启动器（含一个环境兼容补丁）。

为什么需要这个文件，而不是直接 `python manage.py runserver`：

本机 Python 运行环境注入了一个 sitecustomize 钩子，它把 `pathlib.Path.mkdir` 的
`exist_ok=True` 语义弄坏了 —— 对**已存在**的目录仍然抛 FileExistsError。

实测对照（同一个目录，已存在）：
    os.makedirs(d, exist_ok=True)  -> None          # 正常
    Path(d).mkdir(exist_ok=True)   -> FileExistsError  # 异常
    Path(d).exists()               -> True

而标准 CPython 里 `Path.mkdir(exist_ok=True)` 对已存在目录应静默返回。
所以这是**运行环境的缺陷，不是被测项目的问题**。

被测项目恰好在 import 阶段调用 Path.mkdir：
    apps/tools/services/cookie_manager.py:25   Path("cookies").mkdir(exist_ok=True)
    apps/tools/services/clash_service.py:40    (BASE_DIR/"clash_embedded").mkdir(exist_ok=True)
导致服务根本起不来。

本文件只做一件事：把 Path.mkdir 恢复成标准语义，然后原样执行 manage.py。
不修改项目任何文件，也不改变业务行为。

用法：
    ../.venv311/bin/python qa_framework/tools/dev_server.py [端口]
"""

from __future__ import annotations

import os
import pathlib
import runpy
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def patch_pathlib_mkdir() -> None:
    """恢复 Path.mkdir 的标准 exist_ok 语义。"""
    original = pathlib.Path.mkdir

    def mkdir(self, mode: int = 0o777, parents: bool = False, exist_ok: bool = False):
        # 仅修补「已存在 + exist_ok」这一种被环境破坏的情况，其余行为完全交给原实现
        if exist_ok and self.is_dir():
            return None
        return original(self, mode=mode, parents=parents, exist_ok=exist_ok)

    pathlib.Path.mkdir = mkdir


def main() -> None:
    patch_pathlib_mkdir()

    port = sys.argv[1] if len(sys.argv) > 1 else "8000"

    os.chdir(PROJECT_ROOT)
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

    print(f"[dev_server] root={PROJECT_ROOT} settings={os.environ['DJANGO_SETTINGS_MODULE']} port={port}")

    # --noreload：避免 autoreload 子进程绕过本补丁再次触发 mkdir 异常
    sys.argv = ["manage.py", "runserver", f"127.0.0.1:{port}", "--noreload"]
    runpy.run_path(str(PROJECT_ROOT / "manage.py"), run_name="__main__")


if __name__ == "__main__":
    main()
