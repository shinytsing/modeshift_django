"""外部依赖打桩。

本项目的真实风险点：apps/tools/services 下大量 boss_zhipin_* / 第三方 AI / 邮件 / Celery。
测试里一旦真调用，会出现「本地绿、CI 红」「跑到别人接口上」「跑一次花 3 分钟」。

策略：在 conftest 里 autouse 一层「出口级」拦截，而不是逐个 mock 业务函数。
拦截点选在库层（requests / httpx / smtplib / urllib3），
这样无论业务代码怎么写，都出不去网。
"""

from __future__ import annotations

from dataclasses import dataclass, field


class ExternalCallBlocked(RuntimeError):
    """测试期间发生了未打桩的外部调用。"""


@dataclass
class NetworkGuard:
    """记录被拦截的外部请求，便于用例断言「确实没联网」或排查漏打桩。"""

    allowed_hosts: set[str] = field(default_factory=set)
    blocked: list[str] = field(default_factory=list)

    def is_allowed(self, url: str) -> bool:
        if not self.allowed_hosts:
            return False
        return any(host in url for host in self.allowed_hosts)

    def record(self, url: str) -> None:
        self.blocked.append(url)


def install_network_guard(guard: NetworkGuard):
    """把 requests / httpx 的 send 层替换成受控实现，返回 restore 回调。"""
    patches = []

    try:
        import requests.adapters as requests_adapters
        from requests.exceptions import ConnectionError as RequestsConnectionError
        from requests.models import Response

        original_send = requests_adapters.HTTPAdapter.send

        def guarded_send(self, request, *args, **kwargs):
            if guard.is_allowed(request.url):
                return original_send(self, request, *args, **kwargs)
            guard.record(f"requests {request.method} {request.url}")
            raise RequestsConnectionError(f"[qafw] 测试期间禁止外部调用: {request.method} {request.url}")

        requests_adapters.HTTPAdapter.send = guarded_send
        patches.append(lambda: setattr(requests_adapters.HTTPAdapter, "send", original_send))
    except ImportError:  # pragma: no cover
        pass

    try:
        import httpx

        original_transport = httpx.HTTPTransport.handle_request

        def guarded_handle(self, request):
            if guard.is_allowed(str(request.url)):
                return original_transport(self, request)
            guard.record(f"httpx {request.method} {request.url}")
            raise httpx.ConnectError(f"[qafw] 测试期间禁止外部调用: {request.method} {request.url}", request=request)

        httpx.HTTPTransport.handle_request = guarded_handle
        patches.append(lambda: setattr(httpx.HTTPTransport, "handle_request", original_transport))
    except ImportError:  # pragma: no cover
        pass

    try:
        import smtplib

        original_smtp = smtplib.SMTP.connect

        def guarded_connect(self, host="localhost", port=0, *args, **kwargs):
            guard.record(f"smtp {host}:{port}")
            raise ConnectionRefusedError(f"[qafw] 测试期间禁止外部 SMTP: {host}:{port}")

        smtplib.SMTP.connect = guarded_connect
        patches.append(lambda: setattr(smtplib.SMTP, "connect", original_smtp))
    except ImportError:  # pragma: no cover
        pass

    def restore() -> None:
        for undo in reversed(patches):
            undo()

    return restore
