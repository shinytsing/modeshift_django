"""缺陷复现：不存在的 task_id 返回 500，而不是 404。

这一条是「执行阶段失败必须给证据」的示范用例，故意让它红。

事实链：
1. apps/grading/views.py:746 用 get_object_or_404(...) 查不到时抛 Http404；
2. apps/grading/views.py:764 的 `except Exception as e` 把 Http404 一起吞了；
3. 结果返回 500 + `{'error': 'No HomeworkSubmission matches the given query.'}`。

为什么这是 bug 而不是「无所谓」：
- 语义错误：404（你没这单）被报成 500（服务端崩了），监控里会变成假告警，真实故障被稀释；
- 信息泄露：把 ORM 的原始异常文本透给客户端；
- 客户端行为错：前端按 500 处理会走重试，按 404 会走「任务已删除」，重试是错的。

修复建议（等这批用例绿了再单独提 PR）：
    from django.http import Http404
    except Http404:
        raise
    except Exception as e:
        ...

在修复合入前，本用例保持红；打上 xfail 会把「已知缺陷」和「未知回归」区分开，
所以这里用 strict xfail：一旦修复，它会变成 XPASS 并强制我们回来删标记，
避免缺陷修好了却没人知道。
"""

from __future__ import annotations

import pytest

from tests.endpoints import submission_status

pytestmark = [pytest.mark.business]


@pytest.mark.xfail(
    reason="apps/grading/views.py:764 的 except Exception 吞掉了 get_object_or_404 的 Http404，"
    "导致 404 变成 500（已知缺陷，待修）",
    strict=True,
    raises=None,
)
def test_不存在的任务应返回404而不是500(auth_client):
    result = auth_client.get(submission_status("00000000-0000-0000-0000-000000000000"))

    assert result.status == 404, (
        f"不存在的资源应返回 404，实际 {result.status}，body={result.payload!r}\n"
        "证据：该 task_id 在 DB 中不存在，get_object_or_404 抛出 Http404，"
        "被视图层 except Exception 捕获后转成 500"
    )
