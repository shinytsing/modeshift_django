"""测试框架的会话初始化。

⚠️ 这不是「为了迁就测试改业务代码」，而是把「import 期副作用」从项目目录挪到临时目录。

现状证据：
- apps/tools/services/cookie_manager.py:308  模块级 `cookie_manager = CookieManager()`
- apps/tools/services/cookie_manager.py:25   __init__ 里执行 Path("cookies").mkdir()
- apps/tools/services/clash_service.py:729   模块级 `clash_service = ClashEmbeddedService()`
- apps/tools/services/clash_service.py:40    __init__ 里执行 BASE_DIR/clash_embedded.mkdir()
- apps/tools/urls.py:418                     import clash_views 时即触发上面两个单例

后果（与用例内容无关，却决定红绿）：
1. 只要 ROOT_URLCONF 被加载 —— 任何走 HTTP 的用例都会 —— import 期就往项目目录写文件；
2. 目标目录**已存在**时，在本机上会直接抛 FileExistsError
   （实测：`Path(.../clash_embedded).mkdir(exist_ok=True)` 在目录已存在时报 EEXIST）。
   也就是说，同一个用例在「目录不存在」的机器上绿、在「目录已存在」的机器上红；
3. 目录本身没有写权限时同样失败。

处理方式：pytest 启动时把 CWD 切到临时目录，import 期产生的相对路径副作用落进 tmp；
绝对路径那处（BASE_DIR/clash_embedded）由 qafw_config/settings/test.py 覆盖 BASE_DIR 解决。
被测项目代码一行不改。业务侧的正解是「单例改懒加载 / 不把 mkdir 放进 __init__」，
这一条单独提，不混在测试框架的改动里。
"""

from __future__ import annotations

import os
import tempfile

_runtime_dir = tempfile.mkdtemp(prefix="qafw-runtime-")
os.chdir(_runtime_dir)
