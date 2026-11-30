"""供应商适配器基础设施：限流、重试、熔断、异常语义。

三条硬约束在这里落地：
1. **串行**：所有采集客户端默认单线程单连接，不做并发；
2. **主动限速**：``RateLimiter`` 在请求前阻塞，而不是事后靠退避救火；
3. **遇反爬立即熔断**：403/429/验证码不是「重试几次就好」的问题，必须立刻
   停手并记录指数退避状态，禁止代理轮换绕过。
"""

from __future__ import annotations

import json
import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable

from ..core.logging import get_logger

logger = get_logger(__name__)


# --------------------------------------------------------------------- errors
class ProviderError(RuntimeError):
    """所有供应商异常基类。"""

    def __init__(self, message: str, *, code: Any = None, http_status: int | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status


class NetworkError(ProviderError):
    """超时、连接失败等可重试的网络问题。"""


class RateLimitedError(ProviderError):
    """429 / 频次超限。"""


class BlockedError(ProviderError):
    """403 / 验证码 / 明确的反爬响应——不可重试，立即熔断。"""


class PermissionDeniedError(ProviderError):
    """无权限 / 积分不足。"""


class ParamError(ProviderError):
    """参数错误（接口存在但调用方式不对）。"""


class CircuitOpenError(ProviderError):
    """熔断器开路，本次请求被拒绝。"""

    def __init__(self, name: str, remaining_seconds: float, reason: str = ""):
        super().__init__(
            f"circuit '{name}' is OPEN, retry after {remaining_seconds:.0f}s (reason: {reason or 'unknown'})"
        )
        self.name = name
        self.remaining_seconds = remaining_seconds
        self.reason = reason


# ------------------------------------------------------------------ rate limit
class RateLimiter:
    """滑动窗口限流（按分钟），线程安全。"""

    def __init__(
        self,
        max_per_minute: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        if max_per_minute < 1:
            raise ValueError("max_per_minute must be >= 1")
        self.max_per_minute = int(max_per_minute)
        self._clock = clock
        self._sleep = sleep_fn
        self._hits: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> float:
        """必要时阻塞，返回实际等待秒数。"""
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                while self._hits and now - self._hits[0] >= 60.0:
                    self._hits.popleft()
                if len(self._hits) < self.max_per_minute:
                    self._hits.append(now)
                    return waited
                wait_for = 60.0 - (now - self._hits[0]) + 0.01
            wait_for = max(wait_for, 0.05)
            logger.debug("rate limiter sleeping %.2fs", wait_for)
            self._sleep(wait_for)
            waited += wait_for


# --------------------------------------------------------------- circuit break
class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class CircuitBreaker:
    """按「失败次数 -> 指数退避」开路的熔断器，可持久化到 JSON。

    * ``failure_threshold=1``：403/429/验证码类失败一次即开路（默认行为）；
    * 开路时长 = ``base_backoff * 2 ** (consecutive - 1)``，上限 ``max_backoff``；
    * 冷却结束进入 ``half_open``，只允许一次试探请求，成功则复位。
    """

    name: str
    base_backoff: float = 60.0
    max_backoff: float = 3600.0
    failure_threshold: int = 1
    state_path: Path | None = None
    clock: Callable[[], float] = field(default=time.time)

    def __post_init__(self) -> None:
        self._lock = threading.RLock()
        self._state: str = CircuitState.CLOSED.value
        self._consecutive: int = 0
        self._opened_at: float | None = None
        self._open_until: float | None = None
        self._last_backoff: float = 0.0
        self._reason: str = ""
        self._load()

    # ----------------------------------------------------------- persistence
    def _load(self) -> None:
        if not self.state_path or not self.state_path.exists():
            return
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        record = payload.get(self.name) if isinstance(payload, dict) else None
        if not isinstance(record, dict):
            return
        self._state = record.get("state", CircuitState.CLOSED.value)
        self._consecutive = int(record.get("consecutive_failures", 0))
        self._opened_at = record.get("opened_at")
        self._open_until = record.get("open_until")
        self._last_backoff = float(record.get("backoff_seconds", 0.0))
        self._reason = record.get("reason", "")

    def _persist(self) -> None:
        if not self.state_path:
            return
        payload: dict[str, Any] = {}
        if self.state_path.exists():
            try:
                payload = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                payload = {}
        payload[self.name] = self.snapshot()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------------------------------------------------------------- queries
    @property
    def state(self) -> str:
        with self._lock:
            return self._refresh_state()

    def _refresh_state(self) -> str:
        if self._state == CircuitState.OPEN.value and self._open_until is not None:
            if self.clock() >= self._open_until:
                self._state = CircuitState.HALF_OPEN.value
                logger.warning("circuit '%s' -> HALF_OPEN, probing", self.name)
        return self._state

    def remaining_seconds(self) -> float:
        with self._lock:
            if self._state != CircuitState.OPEN.value or self._open_until is None:
                return 0.0
            return max(0.0, self._open_until - self.clock())

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "name": self.name,
                "state": self._state,
                "consecutive_failures": self._consecutive,
                "opened_at": self._opened_at,
                "open_until": self._open_until,
                "backoff_seconds": self._last_backoff,
                "remaining_seconds": round(self.remaining_seconds(), 1),
                "reason": self._reason,
            }

    # ------------------------------------------------------------------ gate
    def allow(self) -> None:
        """请求前调用；开路时抛 ``CircuitOpenError``。"""
        with self._lock:
            state = self._refresh_state()
            if state == CircuitState.OPEN.value:
                remaining = self.remaining_seconds()
                raise CircuitOpenError(self.name, remaining, self._reason)

    # --------------------------------------------------------------- outcomes
    def record_success(self) -> None:
        with self._lock:
            if self._state != CircuitState.CLOSED.value:
                logger.info("circuit '%s' recovered -> CLOSED", self.name)
            self._state = CircuitState.CLOSED.value
            self._consecutive = 0
            self._opened_at = None
            self._open_until = None
            self._last_backoff = 0.0
            self._reason = ""
            self._persist()

    def record_failure(self, reason: str = "", *, fatal: bool = True) -> None:
        with self._lock:
            self._consecutive += 1
            self._reason = reason or "unspecified"
            should_open = fatal or self._consecutive >= self.failure_threshold
            if should_open:
                backoff = min(self.base_backoff * (2 ** max(0, self._consecutive - 1)), self.max_backoff)
                self._state = CircuitState.OPEN.value
                self._opened_at = self.clock()
                self._open_until = self._opened_at + backoff
                self._last_backoff = backoff
                logger.error(
                    "circuit '%s' OPEN for %.0fs (consecutive=%d, reason=%s)",
                    self.name,
                    backoff,
                    self._consecutive,
                    self._reason,
                )
            self._persist()


# ------------------------------------------------------------------- retrying
RETRYABLE = (NetworkError, RateLimitedError)


def retry_call(
    func: Callable[[], Any],
    *,
    retries: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 20.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, Exception, float], None] | None = None,
) -> Any:
    """仅对网络/限频类异常重试，其余异常直接上抛。"""
    attempt = 0
    while True:
        try:
            return func()
        except RETRYABLE as exc:
            attempt += 1
            if attempt > retries:
                raise
            delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
            delay += random.uniform(0, min(0.5, delay * 0.2))
            if on_retry:
                on_retry(attempt, exc, delay)
            logger.warning("retry %d/%d after %.1fs: %s", attempt, retries, delay, exc)
            sleep_fn(delay)
