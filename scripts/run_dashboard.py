"""本地一键启动：FastAPI 托管 API + 前端 dist。

    python scripts/run_dashboard.py            # 默认 8000 端口
    python scripts/run_dashboard.py --port 8080 --reload

前端构建产物在 ``frontend/dist``，缺失时会提示先执行 ``npm run build``。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))


def main() -> int:
    parser = argparse.ArgumentParser(description="启动 Invest 2.0 看板")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    dist = ROOT / "frontend" / "dist" / "index.html"
    if not dist.exists():
        print("[warn] 未找到 frontend/dist，先构建前端：")
        print("       cd frontend && npm install && npm run build")

    import uvicorn

    print(f"[p8] 看板地址 http://{args.host}:{args.port}/app")
    print(f"[p8] 接口文档 http://{args.host}:{args.port}/docs")
    uvicorn.run("main:app", host=args.host, port=args.port, reload=args.reload, app_dir=str(ROOT / "backend"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
