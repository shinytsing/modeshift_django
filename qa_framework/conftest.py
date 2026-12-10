"""pytest 启动钩子。

放在框架根目录（不在 tests/ 下），保证在 conftest 之前执行，
早于 pytest-django 加载 ROOT_URLCONF。
"""

import tests.utils.bootstrap  # noqa: F401  只为触发 CWD 切换的副作用
