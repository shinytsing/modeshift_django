"""全局 fixture。

约定：
- fixture 只负责「准备干净的可重复环境」，不放业务断言。
- 外部网络 autouse 拦截，保证任何用例都不会真联网。
- 测试不依赖执行顺序：每个用例自己造数据，不用模块级全局变量。
"""

from __future__ import annotations

import pytest

from tests.factories import AdminUserFactory, SuperUserFactory, UserFactory
from tests.utils.client import AuthClient, anon_client
from tests.utils.external import NetworkGuard, install_network_guard


@pytest.fixture(scope="session", autouse=True)
def _block_external_network():
    """会话级：任何外部 HTTP/SMTP 调用都会被拦截并记录。"""
    guard = NetworkGuard()
    restore = install_network_guard(guard)
    yield guard
    restore()


@pytest.fixture
def guard(_block_external_network) -> NetworkGuard:
    """需要在用例里断言「没联网 / 联网了哪些」时注入。"""
    return _block_external_network


# --- 用户（三种身份，对应 02-业务梳理 的权限矩阵）---------------------------
@pytest.fixture
def user(db):
    """普通登录用户：UserRole(role=user) + UserStatus(active)。"""
    return UserFactory()


@pytest.fixture
def other_user(db):
    return UserFactory()


@pytest.fixture
def admin_user(db):
    """业务管理员：UserRole(role=admin)。admin_required 只认这个。"""
    return AdminUserFactory()


@pytest.fixture
def superuser(db):
    """Django 原生超管：is_superuser=True 但没有 UserRole。

    专门用来复现「超管进不了业务后台」（缺陷 F6），不要拿它当管理员用。
    """
    return SuperUserFactory()


# --- 客户端 -----------------------------------------------------------------
@pytest.fixture
def auth_client(user) -> AuthClient:
    return AuthClient(user=user)


@pytest.fixture
def admin_client(admin_user) -> AuthClient:
    return AuthClient(user=admin_user)


@pytest.fixture
def superuser_client(superuser) -> AuthClient:
    return AuthClient(user=superuser)


@pytest.fixture
def client_anon() -> AuthClient:
    return anon_client()
