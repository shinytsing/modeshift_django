"""测试支撑工具包。

对外只暴露三类能力：
- client: 带鉴权的 API 客户端封装
- schema: 响应结构校验（HTTP 状态 -> schema -> 业务语义 三层断言）
- external: 外部依赖打桩注册表
"""
