"""带鉴权的客户端封装。

## 为什么用 force_login 而不是 force_authenticate

这个项目有两套视图：
- `apps.grading` 是 DRF ViewSet（`request.user` 由 DRF 认证类注入）
- `apps.users` / `apps.content` 是普通 Django 视图（`request.user` 由 AuthenticationMiddleware 从 session 注入）

`APIClient.force_authenticate(user=...)` 只设 `request._force_auth_user`，
**只有 DRF 认证类会读它**。对普通 Django 视图完全无效 —— `request.user` 仍是 AnonymousUser，
用例会莫名其妙拿到 302 跳转。

`force_login(user)` 走真实 session，两种视图都认，是唯一通用解。

## 为什么不用 HTTP 登录接口造登录态

登录接口本身是被测对象。用它造态会让一个登录 bug 染红全部用例，噪音盖住真问题。
登录接口单独用判定表用例覆盖（见 test_users_login_state.py）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from django.test import Client


@dataclass
class ApiResult:
    """统一响应对象，把「拆分响应」和「断言」解耦。"""

    status: int
    payload: Any
    headers: dict

    @property
    def ok(self) -> bool:
        return self.status < 400

    @property
    def text(self) -> str:
        return self.payload if isinstance(self.payload, str) else json.dumps(self.payload, ensure_ascii=False)


class AuthClient:
    """对 Django test Client 的薄封装：JSON 优先、session 登录、结果可读。"""

    def __init__(self, user: Any | None = None):
        self.client = Client()
        self.user = user
        if user is not None and user.is_authenticated:
            # session 登录：普通视图与 DRF 都认
            self.client.force_login(user)

    # --- 请求 ---------------------------------------------------------------
    def get(self, path: str, **params: Any) -> ApiResult:
        return self._to_result(self.client.get(path, data=params))

    def post_json(self, path: str, data: dict | None = None) -> ApiResult:
        """发 JSON body。users/content 的手写视图用 json.loads(request.body)，必须走这个。"""
        return self._to_result(
            self.client.post(path, data=json.dumps(data or {}), content_type="application/json")
        )

    def post_form(self, path: str, data: dict | None = None) -> ApiResult:
        """发表单。DRF 与 Django Form 视图用这个。"""
        return self._to_result(self.client.post(path, data=data or {}))

    def patch_json(self, path: str, data: dict | None = None) -> ApiResult:
        return self._to_result(
            self.client.patch(path, data=json.dumps(data or {}), content_type="application/json")
        )

    def delete(self, path: str) -> ApiResult:
        return self._to_result(self.client.delete(path))

    # --- 断言辅助 -----------------------------------------------------------
    @property
    def session(self) -> dict:
        return dict(self.client.session)

    @property
    def is_logged_in(self) -> bool:
        """session 里有没有登录态。用于抓「返回 200 但其实没登录」这类陷阱。"""
        return "_auth_user_id" in self.client.session

    # --- 内部 ---------------------------------------------------------------
    @staticmethod
    def _to_result(response) -> ApiResult:
        raw = response.content.decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except (ValueError, json.JSONDecodeError):
            payload = raw
        return ApiResult(status=response.status_code, payload=payload, headers=dict(response.headers))


def anon_client() -> AuthClient:
    """未登录客户端，用于鉴权边界用例。"""
    return AuthClient(user=None)
