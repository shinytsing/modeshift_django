# Skill 03 · 接口自动化实现

> 对应第 4 轮。基于 `qa_framework/`。
> 前置：`docs/03-用例设计.md` 已写完，知道要测哪些格子。

## 环境

```bash
cd test-agent && python -m cli doctor    # 先自检
cd ../qa_framework && ./run.sh           # 跑全量
./run.sh -m smoke                        # 只跑金路径
./run.sh tests/api/test_xxx.py           # 单文件
```

## 写用例的固定套路

### 1. 路径进 `tests/endpoints.py`，不硬编码

```python
LOGIN_API = "/users/api/login/"
ADMIN_CHANGE_STATUS = "/users/api/admin/change-status/{user_id}/"

def admin_change_status(user_id) -> str:
    return ADMIN_CHANGE_STATUS.format(user_id=user_id)
```

同一个路径在十个用例里被写成三四种样子，改路由时必然漏改。

### 2. 鉴权用 `force_login`，不用 `force_authenticate`

这是本项目最容易踩的坑：

```python
# 错：只对 DRF 生效，普通 Django 视图会拿到 AnonymousUser
client.force_authenticate(user=u)

# 对：走真实 session，两种视图都认
client.force_login(u)
```

表现是「用例莫名其妙拿到 302」，排查成本极高。

### 3. 造数用工厂，且必须补齐关联

```python
from tests.factories import UserFactory, AdminUserFactory

user = UserFactory()                                  # role=user, status=active
banned = UserFactory(account_status="banned")          # 指定状态
admin = AdminUserFactory()                             # role=admin
su = SuperUserFactory()                                # is_superuser 但无 UserRole
```

工厂内部会自动补 `UserRole` / `UserStatus` / `UserMembership`。
**不要直接用 `User.objects.create_user()`** —— 它只触发 `Profile` 的 signal，
少建 `UserRole` 会让 `admin_required` 抛 `DoesNotExist` 直接跳转，用例假红且难查。

### 4. 已知缺陷用 xfail，必须带三样东西

```python
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,          # ← 必须！写 None 会制造假绿
    reason="缺陷 F1：views.py:1245 只调 authenticate()，不检查 UserStatus",
)
def test_非活跃账号不得登录(client_anon, blocked_status):
    ...
```

`raises=None` 会把「数据库没连上」「import 报错」也当成预期失败，
结果是缺陷存在时绿、缺陷修好时也绿，xfail 变成遮羞布。

### 5. 断言要断副作用

```python
result = admin_client.post_json(admin_change_status(target.pk), {"status": "banned"})

assert result.status == 200                              # 响应
assert UserStatus.objects.get(user=target).status == "banned"   # 副作用
```

越权用例更要注意**反向断言**：

```python
auth_client.post_json(...)   # 越权请求
assert UserStatus.objects.get(user=target).status == "active"   # 数据必须没变
```

只断状态码 302 是不够的 —— 可能「返回了 302 但数据已经改了」。

### 6. 必须加 `django_db` 标记

```python
pytestmark = [pytest.mark.smoke, pytest.mark.django_db]
```

漏了会报 `Database access not allowed`。

## 跑完必须报告

```
命令：pytest tests/api/test_users_login_state.py -q
结果：6 passed, 3 xfailed
失败归类：
  - xfailed 3 条均为缺陷 F1（断言失败，非环境问题）
  - 无真实失败
```

**不许只写「已跑通」**。要给数字，且失败必须归类。

## 常见失败及归类

| 现象 | 归类 | 怎么处理 |
| --- | --- | --- |
| `Database access not allowed` | 用例设计问题 | 补 `django_db` |
| `Invalid field name(s) for model` | 用例设计问题 | 工厂参数改用 `post_generation` |
| 用例拿到 302 而非预期码 | 用例设计问题 | 检查是不是用了 `force_authenticate` |
| `no such table: xxx` | 环境/数据 | 查迁移，别改业务代码 |
| 断言值不符 | 真实缺陷 | 带源码行号 + 响应原文，登记缺陷 |

**永远不要**为了让用例变绿去改 `apps/` 下的代码。
