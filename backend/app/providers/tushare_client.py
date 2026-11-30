"""Tushare Pro 客户端（直连 HTTP，不依赖 tushare SDK）。

为什么不用官方 SDK：SDK 内部自带日志/重试/异常包装，会吞掉 HTTP 状态码与原始
错误码，而 P0 审计恰恰需要**原始错误码**来判断「无权限 / 频次超限 / 参数错」。
Tushare Pro 本质是 JSON-RPC over HTTPS POST，直接调用更透明。

约束：
* 主结构化数据源，禁止调用额外付费的 ``news`` / ``anns_d``；
* 每次调用前经 ``RateLimiter`` 限速，网络/限频错误可重试，权限错误不重试；
* 所有返回值统一为 ``TushareResponse``，审计脚本据此生成事实表格。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import pandas as pd
import requests

from ..core.config import Settings, get_settings
from ..core.logging import get_logger
from ..schemas.audit import CheckStatus
from .base import (
    CircuitBreaker,
    CircuitOpenError,
    NetworkError,
    ParamError,
    PermissionDeniedError,
    ProviderError,
    RateLimiter,
    RateLimitedError,
    retry_call,
)

logger = get_logger(__name__)

_PERMISSION_HINTS = ("权限", "积分", "没有访问该接口", "无权限", "无权访问")
_RATE_HINTS = ("每分钟", "频率", "访问太快", "超过访问", "too many", "频率限制")
_TOKEN_HINTS = ("token不对", "token 不对", "token错误", "无效的token")
_PARAM_HINTS = ("参数", "不能为空", "不存在", "格式错误", "offset", "limit")
_NETWORK_HINTS = ("timed out", "timeout", "connection", "请求超时", "网络")

# Tushare 官方错误码（部分）
CODE_TOKEN_INVALID = 40101


@dataclass
class TushareResponse:
    api: str
    status: str
    code: int | None = None
    msg: str = ""
    http_status: int | None = None
    fields: list[str] = field(default_factory=list)
    items: list[list[Any]] = field(default_factory=list)
    elapsed_ms: int = 0
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in (CheckStatus.OK.value, CheckStatus.PARTIAL.value)

    @property
    def rows(self) -> int:
        return len(self.items)

    def records(self) -> list[dict[str, Any]]:
        return [dict(zip(self.fields, row)) for row in self.items]

    def to_frame(self) -> pd.DataFrame:
        if not self.items:
            return pd.DataFrame(columns=self.fields)
        return pd.DataFrame(self.items, columns=self.fields)

    def short_msg(self, limit: int = 160) -> str:
        text = (self.msg or "").replace("\n", " ").strip()
        return text[:limit]


class TushareClient:
    def __init__(
        self,
        token: str | None = None,
        *,
        settings: Settings | None = None,
        session: requests.Session | None = None,
        sleep_fn=time.sleep,
        clock=time.monotonic,
        circuit_breaker: CircuitBreaker | None = None,
    ):
        self.settings = settings or get_settings()
        self.token = (token if token is not None else self.settings.tushare_token).strip()
        self._sleep = sleep_fn
        self._limiter = RateLimiter(
            self.settings.tushare_rate_limit_per_min, clock=clock, sleep_fn=sleep_fn
        )
        self._breaker = circuit_breaker or CircuitBreaker(
            name="tushare", failure_threshold=5, base_backoff=30.0, max_backoff=300.0,
        )
        self._counter_lock = threading.Lock()
        self._thread_local = threading.local()
        self._shared_session = session
        if session is not None:
            session.trust_env = self.settings.http_trust_env
            session.headers.update(
                {"Content-Type": "application/json", "User-Agent": self.settings.http_user_agent}
            )
        self.request_count = 0
        self.failure_count = 0

    def _inc_request(self) -> None:
        with self._counter_lock:
            self.request_count += 1

    def _inc_failure(self) -> None:
        with self._counter_lock:
            self.failure_count += 1

    # ------------------------------------------------------------------ session
    @property
    def _session(self) -> requests.Session:
        """每个线程一个 Session：并发取数时避免共享连接池的状态竞争。"""
        if self._shared_session is not None:
            return self._shared_session
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = requests.Session()
            session.trust_env = self.settings.http_trust_env
            session.headers.update(
                {"Content-Type": "application/json", "User-Agent": self.settings.http_user_agent}
            )
            self._thread_local.session = session
        return session

    # ------------------------------------------------------------------ public
    @property
    def has_token(self) -> bool:
        return bool(self.token) and len(self.token) >= 20

    def call(self, api_name: str, params: dict[str, Any] | None = None, fields: str = "") -> TushareResponse:
        """调用一个接口，永不抛业务异常（除熔断/无 Token 的显式错误）。

        网络与限频错误在内部按指数退避重试；权限/参数错误立即返回。
        """
        params = params or {}
        if not self.has_token:
            return TushareResponse(
                api=api_name,
                status=CheckStatus.TOKEN_INVALID.value,
                msg="TUSHARE_TOKEN 未配置：请在 .env 中填写后重跑",
                params=params,
            )

        started = time.monotonic()
        try:
            payload = retry_call(
                lambda: self._post(api_name, params, fields),
                retries=self.settings.tushare_max_retries,
                base_delay=1.5,
                max_delay=30.0,
                sleep_fn=self._sleep,
            )
        except PermissionDeniedError as exc:
            return self._failure(api_name, params, CheckStatus.NO_PERMISSION, exc, started)
        except ParamError as exc:
            return self._failure(api_name, params, CheckStatus.PARAM_ERROR, exc, started)
        except RateLimitedError as exc:
            return self._failure(api_name, params, CheckStatus.RATE_LIMITED, exc, started)
        except NetworkError as exc:
            return self._failure(api_name, params, CheckStatus.NETWORK_ERROR, exc, started)
        except ProviderError as exc:
            return self._failure(api_name, params, CheckStatus.SERVER_ERROR, exc, started)
        except Exception as exc:  # noqa: BLE001 - 审计场景必须兜住一切
            logger.exception("unexpected error calling %s", api_name)
            return self._failure(api_name, params, CheckStatus.SERVER_ERROR, exc, started)

        body = payload
        code = body.get("code")
        msg = str(body.get("msg") or "")
        data = body.get("data") or {}
        fields_list = list(data.get("fields") or [])
        items = list(data.get("items") or [])
        elapsed = int((time.monotonic() - started) * 1000)

        status = CheckStatus.OK.value
        if code not in (0, None):
            status = self._classify_message(code, msg).value

        return TushareResponse(
            api=api_name,
            status=status,
            code=code,
            msg=msg,
            http_status=200,
            fields=fields_list,
            items=items,
            elapsed_ms=elapsed,
            params=params,
        )

    def fetch_frame(
        self, api_name: str, params: dict[str, Any] | None = None, fields: str = ""
    ) -> tuple[pd.DataFrame, TushareResponse]:
        resp = self.call(api_name, params, fields)
        return resp.to_frame(), resp

    # ----------------------------------------------------------------- internal
    def _post(self, api_name: str, params: dict[str, Any], fields: str) -> dict[str, Any]:
        self._breaker.allow()
        self._limiter.acquire()
        body = {"api_name": api_name, "token": self.token, "params": params, "fields": fields}
        self._inc_request()
        try:
            resp = self._session.post(
                self.settings.tushare_api_url, data=json.dumps(body), timeout=self.settings.tushare_timeout
            )
        except requests.RequestException as exc:
            self._inc_failure()
            self._breaker.record_failure(f"network:{type(exc).__name__}", fatal=False)
            raise NetworkError(f"{api_name}: {exc}", http_status=None) from exc

        if resp.status_code in (403, 401):
            self._inc_failure()
            raise PermissionDeniedError(f"{api_name}: HTTP {resp.status_code}", http_status=resp.status_code)
        if resp.status_code == 429:
            self._inc_failure()
            self._breaker.record_failure("http_429", fatal=False)
            raise RateLimitedError(f"{api_name}: HTTP 429", http_status=429)
        if resp.status_code >= 500:
            self._inc_failure()
            self._breaker.record_failure(f"http_{resp.status_code}", fatal=False)
            raise NetworkError(f"{api_name}: HTTP {resp.status_code}", http_status=resp.status_code)
        if resp.status_code != 200:
            self._inc_failure()
            raise ProviderError(f"{api_name}: HTTP {resp.status_code}", http_status=resp.status_code)

        try:
            payload = resp.json()
        except ValueError as exc:
            self._inc_failure()
            self._breaker.record_failure("invalid_json", fatal=False)
            raise ProviderError(f"{api_name}: invalid JSON response", http_status=200) from exc

        code = payload.get("code")
        msg = str(payload.get("msg") or "")
        if code not in (0, None):
            status = self._classify_message(code, msg)
            if status is CheckStatus.RATE_LIMITED:
                self._inc_failure()
                self._breaker.record_failure(f"rate_limited:{code}", fatal=False)
                self._sleep(15.0)
                raise RateLimitedError(f"{api_name}: {msg}", code=code)
            if status is CheckStatus.NETWORK_ERROR:
                self._inc_failure()
                self._breaker.record_failure(f"api_network:{code}", fatal=False)
                raise NetworkError(f"{api_name}: {msg}", code=code)
            if status is CheckStatus.NO_PERMISSION:
                self._inc_failure()
                raise PermissionDeniedError(f"{api_name}: {msg}", code=code)
            if status is CheckStatus.PARAM_ERROR:
                self._inc_failure()
                raise ParamError(f"{api_name}: {msg}", code=code)
        self._breaker.record_success()
        return payload

    def _classify_message(self, code: Any, msg: str) -> CheckStatus:
        text = msg or ""
        if "接口名" in text or "接口不存在" in text or "不存在的接口" in text:
            return CheckStatus.API_NOT_FOUND
        # 分页/参数类错误优先判定（原文含 "请确认" 时不能误判成 token 失效）
        if "offset" in text.lower() or "limit" in text.lower():
            return CheckStatus.PARAM_ERROR
        if code == CODE_TOKEN_INVALID or any(hint in text for hint in _TOKEN_HINTS):
            return CheckStatus.TOKEN_INVALID
        if any(hint in text for hint in _PERMISSION_HINTS):
            return CheckStatus.NO_PERMISSION
        if any(hint in text for hint in _RATE_HINTS):
            return CheckStatus.RATE_LIMITED
        if any(hint in text for hint in _NETWORK_HINTS):
            return CheckStatus.NETWORK_ERROR
        if any(hint in text for hint in _PARAM_HINTS):
            return CheckStatus.PARAM_ERROR
        return CheckStatus.SERVER_ERROR

    def _failure(
        self, api_name: str, params: dict[str, Any], status: CheckStatus, exc: Exception, started: float
    ) -> TushareResponse:
        elapsed = int((time.monotonic() - started) * 1000)
        http_status = getattr(exc, "http_status", None)
        code = getattr(exc, "code", None)
        logger.warning("tushare %s failed: %s (%s)", api_name, exc, status.value)
        return TushareResponse(
            api=api_name,
            status=status.value,
            code=code if isinstance(code, int) else None,
            msg=str(exc),
            http_status=http_status,
            elapsed_ms=elapsed,
            params=params,
        )
