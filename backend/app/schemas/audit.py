"""审计结果数据契约。

P0 的产出不是「报告文案」，而是**可重复计算的审计事实**：每个接口一行
``InterfaceCheck``，报告由这些结构化事实渲染，禁止手写结论。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CheckStatus(StrEnum):
    OK = "ok"                       # 接口可用，返回符合预期
    PARTIAL = "partial"             # 可用但字段缺失/覆盖不足
    NO_PERMISSION = "no_permission"  # 积分不足或无权限
    RATE_LIMITED = "rate_limited"   # 触发频次限制
    TOKEN_INVALID = "token_invalid"
    PARAM_ERROR = "param_error"
    API_NOT_FOUND = "api_not_found"  # 接口名不存在
    NETWORK_ERROR = "network_error"
    SERVER_ERROR = "server_error"
    NOT_TESTED = "not_tested"


SUCCESS_STATES = {CheckStatus.OK, CheckStatus.PARTIAL}


class InterfaceCheck(BaseModel):
    model_config = ConfigDict(extra="ignore")

    api: str
    group: str = "misc"
    status: str = CheckStatus.NOT_TESTED.value
    rows: int = 0
    fields: list[str] = Field(default_factory=list)
    earliest_date: str = "unknown"
    latest_date: str = "unknown"
    max_rows_observed: int | None = None
    truncated: bool = False
    elapsed_ms: int = 0
    http_status: int | None = None
    code: int | None = None
    msg: str = ""
    sample_path: str | None = None
    notes: str = ""
    params: dict[str, Any] = Field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in {s.value for s in SUCCESS_STATES}

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump()
