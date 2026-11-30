"""导出 P8 看板的离线快照版（可直接双击打开，无需后端）。

用途：在没有后端、或本机端口被策略拦截的环境里，让人能看到真实数据的真实版式。
数据全部来自 ``app.p8.api`` 的同一批处理函数，只是把「接口调用」换成「内嵌快照 +
浏览器内模拟筛选/排序/分页」。因此：

* 页面上的数字与在线版**同源同口径**；
* 但筛选是前端模拟，且只包含导出的那部分数据（见 ``COVERAGE``）；
* 页面顶部有横幅明确标注「静态快照」，不会冒充实时接口。

    python scripts/export_p8_static.py
    # -> docs/p8_preview/index.html （同目录 assets/ 与 snapshot.js）
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.core.timeutil import now_utc_iso  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "frontend" / "dist-static"
OUT = ROOT / "docs" / "p8_preview"

# 导出的数据范围（写死在页面横幅里，避免让人以为看到了全市场）
COVERAGE = {
    "cockpit": "全部 175 个板块的驾驶舱判定（5+4 规则、状态区、人话提示）",
    "boards": "全部 175 个板块（中证 20 + 申万 155）",
    "etfs": "全部 176 条板块-ETF 映射",
    "stocks": "仅中证口径（csi_exact）的 1,368 条个股记录",
    "detail": "仅中证 20 个板块的详情（趋势/广度截断到 60 点，角色表 20 行）",
}


def _clean(obj: Any) -> Any:
    if isinstance(obj, float):
        return None if math.isnan(obj) or math.isinf(obj) else round(obj, 6)
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    return obj


def _trim_detail(d: dict[str, Any]) -> dict[str, Any]:
    return {
        **d,
        "trend": d.get("trend", [])[-60:],
        "breadth": d.get("breadth", [])[-60:],
        "roles": d.get("roles", [])[:20],
        "reference": {"rows": [], "note": "静态快照未导出 P7 参照表，请见 `docs/P7_ACCEPTANCE_REPORT.md`。"},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="导出离线快照版看板")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    bootstrap()
    from app.p8 import api as p8

    out_dir = Path(args.out) if args.out else OUT
    if not (DIST / "index.html").exists():
        print("[error] 缺少 frontend/dist-static，请先执行：")
        print("        cd frontend && npx vite build --config vite.static.config.ts")
        return 1

    boards = p8.rankings_boards(caliber=None, level=None, zone=None, executable=None,
                                sort="pool_rank", order="asc", limit=500, offset=0)
    etfs = p8.rankings_etfs(caliber=None, level=None, board_id=None, executable=None,
                            max_premium=None, sort="ret20", order="desc", limit=500, offset=0)
    stocks = p8.rankings_stocks(board_id=None, role=None, risk=None, caliber="csi_exact",
                                keyword=None, sort="ret20_pct", order="desc", limit=5000, offset=0)
    meta = p8.meta_status()
    radar = p8.radar()
    shadow = p8.shadow_ledger(limit=500)
    methodology = p8.methodology()
    cockpit = p8.cockpit()
    cockpit_stats = p8.cockpit_stats()

    csi_boards = sorted({r["board_id"] for r in boards["rows"] if r["caliber"] == "csi_exact"})
    details: dict[str, Any] = {}
    for bid in csi_boards:
        try:
            details[bid] = _trim_detail(p8.board_detail(bid, days=120))
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] 详情导出失败 {bid}: {exc}")

    envelope = {
        k: boards.get(k) for k in ("benchmark_disclaimer", "disclaimer", "percentile_hint") if boards.get(k)
    }
    snapshot = {
        "generated_at": now_utc_iso(),
        "anchor_date": meta.get("anchor_date"),
        "coverage": COVERAGE,
        "envelope": envelope,
        "meta": meta,
        "radar": radar,
        "shadow": shadow,
        "methodology": methodology,
        "cockpit": cockpit,
        "cockpit_stats": cockpit_stats,
        "boards": boards["rows"],
        "etfs": etfs["rows"],
        "stocks": stocks["rows"],
        "details": details,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    assets_src = DIST / "assets"
    assets_dst = out_dir / "assets"
    if assets_dst.exists():
        shutil.rmtree(assets_dst)
    shutil.copytree(assets_src, assets_dst)

    data_js = "window.__P8_SNAPSHOT__ = " + json.dumps(_clean(snapshot), ensure_ascii=False) + ";\n"
    (out_dir / "snapshot.js").write_text(data_js, encoding="utf-8")

    html = (DIST / "index.html").read_text(encoding="utf-8")
    # 静态包是 IIFE 产物：去掉 module 与 crossorigin，否则 file:// 下会被 CORS 拦掉
    html = html.replace(' type="module" crossorigin', ' defer')
    html = html.replace(' crossorigin', '')
    html = html.replace("/app/assets/", "./assets/")

    shim = (ROOT / "scripts" / "p8_static_shim.js").read_text(encoding="utf-8")
    inject = (f'<script src="./snapshot.js"></script>\n'
              f'<script>\n{shim}\n</script>\n')
    html = html.replace("<body>", "<body>\n" + inject, 1)
    (out_dir / "index.html").write_text(html, encoding="utf-8")

    size_mb = (out_dir / "snapshot.js").stat().st_size / 1024 / 1024
    print(f"[export] -> {out_dir / 'index.html'}")
    print(f"[export] 板块 {len(snapshot['boards'])} / ETF {len(snapshot['etfs'])} / "
          f"个股 {len(snapshot['stocks'])} / 详情 {len(details)} 个板块")
    print(f"[export] snapshot.js {size_mb:.2f} MB，锚点 {snapshot['anchor_date']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
