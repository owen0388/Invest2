"""FastAPI ``/health`` 契约测试（不触网）。

说明：本机环境中 ``socket.socketpair()`` 被系统策略拦截，任何 asyncio 事件循环
（含 Starlette TestClient、uvicorn）都会阻塞。因此这里把验证拆成两层：

* 主验证（永远执行）：直接调用路由处理器 + 断言路由注册，覆盖返回结构与 Token 不回显；
* HTTP 级验证（环境允许时执行）：用 TestClient 真实发起 GET /health。

这样在受限环境里测试不会挂起，在正常机器上依然会跑完整 HTTP 链路。
"""

from __future__ import annotations

import importlib
import subprocess
import sys

import pytest


def _socketpair_works() -> bool:
    """用子进程探测 socketpair 是否可用（避免主进程被挂死）。"""
    code = "import socket;a,b=socket.socketpair();a.close();b.close()"
    try:
        result = subprocess.run([sys.executable, "-c", code], timeout=8, capture_output=True)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0


SOCKET_OK = _socketpair_works()


def _fresh_app(tmp_path):
    """用临时 DATA_DIR 重新加载 main，避免污染真实 data/meta.db。"""
    from app.core import config
    from app.db import sqlite

    config.get_settings.cache_clear()
    sqlite.reset_engine_cache()

    import main as main_module

    return importlib.reload(main_module)


def _cleanup():
    from app.core import config
    from app.db import sqlite

    config.get_settings.cache_clear()
    sqlite.reset_engine_cache()


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TUSHARE_TOKEN", "t" * 40)
    monkeypatch.setenv("HTTP_TRUST_ENV", "false")
    main_module = _fresh_app(tmp_path)
    from app.db.sqlite import init_db

    init_db(main_module.settings.db_path)
    yield main_module
    _cleanup()


class TestHealthHandler:
    def test_health_returns_ok_payload(self, app_env):
        payload = app_env.health()
        assert payload["status"] == "ok"
        assert payload["app"] == "Invest 2.0"
        assert payload["phase"] == "P0"
        assert payload["dependencies"]["sqlite"]["status"] == "ok"
        assert "instrument_master" in payload["dependencies"]["sqlite"]["tables"]
        assert payload["dependencies"]["tushare_token_configured"] is True

    def test_token_never_echoed(self, app_env):
        import json

        text = json.dumps(app_env.health(), ensure_ascii=False)
        assert "t" * 40 not in text
        assert "tushare_token\"" not in text

    def test_health_route_registered(self, app_env):
        routes = {(route.path, tuple(sorted(getattr(route, "methods", []) or []))) for route in app_env.app.routes}
        assert ("/health", ("GET",)) in routes
        assert ("/", ("GET",)) in routes

    def test_empty_db_is_not_degraded(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DATA_DIR", str(tmp_path / "data3"))
        main_module = _fresh_app(tmp_path)
        main_module.settings.ensure_dirs()
        payload = main_module.health()
        assert payload["status"] == "ok"
        assert payload["dependencies"]["sqlite"]["status"] in ("empty", "ok")
        _cleanup()


@pytest.mark.skipif(not SOCKET_OK, reason="本机 socketpair 不可用（asyncio 无法建自管道），跳过 HTTP 级验证")
class TestHealthHttp:
    def test_get_health_over_http(self, app_env):
        from fastapi.testclient import TestClient

        client = TestClient(app_env.app)
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_root_over_http(self, app_env):
        from fastapi.testclient import TestClient

        client = TestClient(app_env.app)
        payload = client.get("/").json()
        assert payload["health"] == "/health"
        assert payload["phase"] == "P0"
