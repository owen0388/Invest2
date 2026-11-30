"""P8 看板本地服务（同步版，无需 asyncio）。

为什么需要它：部分受限环境里 asyncio 事件循环不可用（连 ``asyncio.run(asyncio.sleep(0))``
都会挂起），uvicorn / TestClient 因此无法启动。这个脚本用标准库
``ThreadingHTTPServer`` 起一个同步服务器，**直接调用 ``app.p8.api`` 的同一批处理函数**
和 ``app.p8.views`` 的同一套 DuckDB 视图——不复制任何业务逻辑，只替换传输层。

正式使用仍推荐 ``scripts/run_dashboard.py``（uvicorn）。两者对外契约完全一致。

    python scripts/serve_p8.py --port 8000
"""

from __future__ import annotations

import argparse
import json
import math
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

DIST = ROOT / "frontend" / "dist"


def _clean(obj: Any) -> Any:
    """NaN / Inf -> None，保证输出是合法 JSON。"""
    if isinstance(obj, float):
        return None if math.isnan(obj) or math.isinf(obj) else obj
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if hasattr(obj, "item") and callable(getattr(obj, "item")):  # numpy 标量
        try:
            return _clean(obj.item())
        except Exception:  # noqa: BLE001
            return obj
    return obj


def _q(params: dict[str, list[str]], key: str) -> str | None:
    v = params.get(key)
    return v[0] if v else None


def _q_int(params: dict[str, list[str]], key: str, default: int) -> int:
    v = _q(params, key)
    try:
        return int(v) if v is not None else default
    except ValueError:
        return default


def _q_bool(params: dict[str, list[str]], key: str) -> bool | None:
    v = _q(params, key)
    if v is None or v == "":
        return None
    return v.lower() in ("1", "true", "yes")


def _routes() -> dict[str, Callable[[dict[str, list[str]]], Any]]:
    from app.p8 import api as p8

    def boards(p: dict[str, list[str]]) -> Any:
        return p8.rankings_boards(
            caliber=_q(p, "caliber"), level=_q(p, "level"), zone=_q(p, "zone"),
            executable=_q_bool(p, "executable"), sort=_q(p, "sort") or "strength_pct",
            order=_q(p, "order") or "desc", limit=_q_int(p, "limit", 50),
            offset=_q_int(p, "offset", 0),
        )

    def etfs(p: dict[str, list[str]]) -> Any:
        mp = _q(p, "max_premium")
        return p8.rankings_etfs(
            caliber=_q(p, "caliber"), level=_q(p, "level"), board_id=_q(p, "board_id"),
            executable=_q_bool(p, "executable"), max_premium=float(mp) if mp else None,
            sort=_q(p, "sort") or "ret20", order=_q(p, "order") or "desc",
            limit=_q_int(p, "limit", 50), offset=_q_int(p, "offset", 0),
        )

    def stocks(p: dict[str, list[str]]) -> Any:
        return p8.rankings_stocks(
            board_id=_q(p, "board_id"), role=_q(p, "role"), risk=_q(p, "risk"),
            caliber=_q(p, "caliber"), keyword=_q(p, "keyword"),
            sort=_q(p, "sort") or "ret20_pct", order=_q(p, "order") or "desc",
            limit=_q_int(p, "limit", 50), offset=_q_int(p, "offset", 0),
        )

    def cockpit(p: dict[str, list[str]]) -> Any:
        return p8.cockpit(
            caliber=_q(p, "caliber"),
            level=_q(p, "level"),
            style=_q(p, "style"),
            executable_only=bool(_q_bool(p, "executable_only")),
            zone=_q(p, "zone"),
        )

    return {
        "/api/meta/status": lambda p: p8.meta_status(),
        "/api/radar": lambda p: p8.radar(caliber=_q(p, "caliber"), level=_q(p, "level")),
        "/api/cockpit": cockpit,
        "/api/cockpit/stats": lambda p: p8.cockpit_stats(),
        "/api/methodology": lambda p: p8.methodology(),
        "/api/shadow/ledger": lambda p: p8.shadow_ledger(limit=_q_int(p, "limit", 500)),
        "/api/rankings/boards": boards,
        "/api/rankings/etfs": etfs,
        "/api/rankings/stocks": stocks,
    }


def _health() -> Any:
    from main import health

    return health()


class Handler(BaseHTTPRequestHandler):
    server_version = "Invest2-P8/8.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # 精简日志
        sys.stderr.write("[serve] " + (fmt % args) + "\n")

    # ---------------------------------------------------------------- 输出
    def _json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(_clean(payload), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path) -> None:
        if not path.is_file():
            self._json({"detail": "not found"}, 404)
            return
        data = path.read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ---------------------------------------------------------------- 路由
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        params = parse_qs(parsed.query)

        try:
            if path in ("/health", "/api/health"):
                return self._json(_health())
            if path == "/":
                return self._json({"app": "Invest 2.0", "dashboard": "/app", "health": "/health"})

            table = _routes()
            if path in table:
                return self._json(table[path](params))

            if path.startswith("/api/boards/"):
                board_id = path[len("/api/boards/"):]
                if not board_id:
                    return self._json({"detail": "缺少 board_id"}, 400)
                from app.p8 import api as p8

                return self._json(p8.board_detail(board_id, days=_q_int(params, "days", 250)))

            if path.startswith("/api/"):
                return self._json({"detail": f"未知接口 {path}"}, 404)

            # 前端：/app、/app/assets/*
            if path in ("/app", "/app/") or path.startswith("/app/"):
                rel = path[len("/app/"):] if path.startswith("/app/") else ""
                if rel:
                    target = (DIST / rel).resolve()
                    if str(target).startswith(str(DIST.resolve())) and target.is_file():
                        return self._file(target)
                return self._file(DIST / "index.html")

            return self._json({"detail": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001 - 开发服务器：把异常原文回给前端便于排查
            import traceback

            traceback.print_exc()
            return self._json({"detail": f"{type(exc).__name__}: {exc}"}, 500)


def main() -> int:
    parser = argparse.ArgumentParser(description="P8 看板本地服务（同步版）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if not (DIST / "index.html").exists():
        print("[warn] 未找到 frontend/dist/index.html，先执行：cd frontend && npm run build")

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[p8] 看板  http://{args.host}:{args.port}/app")
    print(f"[p8] 健康  http://{args.host}:{args.port}/health")
    print("[p8] Ctrl+C 停止")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[p8] 已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
