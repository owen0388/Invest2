"""FastAPI 入口。

P0~P7 只提供 ``/health``（可运行 + 可审计）。P8 起增加**只读**展示接口：

* 全部接口只读，数据来自 DuckDB 对 ``data/`` 下 parquet 的只读视图；
* 不做评分、不做推荐、不做下单，语义字段受负面清单约束；
* 前端构建产物存在时由本服务托管（``frontend/dist``）。
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from sqlalchemy import inspect

from app.core.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.core.timeutil import now_utc_iso
from app.db.lake import duckdb_available
from app.db.sqlite import build_engine

settings = get_settings()
setup_logging(settings.log_level, settings.logs_dir / "invest2.log")
logger = get_logger(__name__)

app = FastAPI(
    title="Invest 2.0 API",
    version="8.0.0",
    description="研究层只读接口：板块雷达 / 全品种状态分位 / 影子账本。不含评分与推荐逻辑。",
)

# P8 展示层（只读）
from app.p8.api import router as p8_router  # noqa: E402

app.include_router(p8_router)

# 本地开发时前端跑在 5173，允许跨源只读访问
try:
    from fastapi.middleware.cors import CORSMiddleware

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["GET"],
        allow_headers=["*"],
    )
except Exception:  # pragma: no cover - starlette 必带，仅防御
    pass


@app.get("/health")
def health() -> dict[str, Any]:
    """返回服务与本地数据依赖的可用性（不触发任何外部网络调用）。"""
    db_status = "ok"
    tables: list[str] = []
    try:
        engine = build_engine(settings.db_path)
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
        tables = sorted(inspect(engine).get_table_names())
        if not tables:
            db_status = "empty"
    except Exception as exc:  # noqa: BLE001
        db_status = f"error: {type(exc).__name__}"
        logger.warning("health db check failed: %s", exc)

    snapshots: dict[str, Any] = {}
    try:
        from app.p8 import views as p8_views

        has_board = p8_views.table_exists("v_board_rank")
        has_cockpit = p8_views.table_exists("v_cockpit_snapshot")
        anchor: str | None = None
        if has_board:
            df = p8_views.query("SELECT max(trade_date) AS d FROM v_board_rank")
            if not df.empty and df["d"].iloc[0] is not None:
                anchor = str(df["d"].iloc[0])
        snapshots = {
            "board_rank": has_board,
            "cockpit_snapshot": has_cockpit,
            "anchor_date": anchor,
        }
    except Exception as exc:  # noqa: BLE001
        snapshots = {"error": type(exc).__name__}

    return {
        "status": "ok" if db_status in ("ok", "empty") else "degraded",
        "app": settings.app_name,
        "phase": settings.phase,
        "checked_at": now_utc_iso(),
        "dependencies": {
            "sqlite": {"status": db_status, "path": str(settings.db_path), "tables": tables},
            "duckdb": {"available": duckdb_available()},
            "snapshots": snapshots,
            "tushare_token_configured": settings.has_tushare_token,
        },
    }


@app.get("/")
def root() -> dict[str, str]:
    return {"app": settings.app_name, "phase": settings.phase, "docs": "/docs", "health": "/health"}


# ---------------------------------------------------------------- 前端托管
_DIST = settings.data_dir.parent / "frontend" / "dist"
if _DIST.is_dir():
    try:
        from fastapi.responses import FileResponse
        from fastapi.staticfiles import StaticFiles

        # 前端 base 设为 /app/，因此静态资源也挂在 /app/assets 下
        app.mount("/app/assets", StaticFiles(directory=str(_DIST / "assets")), name="assets")

        _DIST_RESOLVED = _DIST.resolve()

        @app.get("/app")
        @app.get("/app/{path:path}")
        def _spa(path: str = "") -> FileResponse:
            if path:
                target = (_DIST / path).resolve()
                if target.is_relative_to(_DIST_RESOLVED) and target.is_file():
                    return FileResponse(target)
            return FileResponse(_DIST / "index.html")
    except Exception as exc:  # pragma: no cover - 静态资源缺失不应影响 API
        logger.warning("frontend dist 挂载失败: %s", exc)
