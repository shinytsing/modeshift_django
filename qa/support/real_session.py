"""在真实开发库建一次性登录会话，供需要登录态的 UI 用例使用。

## 为什么必须用独立进程

pytest-django 一旦因某个 ``django_db`` 用例建过测试库，当前进程所有连接的
库名就变成 ``test_xxx``。此时在进程内 ``force_login``，用户和 session 都写进
测试库；而 ``runserver`` 读的是真实开发库，看不到这个 session ——
页面被重定向到登录页，所有登录态用例集体假失败。

假失败的典型表现（都在 CI 上出现过）：
- ``ReferenceError: showRatingModal is not defined``：拿到的是登录页，页面函数不存在
- ``Locator expected to be visible``：登录页没有业务控件
- ``页面可见内容过少 assert 68 > 100``：登录页只有几十个字

``qa/scripts/run_suite.py`` 一次 pytest 调用同时跑 ``qa/api`` 和 ``qa/ui``，
而 ``qa/api`` 里有 ``django_db`` 用例，所以这个坑在 CI 上必然触发；单独跑
``qa/ui`` 时反而是绿的 —— 这也是它长期没被发现的原因。

``django_db_blocker.unblock()`` 只解除访问限制，**不改变** ``connection.settings_dict["NAME"]``，
挡不住这个问题。唯一可靠做法是把建会话的 ORM 放到独立进程里跑，
那条连接的库名由 ``manage.py`` 重新从 settings 解析，永远指向真实库。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]


def run_orm(code: str) -> str:
    """在独立进程里对**真实库**执行 ORM 代码，返回 stdout 最后一行。

    需要"改真实库但结果又能被测试断言"的场景一律走这里，例如把过期边界改成
    ``created_at - 11min``：进程内 ``django_db_blocker.unblock()`` 只解除访问限制，
    连接仍然指向 ``test_xxx``，改了服务端也看不到。
    """
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
    env["PYTHONPATH"] = ""
    proc = subprocess.run(
        [sys.executable, str(ROOT / "manage.py"), "shell", "-c", code],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"manage.py shell 失败：{(proc.stderr or '')[-800:]}")
    lines = (proc.stdout or "").strip().splitlines()
    return lines[-1] if lines else ""


def create_session(prefix: str = "qa-ui") -> tuple[int, str]:
    """在真实开发库建临时用户并登录，返回 ``(pk, sessionid)``。"""
    ident = uuid4().hex
    code = (
        "from uuid import uuid4\n"
        "from django.contrib.auth import get_user_model\n"
        "from django.test import Client\n"
        f"ident = '{ident}'\n"
        f"user = get_user_model().objects.create_user("
        f"username=f'{prefix}-{{ident[:12]}}', "
        f"email=f'{prefix}-{{ident}}@example.invalid', password='{prefix}-only')\n"
        "client = Client(); client.force_login(user)\n"
        "print(f'{user.pk}|{client.cookies[\"sessionid\"].value}')\n"
    )
    pk, sessionid = run_orm(code).split("|", 1)
    return int(pk), sessionid


def delete_user(pk: int) -> None:
    """删除 ``create_session`` 建的临时用户；用同一套独立进程，避免删错库。"""
    run_orm(
        "from django.contrib.auth import get_user_model\n"
        f"get_user_model().objects.filter(pk={int(pk)}).delete()\n"
        "print('deleted')\n"
    )
