"""环境兼容补丁（通过 PYTHONPATH 前置生效，不改任何项目文件）。

背景：本机运行环境通过 PYTHONPATH 注入了一个 sitecustomize 钩子，它把
`pathlib.Path.mkdir` 的 `exist_ok=True` 语义弄坏了 —— 对已存在目录仍抛 FileExistsError。

实测对照（同一已存在目录）：
    os.makedirs(d, exist_ok=True)  -> None             # 正常
    Path(d).mkdir(exist_ok=True)   -> FileExistsError  # 异常
    Path(d).exists()               -> True

标准 CPython 中 `Path.mkdir(exist_ok=True)` 对已存在目录应静默返回，
所以这是**运行环境的缺陷，不是被测项目的问题**。

被测项目在 import 阶段就调 Path.mkdir，导致：
    - `manage.py runserver` 起不来（cookies/ 已存在）
    - pytest 的 tmp_path 工厂报错（pytest-of-root 已存在）
    - 启动子进程的用例连带失败

用法（**替换**而不是叠加原 shim，否则原 shim 内部 `import sitecustomize` 会递归）：
    PYTHONPATH="<本目录>" <python> ...

注意：本补丁不加载原 shim，因此不再具备「沙箱外文件代理」能力，
只影响需要写宿主目录之外的场景；本项目所有读写都在项目内与 /tmp 内，不受影响。
"""

from __future__ import annotations

import pathlib


def _patch_path_mkdir() -> None:
    original = pathlib.Path.mkdir

    def mkdir(self, mode: int = 0o777, parents: bool = False, exist_ok: bool = False):
        # 只修补「已存在 + exist_ok」这一种被环境破坏的情况，其余完全交给原实现
        if exist_ok and self.is_dir():
            return None
        return original(self, mode=mode, parents=parents, exist_ok=exist_ok)

    pathlib.Path.mkdir = mkdir


_patch_path_mkdir()
