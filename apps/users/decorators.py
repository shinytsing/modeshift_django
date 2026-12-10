"""用户权限装饰器。

## 为什么放在这里

`admin_required` 原本定义在 `apps/content/views.py`，但它是「判断用户是不是管理员」，
属于 users 域的职责，却被 users 反向依赖 —— 典型的循环依赖隐患。

content 域因数据表被迁移删除而整体移除时，这个装饰器必须保留（users 还在用），
所以迁到 users 域。行为与原实现完全一致，未做任何语义改动：

- 未登录 → 提示 + 跳登录页
- 非管理员 → 提示 + 跳首页
- 注意：返回的是 302 跳转，不是 403。这是项目既有的「页面型」权限模型，
  对 AJAX 不友好（缺陷 F3），本次迁移不改变这一点，避免顺手改坏行为。
"""

from __future__ import annotations

from django.contrib import messages
from django.shortcuts import redirect

from apps.users.models import UserRole


def admin_required(view_func):
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            messages.error(request, "请先登录")
            return redirect("users:login")

        try:
            user_role = request.user.role
            if not user_role.is_admin:
                messages.error(request, "您没有管理员权限")
                return redirect("home")
        except UserRole.DoesNotExist:
            messages.error(request, "您没有管理员权限")
            return redirect("home")

        return view_func(request, *args, **kwargs)

    return wrapper
