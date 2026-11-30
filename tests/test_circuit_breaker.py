"""限流与熔断（403 / 429 / 验证码 / 超时）行为测试。

这里不访问真实网络：用最小 FakeSession 模拟供应商响应，验证「遇到反爬立即
停手 + 指数退避 + 冷却后半开试探」的完整状态机。
"""

from __future__ import annotations

import pytest

from app.providers.base import (
    BlockedError,
    CircuitBreaker,
    CircuitOpenError,
    NetworkError,
    RateLimitedError,
    RateLimiter,
)
from app.providers.eastmoney_news import EastMoneyNewsClient


class FakeResponse:
    def __init__(self, status_code: int, text: str = "", payload: dict | None = None):
        self.status_code = status_code
        self.text = text
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    """按脚本返回响应的假会话，并记录调用次数。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0
        self.headers = {}
        self.trust_env = False

    def get(self, url, timeout=None):  # noqa: ARG002
        self.calls += 1
        item = self._responses[min(self.calls - 1, len(self._responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


class FakeClock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now

    def advance(self, seconds: float):
        self.now += seconds


def _client(settings, session, breaker=None, clock=None):
    clock = clock or FakeClock()
    client = EastMoneyNewsClient(
        settings=settings,
        session=session,
        breaker=breaker
        or CircuitBreaker(name="test", base_backoff=60, max_backoff=300, clock=lambda: 1_000_000.0),
        sleep_fn=lambda _s: None,
        rand_fn=lambda a, b: a,
        clock=clock,
        max_requests=10,
    )
    return client


class TestBreakerStateMachine:
    def test_open_blocks_next_call_without_http(self, settings):
        session = FakeSession([FakeResponse(429, "too many requests")])
        client = _client(settings, session)

        with pytest.raises(RateLimitedError):
            client.fetch_page(1)
        assert client.breaker.state == "open"

        before = session.calls
        with pytest.raises(CircuitOpenError):
            client.fetch_page(2)
        assert session.calls == before, "开路后不得再发请求"

    def test_403_trips_immediately(self, settings):
        session = FakeSession([FakeResponse(403, "Forbidden")])
        client = _client(settings, session)
        with pytest.raises(BlockedError):
            client.fetch_page(1)
        assert client.breaker.state == "open"
        assert client.breaker.snapshot()["backoff_seconds"] >= 60

    def test_captcha_keyword_trips(self, settings):
        session = FakeSession([FakeResponse(200, "<html>请输入验证码</html>")])
        client = _client(settings, session)
        with pytest.raises(BlockedError):
            client.fetch_page(1)
        assert client.breaker.state == "open"
        assert "captcha" in client.breaker.snapshot()["reason"]

    def test_timeout_trips(self, settings):
        import requests

        session = FakeSession([requests.Timeout("read timeout")])
        client = _client(settings, session)
        with pytest.raises(NetworkError):
            client.fetch_page(1)
        assert client.breaker.state == "open"

    def test_exponential_backoff_growth(self):
        clock = FakeClock()
        breaker = CircuitBreaker(name="t", base_backoff=60, max_backoff=300, clock=clock)
        breaker.record_failure("429", fatal=True)
        assert breaker.snapshot()["backoff_seconds"] == 60
        clock.advance(61)
        assert breaker.state == "half_open"
        breaker.record_failure("429 again", fatal=True)
        assert breaker.snapshot()["backoff_seconds"] == 120
        clock.advance(121)
        breaker.record_failure("still blocked", fatal=True)
        assert breaker.snapshot()["backoff_seconds"] == 240
        clock.advance(241)
        breaker.record_failure("cap", fatal=True)
        assert breaker.snapshot()["backoff_seconds"] == 300, "退避不得超过上限"

    def test_recovery_after_cooldown(self):
        clock = FakeClock()
        breaker = CircuitBreaker(name="t", base_backoff=60, max_backoff=300, clock=clock)
        breaker.record_failure("429", fatal=True)
        with pytest.raises(CircuitOpenError):
            breaker.allow()
        clock.advance(61)
        breaker.allow()  # half_open 允许试探
        breaker.record_success()
        assert breaker.state == "closed"
        assert breaker.snapshot()["consecutive_failures"] == 0

    def test_state_persisted_to_disk(self, tmp_path):
        path = tmp_path / "circuit.json"
        breaker = CircuitBreaker(name="eastmoney", base_backoff=60, state_path=path, clock=lambda: 1000.0)
        breaker.record_failure("403", fatal=True)
        assert path.exists()
        reloaded = CircuitBreaker(name="eastmoney", state_path=path, clock=lambda: 1000.0)
        assert reloaded.state == "open"


class TestRateLimiter:
    def test_respects_per_minute_budget(self):
        clock = FakeClock()
        sleeps: list[float] = []

        def fake_sleep(seconds: float):
            sleeps.append(seconds)
            clock.advance(seconds)

        limiter = RateLimiter(2, clock=clock, sleep_fn=fake_sleep)
        limiter.acquire()
        limiter.acquire()
        assert sleeps == []
        limiter.acquire()  # 第三次必须等待
        assert sleeps and sleeps[0] > 0

    def test_tushare_client_respects_daily_budget(self, settings):
        session = FakeSession([FakeResponse(200, "{}", {"code": "1", "data": {"list": []}})])
        client = _client(settings, session)
        client.max_requests = 0
        from app.providers.eastmoney_news import DailyLimitExceeded

        with pytest.raises(DailyLimitExceeded):
            client.fetch_page(1)
        assert session.calls == 0
