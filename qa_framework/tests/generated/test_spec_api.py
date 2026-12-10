"""spec 生成的 API 用例

自动生成，请勿手改。改 spec/cases/REQ-001.yaml 后重新跑：
    python -m cli build

来源：spec/cases/REQ-001.yaml
生成条数：2
"""

from __future__ import annotations

import pytest

from tests.utils.schema import assert_json_schema



# REQ-001 ['AC-4']
@pytest.mark.parametrize("_", [None], ids=["REQ-001-04"])
def test_REQ_001_04(client_anon, _):
    """REQ-001-04 健康检查接口返回成功状态"""
    result = client_anon.get('/health/')

    assert result.status == 200, \
        f"期望 200，实际 {result.status}：{result.payload!r}"
    assert result.payload['status'] == 'healthy', f"字段 status 期望 'healthy'，实际 {result.payload['status']!r}"


# REQ-001 ['AC-5']
@pytest.mark.parametrize("_", [None], ids=["REQ-001-05"])
def test_REQ_001_05(client_anon, _):
    """REQ-001-05 健康检查接口无需鉴权即可访问"""
    result = client_anon.get('/health/')

    assert result.status == 200, \
        f"期望 200，实际 {result.status}：{result.payload!r}"
    assert result.payload['status'] == 'healthy', f"字段 status 期望 'healthy'，实际 {result.payload['status']!r}"

