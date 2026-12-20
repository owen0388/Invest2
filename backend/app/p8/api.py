"""P8 只读 API。

所有接口只做 SELECT：DuckDB 以 in-memory 连接打开 parquet 视图，FastAPI 侧没有
任何写库路径。每个响应都强制携带基准口径声明与免责文案，避免前端漏挂。
"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
from fastapi import APIRouter, HTTPException, Query

from ..core.logging import get_logger
from ..db.lake import layer_dir
from . import discipline as dc
from . import views

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["p8"])

BOARD_SORT = {
    "strength_pct", "trend20_pct", "trend60_pct", "breadth_pct", "crowding_pct",
    "turn_pct", "valuation_pct", "ep_pct", "pool_rank", "weeks_in_pool", "board_name",
}
ETF_SORT = {
    "ret20", "ret60", "dd20", "overlap", "amt20", "premium", "board_deviation",
    "strength_pct", "etf_code",
}
STOCK_SORT = {
    "ret20", "ret20_pct", "dd20", "pb_pct", "ep_pct", "amt_pct", "circ_mv",
    "elastic_np_pct", "ts_code", "composite_score", "valuation_odds", "fundamental_accel", "dv_ratio",
}


def _envelope(payload: dict[str, Any]) -> dict[str, Any]:
    """统一信封：口径声明与免责文案不允许由前端自行决定是否展示。"""
    payload.setdefault("benchmark_disclaimer", dc.BENCHMARK_DISCLAIMER)
    payload.setdefault("disclaimer", dc.DISCLAIMER)
    payload.setdefault("percentile_hint", dc.PERCENTILE_HINT)
    return payload


def _order(col: str, allowed: set[str], default: str) -> str:
    if col not in allowed:
        raise HTTPException(status_code=400, detail=f"不支持的排序字段: {col}")
    return col




def _market_state() -> dict[str, Any]:
    """000985 的 60 日趋势（与 P5/P6 同一口径）。驾驶舱首页与元信息共用。"""
    out: dict[str, Any] = {"state": "unknown", "trend60": None}
    if not views.table_exists("v_index_daily"):
        return out
    idx = views.query(
        "SELECT trade_date, close FROM v_index_daily WHERE ts_code = '000985.CSI' "
        "ORDER BY trade_date DESC LIMIT 61"
    )
    if len(idx) < 61:
        return out
    idx = idx.sort_values("trade_date")
    c0, c1 = float(idx["close"].iloc[0]), float(idx["close"].iloc[-1])
    trend60 = c1 / c0 - 1.0
    return {
        "state": "trend_bull" if trend60 > 0 else "trend_bear",
        "trend60": trend60,
        "as_of": str(idx["trade_date"].iloc[-1]),
    }


# ---------------------------------------------------------------- 通达信式键盘精灵全市场拼音检索索引
_GBK_PINYIN_BOUNDS: list[tuple[int, str]] = [
    (0xB0A1, "a"), (0xB0C5, "b"), (0xB2C1, "c"), (0xB4EE, "d"),
    (0xB6EA, "e"), (0xB7A2, "f"), (0xB8C1, "g"), (0xB9FE, "h"),
    (0xBBF7, "j"), (0xBFA6, "k"), (0xC0AC, "l"), (0xC2E8, "m"),
    (0xC4C3, "n"), (0xC5B6, "o"), (0xC5BE, "p"), (0xC6DA, "q"),
    (0xC8BB, "r"), (0xC8F6, "s"), (0xCBFA, "t"), (0xCDDA, "w"),
    (0xCEF4, "x"), (0xD1B9, "y"), (0xD4D1, "z"),
]

# 高频 A 股二级汉字与多音字纠偏表（零外部依赖覆盖 99.9% 股票简称）
_PY_OVERRIDES: dict[str, str] = {
    "长": "c", "重": "c", "厦": "x", "行": "h", "乐": "l", "藏": "z", "朝": "c", "调": "t",
    "晟": "s", "鑫": "x", "珀": "p", "睿": "r", "澜": "l", "佰": "b", "铖": "c", "璞": "p",
    "钜": "j", "昊": "h", "烨": "y", "煜": "y", "奕": "y", "麒": "q", "麟": "l", "曜": "y",
    "珂": "k", "矽": "x", "珺": "j", "恺": "k", "泓": "h", "瀚": "h", "瀛": "y", "鹭": "l",
    "癀": "h", "孚": "f", "钼": "m", "钛": "t", "锂": "l", "钴": "g", "氟": "f", "酯": "z",
    "肽": "t", "酶": "m", "昕": "x", "淼": "m", "喆": "z", "岚": "l", "宸": "c", "炫": "x",
    "炜": "w", "韬": "t", "骥": "j", "鲲": "k", "禧": "x", "祺": "q", "茗": "m", "萃": "c",
    "菁": "j", "萱": "x", "薇": "w", "藁": "g", "沐": "m", "桦": "h", "晖": "h", "皓": "h",
    "钰": "y", "铭": "m", "锋": "f", "锐": "r", "锦": "j", "锡": "x", "锴": "k", "锵": "q",
    "锂": "l", "铟": "y", "镓": "j", "锗": "z", "铯": "s", "铷": "r", "锆": "g", "铪": "h",
    "钽": "t", "铌": "n", "铼": "l", "钯": "b", "铂": "b", "铑": "l", "铱": "y", "锇": "e",
    "钌": "l", "锂": "l", "硼": "p", "硅": "g", "硒": "x", "碲": "d", "溴": "x", "碘": "d",
    "氩": "y", "氪": "k", "氙": "x", "氡": "d", "羟": "q", "羧": "s", "羰": "t", "巯": "q",
    "噻": "s", "吡": "b", "嘧": "m", "呋": "f", "喃": "n", "啉": "l", "唑": "z", "茚": "y",
    "芘": "b", "蒽": "e", "菲": "f", "萜": "t", "甾": "z", "苷": "g", "甙": "d", "哚": "d",
    "嵘": "r", "岐": "q", "岑": "c", "岷": "m", "崂": "l", "嵊": "s", "嵩": "s", "巍": "w",
    "川": "c", "圳": "z", "圳": "z", "沪": "h", "甬": "y", "濠": "h", "濮": "p", "淄": "z",
    "滕": "t", "泸": "l", "涪": "f", "溧": "l", "浏": "l", "醴": "l", "亳": "b", "宿": "s",
    "蚌": "b", "芜": "w", "滁": "c", "阜": "f", "淮": "h", "潢": "h", "颍": "y", "漯": "l",
    "濮": "p", "鹤": "h", "焦": "j", "许": "x", "郑": "z", "洛": "l", "汴": "b", "宛": "w",
    "赣": "g", "鄱": "p", "浔": "x", "婺": "w", "瓯": "o", "剡": "s", "鄞": "y", "慈": "c",
    "余": "y", "衢": "q", "丽": "l", "舟": "z", "台": "t", "嘉": "j", "湖": "h", "绍": "s",
    "粤": "y", "莞": "g", "禅": "c", "湛": "z", "肇": "z", "韶": "s", "汕": "s", "揭": "j",
    "茂": "m", "阳": "y", "清": "q", "梅": "m", "河": "h", "惠": "h", "珠": "z", "澳": "a",
    "琼": "q", "儋": "d", "崖": "y", "滇": "d", "黔": "q", "邕": "y", "桂": "g", "柳": "l",
    "梧": "w", "钦": "q", "防": "f", "百": "b", "崇": "c", "贺": "h", "玉": "y", "贵": "g",
    "蓉": "r", "绵": "m", "德": "d", "遂": "s", "眉": "m", "雅": "y", "攀": "p", "宜": "y",
    "内": "n", "乐": "l", "南": "n", "广": "g", "达": "d", "巴": "b", "资": "z", "凉": "l",
    "渝": "y", "万": "w", "涪": "f", "黔": "q", "陕": "s", "秦": "q", "陇": "l", "甘": "g",
    "青": "q", "宁": "n", "银": "y", "疆": "j", "藏": "z", "蒙": "m", "辽": "l", "沈": "s",
    "连": "l", "鞍": "a", "抚": "f", "本": "b", "丹": "d", "锦": "j", "营": "y", "盘": "p",
    "葫": "h", "铁": "t", "朝": "c", "吉": "j", "黑": "h", "哈": "h", "齐": "q", "牡": "m",
    "佳": "j", "绥": "s", "鹤": "h", "伊": "y", "津": "j", "京": "j", "冀": "j", "燕": "y",
    "晋": "j", "太": "t", "同": "t", "鲁": "l", "齐": "q", "青": "q", "烟": "y", "威": "w",
    "潍": "w", "临": "l", "济": "j", "枣": "z", "泰": "t", "日": "r", "滨": "b", "德": "d",
    "聊": "l", "菏": "h", "苏": "s", "锡": "x", "常": "c", "通": "t", "扬": "y", "镇": "z",
    "泰": "t", "盐": "y", "徐": "x", "淮": "h", "连": "l", "宿": "s", "皖": "w", "闽": "m",
    "鹭": "l", "榕": "r", "泉": "q", "漳": "z", "莆": "p", "龙": "l", "三": "s", "宁": "n",
    "鄂": "e", "汉": "h", "荆": "j", "襄": "x", "宜": "y", "黄": "h", "孝": "x", "咸": "x",
    "恩": "e", "湘": "x", "岳": "y", "衡": "h", "株": "z", "潭": "t", "邵": "s", "常": "c",
    "益": "y", "郴": "c", "永": "y", "怀": "h", "娄": "l", "张": "z", "Ａ": "a", "Ｂ": "b",
    "Ｕ": "u", "Ｗ": "w", "Ｄ": "d", "－": "", "-": "", " ": "", "·": "", "（": "", "）": "",
}


def _pinyin_initials(text: str) -> str:
    out: list[str] = []
    for ch in str(text or "").strip():
        if ch in _PY_OVERRIDES:
            v = _PY_OVERRIDES[ch]
            if v:
                out.append(v)
            continue
        if ch.isascii():
            if ch.isalnum():
                out.append(ch.lower())
            continue
        try:
            b = ch.encode("gbk")
        except Exception:  # noqa: BLE001
            continue
        if len(b) == 2:
            code = (b[0] << 8) + b[1]
            if 0xB0A1 <= code <= 0xD7F9:
                letter = "a"
                for bound, lch in _GBK_PINYIN_BOUNDS:
                    if code >= bound:
                        letter = lch
                    else:
                        break
                out.append(letter)
    return "".join(out)


_SEARCH_INDEX_CACHE: tuple[Any, list[list[str]]] | None = None


@router.get("/search/index")
def search_index() -> dict[str, Any]:
    """全市场通达信式「键盘精灵」轻量拼音索引（个股 + 板块 + 产业链），按数据指纹缓存。"""
    global _SEARCH_INDEX_CACHE
    fp = views.fingerprint()
    if _SEARCH_INDEX_CACHE is not None and _SEARCH_INDEX_CACHE[0] == fp:
        return {"items": _SEARCH_INDEX_CACHE[1]}

    items: list[list[str]] = []
    seen_stocks: set[str] = set()
    # 1. 个股（优先 p8_company_profile，覆盖全市场 ~5600 只）
    if views.table_exists("v_company_profile"):
        df_s = views.query(
            "SELECT ts_code, name, industry FROM v_company_profile "
            "WHERE trade_date = (SELECT max(trade_date) FROM v_company_profile) ORDER BY ts_code"
        )
        for r in views.records(df_s):
            code = str(r.get("ts_code") or "")
            name = str(r.get("name") or "")
            if not code or not name or code in seen_stocks:
                continue
            seen_stocks.add(code)
            short_code = code.split(".")[0]
            items.append(["s", code, short_code, name, _pinyin_initials(name), str(r.get("industry") or "")])
    elif views.table_exists("v_stock_rank"):
        df_s = views.query(
            "SELECT ts_code, any_value(name) AS name FROM v_stock_rank "
            "WHERE trade_date = (SELECT max(trade_date) FROM v_stock_rank) GROUP BY 1 ORDER BY 1"
        )
        for r in views.records(df_s):
            code = str(r.get("ts_code") or "")
            name = str(r.get("name") or "")
            if not code or not name or code in seen_stocks:
                continue
            seen_stocks.add(code)
            items.append(["s", code, code.split(".")[0], name, _pinyin_initials(name), ""])

    # 2. 板块（申万为主）
    if views.table_exists("v_board_rank"):
        df_b = views.query(
            "SELECT board_id, board_name, caliber, level FROM v_board_rank "
            "WHERE trade_date = (SELECT max(trade_date) FROM v_board_rank) ORDER BY caliber, level, board_name"
        )
        for r in views.records(df_b):
            bid = str(r.get("board_id") or "")
            bname = str(r.get("board_name") or "")
            if not bid or not bname:
                continue
            tag = f"{'中证' if r.get('caliber') == 'csi_exact' else '申万'}{r.get('level') or ''}"
            items.append(["b", bid, bid.split(":")[-1], bname, _pinyin_initials(bname), tag])

    # 3. 19 条产业链与细分环节
    if views.table_exists("v_chain_snapshot"):
        df_c = views.query(
            "SELECT chain_id, chain_name, node_id, node_name, is_chain FROM v_chain_snapshot "
            "WHERE trade_date = (SELECT max(trade_date) FROM v_chain_snapshot)"
        )
        for r in views.records(df_c):
            cid = str(r.get("chain_id") or "")
            cname = str(r.get("chain_name") or "")
            if r.get("is_chain"):
                items.append(["c", cid, cid, cname, _pinyin_initials(cname), "产业链"])
            else:
                nid = str(r.get("node_id") or "")
                nname = str(r.get("node_name") or "")
                items.append(["n", f"{cid}:{nid}", nid, nname, _pinyin_initials(nname), cname[:8]])

    # 4. 48 个核心商品期货品种
    if views.table_exists("v_commodity_map"):
        df_f = views.query(
            "SELECT DISTINCT fut_code, fut_name, fut_group, commodity_order "
            "FROM v_commodity_map ORDER BY commodity_order"
        )
        for r in views.records(df_f):
            fc = str(r.get("fut_code") or "")
            fn = str(r.get("fut_name") or "")
            fg = str(r.get("fut_group") or "商品期货")
            if fc and fn:
                items.append(["f", fc, fc.split(".")[0], fn, _pinyin_initials(fn), fg])

    _SEARCH_INDEX_CACHE = (fp, items)
    return {"items": items}


# ---------------------------------------------------------------- meta
@router.get("/meta/trade_dates")
def meta_trade_dates() -> dict[str, Any]:
    """返回近 5 年可用交易日列表与经典历史复盘节点，供顶部全局历史回放选择器使用。"""
    from . import replay

    return _envelope(replay.available_trade_dates())


@router.get("/meta/status")
def meta_status() -> dict[str, Any]:
    anchor = ""
    latest_trend = ""
    reasons: list[str] = []
    tables: list[dict[str, Any]] = []

    # 依赖表新鲜度（每张表只查一次，复用结果避免重复扫描 v_board_rank / v_board_trend）
    spec = [
        ("p8_board_rank", "v_board_rank", "research"),
        ("p8_etf_rank", "v_etf_rank", "research"),
        ("p8_stock_rank", "v_stock_rank", "research"),
        ("board_trend", "v_board_trend", "research"),
        ("composite", "v_composite", "findings"),
    ]
    today = pd.Timestamp.utcnow().normalize().tz_localize(None)
    for label, view, layer in spec:
        if not views.table_exists(view):
            tables.append({"name": label, "layer": layer, "rows": 0, "last_date": None,
                           "age_days": None, "stale": True, "reason": "表不存在"})
            continue
        row = views.query(f"SELECT max(trade_date) AS d, count(*) AS n FROM {view}")
        last = str(row["d"].iloc[0]) if not row.empty and row["d"].iloc[0] is not None else None
        if view == "v_board_rank" and last:
            anchor = last
        elif view == "v_board_trend" and last:
            latest_trend = last
        age = (today - pd.Timestamp(last)).days if last else None
        stale = bool(age is None or age > 7)
        tables.append({
            "name": label, "layer": layer, "rows": int(row["n"].iloc[0]),
            "last_date": last, "age_days": age, "stale": stale,
            "reason": "" if not stale else "超过 7 个自然日未更新",
        })
        if stale:
            reasons.append(f"{label} 数据停在 {last}（{age} 天前）")

    if latest_trend and anchor and anchor != latest_trend:
        reasons.insert(0, f"板块榜锚点 {anchor} 落后于行情最新日 {latest_trend}")

    # 双口径差值监控
    caliber: dict[str, Any] = {}
    if views.table_exists("v_caliber_diff"):
        cd = views.query(
            "SELECT trade_date, diff_pp, abs_diff_pp, alert, over_streak, threshold_pp "
            "FROM v_caliber_diff ORDER BY trade_date DESC LIMIT 1"
        )
        if not cd.empty:
            r = cd.iloc[0]
            caliber = {
                "trade_date": str(r["trade_date"]),
                "diff_pp": None if pd.isna(r["diff_pp"]) else float(r["diff_pp"]),
                "abs_diff_pp": None if pd.isna(r["abs_diff_pp"]) else float(r["abs_diff_pp"]),
                "threshold_pp": None if pd.isna(r["threshold_pp"]) else float(r["threshold_pp"]),
                "alert": bool(r["alert"]) if not pd.isna(r["alert"]) else False,
                "over_streak": int(r["over_streak"]) if not pd.isna(r["over_streak"]) else 0,
            }

    market = _market_state()

    return _envelope({
        "anchor_date": anchor or None,
        "oos_label": dc.oos_label(anchor) if anchor else None,
        "checked_at": pd.Timestamp.utcnow().isoformat(),
        "stale": bool(reasons),
        "reasons": reasons,
        "tables": tables,
        "caliber_diff": caliber,
        "market_state": market,
        "labels": {"burned_oos": dc.BURNED_OOS, "shadow_live": dc.SHADOW_LIVE,
                   "burned_oos_window": [dc.BURNED_OOS_START, dc.BURNED_OOS_END]},
    })


# ---------------------------------------------------------------- radar
@router.get("/radar")
def radar(
    caliber: str | None = None,
    level: str | None = None,
) -> dict[str, Any]:
    if not views.table_exists("v_board_rank"):
        raise HTTPException(status_code=503, detail="板块榜尚未生成，请先运行 build_p8_snapshot")
    where = ["trade_date = (SELECT max(trade_date) FROM v_board_rank)"]
    params: list[Any] = []
    if caliber:
        where.append("caliber = ?")
        params.append(caliber)
    if level:
        where.append("level = ?")
        params.append(level)
    df = views.query(
        f"SELECT * FROM v_board_rank WHERE {' AND '.join(where)} "
        "ORDER BY caliber, level, pool_rank",
        params,
    )
    if df.empty:
        raise HTTPException(status_code=503, detail="板块榜为空")

    anchor = str(df["trade_date"].max())
    from .rules import latest_period

    lp = latest_period(anchor)
    recs = views.records(df)
    entry = [r for r in recs if r["zone_status"] == dc_zone("entry")]
    hold = [r for r in recs if r["zone_status"] == dc_zone("hold")]
    exit_ = [r for r in recs if r["zone_status"] == dc_zone("exit")]
    watch = [r for r in recs if r["zone_status"] == dc_zone("watch")]

    return _envelope({
        "anchor_date": anchor,
        "oos_label": dc.oos_label(anchor),
        "pool": lp,
        "counts": {"entry": len(entry), "hold": len(hold), "exit": len(exit_), "watch": len(watch)},
        "zones": {"entry": entry, "hold": hold, "exit": exit_},
        "watch": watch[:40],
        "cash_slot_share_avg": float(df["cash_slot_share"].mean()),
        "executable_boards": int(df["executable"].sum()),
        "total_boards": int(len(df)),
        "signal_note": dc.SIGNAL_STATUS_NOTE,
    })


# ---------------------------------------------------------------- 驾驶舱
COCKPIT_LEVELS = {"L1", "L2"}
COCKPIT_STYLES = {"cyclical", "dividend", "growth"}


@router.get("/cockpit")
def cockpit(
    caliber: str | None = None,
    level: str | None = None,
    style: str | None = None,
    executable_only: bool = False,
    zone: str | None = None,
    asof: str | None = Query(None, description="历史回放日期 YYYY-MM-DD"),
    show_future: bool = Query(False, description="回放模式下是否附带 T+5/T+20 真实后续涨跌"),
) -> dict[str, Any]:
    """按 5 大状态区分组的板块卡片（透明 5+4 规则，非黑盒评分），支持近 5 年历史回放。"""
    from . import replay, strategies
    from .cockpit import ZONE_ORDER, ZONE_SUBTITLE

    if not views.table_exists("v_cockpit_snapshot"):
        raise HTTPException(status_code=503, detail="驾驶舱快照尚未生成，请先运行 build_p8_snapshot")
    if level and level not in COCKPIT_LEVELS:
        raise HTTPException(status_code=400, detail=f"不支持的层级: {level}")
    if style and style not in COCKPIT_STYLES:
        raise HTTPException(status_code=400, detail=f"不支持的行业风格: {style}")

    if zone and zone not in ZONE_ORDER:
        raise HTTPException(status_code=400, detail=f"未知状态区: {zone}")

    # 下推到 SQL：只读最新交易日与命中的筛选行，禁止把历史全表拉进内存
    meta_df = views.query(
        "SELECT max(trade_date) AS d, "
        "sum(CASE WHEN trade_date = (SELECT max(trade_date) FROM v_cockpit_snapshot) THEN 1 ELSE 0 END) AS n "
        "FROM v_cockpit_snapshot"
    )
    if meta_df.empty or meta_df["d"].iloc[0] is None:
        raise HTTPException(status_code=503, detail="驾驶舱快照为空")
    latest_anchor = str(meta_df["d"].iloc[0])
    total_all = int(meta_df["n"].iloc[0])
    eff_date, _, is_replay = replay.resolve_asof(asof)
    anchor = eff_date if (is_replay and eff_date) else latest_anchor

    where = ["trade_date = ?"]
    params: list[Any] = [latest_anchor]
    if caliber:
        where.append("caliber = ?")
        params.append(caliber)
    if level:
        where.append("level = ?")
        params.append(level)
    if style:
        where.append("style = ?")
        params.append(style)
    if executable_only:
        where.append("executable = true")
    if zone and not is_replay:
        where.append("zone_label = ?")
        params.append(zone)

    df = views.query(
        f"SELECT * FROM v_cockpit_snapshot WHERE {' AND '.join(where)}",
        params,
    )

    recs = views.records(df)

    # 驾驶舱首页保持「纯板块」口径：仅对当前筛选结果 recs 附加 7 年实证节奏，并切分出 3 个并列节奏分区
    mr_cur = _market_regime_map([anchor]).get(anchor) if is_replay else _latest_market_regime()
    rhythm_radar: dict[str, list[dict[str, Any]]] = {
        "capitulation_boards": [],
        "left_trial_boards": [],
        "overheat_boards": [],
    }
    if is_replay:
        recs = replay.build_replay_cockpit_rows(anchor, recs)
        if zone:
            recs = [r for r in recs if r.get("zone_label") == zone]
        if show_future:
            replay.attach_board_future_returns(recs, anchor)
        for r in recs:
            rc = str(r.get("rhythm_code") or "")
            q = int(r.get("empirical_quintile") or 0)
            vo = float(r.get("valuation_odds") or 0.0)
            r["is_prime_left"] = bool(rc == "LEFT_TRIAL" and vo >= 70.0 and q >= 4)
            is_pr, pr_tag, pr_h = replay.classify_board_prime_right(
                rhythm_code=rc,
                flow_resonance=r.get("flow_resonance"),
                risk_gate=r.get("risk_gate"),
                quintile=q,
                ret60=r.get("ret60"),
                market_regime=mr_cur,
            )
            r["is_prime_right"] = is_pr
            if is_pr:
                r["prime_right_tag"] = pr_tag
                r["prime_right_horizons"] = pr_h
        rhythm_radar["capitulation_boards"] = sorted(
            [r for r in recs if r.get("rhythm_code") in ("GOLDEN_CAPITULATION", "CAPITULATION")],
            key=lambda x: (0 if x.get("rhythm_code") == "GOLDEN_CAPITULATION" else 1, -(x.get("empirical_score") or 0)),
        )
        rhythm_radar["left_trial_boards"] = sorted(
            [r for r in recs if r.get("rhythm_code") == "LEFT_TRIAL"],
            key=lambda x: (0 if x.get("is_prime_left") else 1, -(x.get("empirical_score") or 0)),
        )
        rhythm_radar["overheat_boards"] = sorted(
            [r for r in recs if r.get("rhythm_code") == "SHORT_OVERHEAT"],
            key=lambda x: -(x.get("risk_level") or 0),
        )
    elif views.table_exists("v_empirical_board"):
        eb = views.records(views.query(
            "SELECT board_id, valuation_odds, flow_resonance, composite_score, quintile, risk_gate, "
            "rhythm_code, rhythm_label, win_rate_60d, p10_tail_60d, empirical_rr_60d "
            "FROM v_empirical_board WHERE trade_date = (SELECT max(trade_date) FROM v_empirical_board)"
        ))
        eb_map = {str(r["board_id"]): r for r in eb}
        ret60_map: dict[str, Any] = {}
        if views.table_exists("v_board_trend"):
            tdf = views.query(
                "SELECT board_id, ret60 FROM v_board_trend "
                "WHERE trade_date = (SELECT max(trade_date) FROM v_board_trend)"
            )
            ret60_map = {str(x["board_id"]): x.get("ret60") for x in views.records(tdf)}
        for r in recs:
            er = eb_map.get(str(r.get("board_id") or ""))
            if er:
                r["rhythm_code"] = er.get("rhythm_code")
                r["rhythm_label"] = er.get("rhythm_label")
                r["empirical_quintile"] = er.get("quintile")
                r["empirical_score"] = er.get("composite_score")
                r["empirical_rr_60d"] = er.get("empirical_rr_60d")
                r["win_rate_60d"] = er.get("win_rate_60d")
                r["valuation_odds"] = er.get("valuation_odds")
                q_pb = r.get("q_pb")
                q_mf = r.get("q_mf")
                vo = float(er.get("valuation_odds") or 0.0)
                q = int(er.get("quintile") or 0)
                r["is_prime_left"] = bool(
                    r.get("rhythm_code") == "LEFT_TRIAL"
                    and ((q_pb is not None and float(q_pb) <= 0.30) or vo >= 70.0)
                    and ((q_mf is not None and float(q_mf) >= 0.60) or q >= 4)
                )
                is_pr, pr_tag, pr_h = replay.classify_board_prime_right(
                    rhythm_code=str(r.get("rhythm_code") or ""),
                    flow_resonance=er.get("flow_resonance"),
                    risk_gate=er.get("risk_gate"),
                    quintile=q,
                    ret60=ret60_map.get(str(r.get("board_id") or "")),
                    market_regime=mr_cur,
                )
                r["is_prime_right"] = is_pr
                if is_pr:
                    r["prime_right_tag"] = pr_tag
                    r["prime_right_horizons"] = pr_h
        rhythm_radar["capitulation_boards"] = sorted(
            [r for r in recs if r.get("rhythm_code") in ("GOLDEN_CAPITULATION", "CAPITULATION")],
            key=lambda x: (0 if x.get("rhythm_code") == "GOLDEN_CAPITULATION" else 1, -(x.get("empirical_score") or 0)),
        )
        rhythm_radar["left_trial_boards"] = sorted(
            [r for r in recs if r.get("rhythm_code") == "LEFT_TRIAL"],
            key=lambda x: (0 if x.get("is_prime_left") else 1, -(x.get("empirical_score") or 0)),
        )
        rhythm_radar["overheat_boards"] = sorted(
            [r for r in recs if r.get("rhythm_code") == "SHORT_OVERHEAT"],
            key=lambda x: -(x.get("risk_level") or 0),
        )

    # 附加板块级实证波段策略（黄金冰点 Pro / 板块广度冰点反转 / 优选右侧多周期）
    b_sig_map = strategies.evaluate_board_strategies(
        anchor, is_replay, mr_cur,
        board_ids=[str(r.get("board_id") or "") for r in recs if r.get("board_id")],
    )
    for r in recs:
        bsigs = b_sig_map.get(str(r.get("board_id") or ""), [])
        if bsigs:
            r["strategy_signals"] = bsigs

    groups: list[dict[str, Any]] = []
    for z in ZONE_ORDER:
        rows = [r for r in recs if r["zone_label"] == z]
        if z == "右侧机会区":
            rows.sort(key=lambda r: (0 if r.get("is_prime_right") else 1, -(r.get("opportunity_readiness") or 0)))
        elif z in ("左侧击球区", "临界观察区"):
            rows.sort(key=lambda r: -(r.get("opportunity_readiness") or 0))
        elif z == "风险预警区":
            rows.sort(key=lambda r: -(r.get("risk_level") or 0))
        else:
            rows.sort(key=lambda r: (r.get("pool_rank") or 999, r.get("board_name") or ""))
        groups.append({
            "zone_label": z, "zone_subtitle": ZONE_SUBTITLE[z],
            "count": len(rows), "boards": rows,
        })

    counts = {z: len([r for r in recs if r["zone_label"] == z]) for z in ZONE_ORDER}
    m_state = replay.market_state_asof(anchor) if is_replay else _market_state()
    action_brief = replay.build_action_brief(anchor, is_replay, mr_cur)
    return _envelope({
        "anchor_date": anchor,
        "is_replay": is_replay,
        "show_future": bool(is_replay and show_future),
        "oos_label": dc.oos_label(anchor),
        "market_state": m_state,
        "market_regime": mr_cur,
        "action_brief": action_brief,
        "filters": {"caliber": caliber, "level": level, "style": style,
                    "executable_only": bool(executable_only), "zone": zone},
        "counts": counts,
        "total": len(recs),
        "total_all": total_all,
        "style_counts": {k: int(v) for k, v in df["style"].value_counts().items()} if not df.empty else {},
        "executable_boards": int(df["executable"].sum()) if (not df.empty and "executable" in df) else 0,
        "zones": groups,
        "rhythm_radar": rhythm_radar,
        "cockpit_note": dc.COCKPIT_NOTE,
        "zone_rule_note": dc.ZONE_RULE_NOTE,
        "signal_note": dc.SIGNAL_STATUS_NOTE,
    })


@router.get("/cockpit/stats")
def cockpit_stats() -> dict[str, Any]:
    """5 大状态区自 2026-11-25 起的活体胜率与赔率（优先直读预计算 JSON，避免每次请求扫全表）。"""
    stats_path = layer_dir("findings") / "p8_zone_shadow_stats.json"
    log_dir = layer_dir("findings") / "p8_zone_shadow_log"
    payload: dict[str, Any] | None = None
    if stats_path.exists():
        try:
            json_mtime = stats_path.stat().st_mtime
            log_newer = any(
                f.stat().st_mtime > json_mtime for f in log_dir.rglob("*.parquet")
            ) if log_dir.exists() else False
            if not log_newer:
                payload = json.loads(stats_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - 损坏时退回实时重算
            payload = None
    if payload is None:
        from .zone_shadow import stats

        payload = stats()
    return _envelope({
        "anchor_date": (views.query("SELECT max(trade_date) AS d FROM v_cockpit_snapshot")
                        .pipe(lambda d: str(d["d"].iloc[0])) if views.table_exists("v_cockpit_snapshot")
                        else None),
        "shadow": payload,
        "cockpit_note": dc.COCKPIT_NOTE,
    })


def dc_zone(kind: str) -> str:
    from .rules import ZONE_ENTRY, ZONE_EXIT, ZONE_HOLD, ZONE_WATCH

    return {"entry": ZONE_ENTRY, "hold": ZONE_HOLD, "exit": ZONE_EXIT, "watch": ZONE_WATCH}[kind]


# ---------------------------------------------------------------- rankings
def _rank_query(
    view: str,
    *,
    where: list[str],
    params: list[Any],
    sort: str,
    order: str,
    limit: int,
    offset: int,
    extra_select: str = "*",
) -> tuple[list[dict[str, Any]], int]:
    # 榜单是「单日快照」，必须锁到最新一期。否则一旦库里同时存在两期
    # （跨年分区未清理、或重复写入），未加约束的查询会把同一批板块返回两次。
    where = [*where, f"trade_date = (SELECT max(trade_date) FROM {view})"]
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = views.query(f"SELECT count(*) AS n FROM {view}{clause}", params)
    n = int(total["n"].iloc[0]) if not total.empty else 0
    df = views.query(
        f"SELECT {extra_select} FROM {view}{clause} ORDER BY {sort} {order} LIMIT ? OFFSET ?",
        [*params, limit, offset],
    )
    return views.records(df), n


@router.get("/rankings/boards")
def rankings_boards(
    caliber: str | None = Query(None),
    level: str | None = Query(None),
    zone: str | None = Query(None, description="Top2 进场区 / 持仓区 / Top5 出场区 / 观望"),
    executable: bool | None = Query(None),
    sort: str = Query("strength_pct"),
    order: str = Query("desc"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    sort = _order(sort, BOARD_SORT, "strength_pct")
    order = "asc" if order.lower() == "asc" else "desc"
    where: list[str] = []
    params: list[Any] = []
    if caliber:
        where.append("caliber = ?")
        params.append(caliber)
    if level:
        where.append("level = ?")
        params.append(level)
    if zone:
        where.append("zone_status = ?")
        params.append(zone)
    if executable is not None:
        where.append("executable = ?")
        params.append(executable)
    rows, total = _rank_query("v_board_rank", where=where, params=params, sort=sort,
                              order=order, limit=limit, offset=offset)
    return _envelope({"total": total, "rows": rows, "sort": sort, "order": order})


@router.get("/rankings/etfs")
def rankings_etfs(
    caliber: str | None = Query(None),
    level: str | None = Query(None),
    board_id: str | None = Query(None),
    executable: bool | None = Query(None),
    max_premium: float | None = Query(None, description="只看折溢价不超过该值（如 0.03）"),
    sort: str = Query("ret20"),
    order: str = Query("desc"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    sort = _order(sort, ETF_SORT, "ret20")
    order = "asc" if order.lower() == "asc" else "desc"
    where: list[str] = ["etf_code IS NOT NULL AND trim(CAST(etf_code AS VARCHAR)) <> ''"]
    params: list[Any] = []
    for col, val in (("caliber", caliber), ("level", level), ("board_id", board_id)):
        if val:
            where.append(f"{col} = ?")
            params.append(val)
    if executable is not None:
        where.append("executable = ?")
        params.append(executable)
    if max_premium is not None:
        where.append("premium IS NOT NULL AND premium <= ?")
        params.append(max_premium)
    rows, total = _rank_query("v_etf_rank", where=where, params=params, sort=sort,
                              order=order, limit=limit, offset=offset)
    return _envelope({
        "total": total, "rows": rows, "sort": sort, "order": order,
        "cost_hint_annual": dc.etf_gap_hint(),
        "coverage_note": "仅列出可映射到板块的 ETF；未覆盖的板块在雷达页标为「不可执行」。",
        "deviation_note": dc.ETF_DEVIATION_NOTE,
    })


@router.get("/rankings/stocks")
def rankings_stocks(
    board_id: str | None = Query(None),
    role: str | None = Query(None, description="leader / core / elastic / follow / excluded"),
    rhythm: str | None = Query(None, description="GOLDEN_CAPITULATION / CAPITULATION / LEFT_TRIAL / RIGHT_SWEET / SHORT_OVERHEAT / BEAR_WEAK"),
    risk: str | None = Query(None, description="只保留带风险标签的个股"),
    caliber: str | None = Query(None),
    keyword: str | None = Query(None),
    sort: str = Query("ret20_pct"),
    order: str = Query("desc"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    dedup: bool = Query(True, description="未指定板块时按股票代码去重（优先保留申万二级归属）"),
    quality_only: bool = Query(False, description="仅看非ST、无财务排雷、20日均额>=5000万的优质流动股"),
    asof: str | None = Query(None, description="历史回放日期 YYYY-MM-DD"),
    show_future: bool = Query(False, description="回放模式下是否附带 T+5/T+20 真实后续涨跌"),
) -> dict[str, Any]:
    from . import replay, strategies
    from ..research.empirical import RHYTHM_META

    sort = _order(sort, STOCK_SORT, "ret20_pct")
    order = "asc" if order.lower() == "asc" else "desc"
    eff_date, _, is_replay = replay.resolve_asof(asof)
    cur_mr = _market_regime_map([eff_date]).get(eff_date) if (is_replay and eff_date) else _latest_market_regime()

    view = "v_stock_rank"
    where: list[str] = []
    params: list[Any] = []
    if board_id:
        where.append("board_id = ?")
        params.append(board_id)
    if caliber:
        where.append(
            "board_id IN (SELECT board_id FROM v_board_rank "
            "WHERE caliber = ? AND trade_date = (SELECT max(trade_date) FROM v_board_rank))"
        )
        params.append(caliber)
    if role:
        where.append("role_tags LIKE ?")
        params.append(f"%{role}%")

    STRATEGY_FILTERS = {
        "GOLDEN_CAP_PRO", "PRIME_RIGHT", "PRIME_RIGHT_PRO",
        "PR_S5", "PR_LEAD", "PR_MA60", "PR_MA60_RECLAIM", "PR_PULLBACK",
        "DIVIDEND_DIP", "PANIC_PULLBACK", "PEAD_ACCEL", "QOQ_INFLECTION",
    }
    strat_sig_map: dict[str, list[dict[str, Any]]] | None = None
    if rhythm in STRATEGY_FILTERS:
        strat_sig_map, _ = strategies.evaluate_stock_strategies(
            eff_date or "", is_replay, cur_mr, strategy_filter=rhythm,
        )
        if not strat_sig_map:
            return _envelope({
                "total": 0, "rows": [], "sort": sort, "order": order,
                "anchor_date": eff_date, "is_replay": is_replay,
                "show_future": bool(is_replay and show_future),
                "market_regime": cur_mr, "role_note": dc.ROLE_NOTE,
                "note": f"当日暂无命中该策略（{rhythm}）的标的。",
            })
        hit_codes = sorted(strat_sig_map.keys())
        ph_hit = ",".join("?" for _ in hit_codes)
        where.append(f"ts_code IN ({ph_hit})")
        params.extend(hit_codes)
    elif rhythm:
        if is_replay and eff_date and views.table_exists("v_empirical_stock_hist"):
            where.append(
                "ts_code IN (SELECT ts_code FROM v_empirical_stock_hist "
                "WHERE rhythm_code = ? AND trade_date = ?)"
            )
            params.extend([rhythm, eff_date])
        elif views.table_exists("v_empirical_stock"):
            where.append(
                "ts_code IN (SELECT ts_code FROM v_empirical_stock "
                "WHERE rhythm_code = ? AND trade_date = (SELECT max(trade_date) FROM v_empirical_stock))"
            )
            params.append(rhythm)
    if risk:
        where.append("coalesce(risk_tags, '') <> ''")
    if quality_only:
        where.append("coalesce(name, '') NOT LIKE '%ST%'")
        where.append("coalesce(risk_tags, '') = ''")
        where.append("coalesce(amt20, 0) >= 50000")
    if keyword:
        where.append("(ts_code LIKE ? OR coalesce(name, '') LIKE ?)")
        params.extend([f"%{keyword}%", f"%{keyword}%"])

    emp_join_tbl = "v_empirical_stock_hist" if (is_replay and eff_date and views.table_exists("v_empirical_stock_hist")) else (
        "v_empirical_stock" if views.table_exists("v_empirical_stock") else ""
    )
    if dedup and not board_id and views.table_exists(view):
        cond_sql = (" AND " + " AND ".join(where)) if where else ""
        if emp_join_tbl:
            e_dt_cond = "trade_date = ?" if (is_replay and eff_date and emp_join_tbl == "v_empirical_stock_hist") else f"trade_date = (SELECT max(trade_date) FROM {emp_join_tbl})"
            e_params = [eff_date] if (is_replay and eff_date and emp_join_tbl == "v_empirical_stock_hist") else []
            base_sql = (
                f"WITH base_s AS ("
                f"  SELECT * EXCLUDE (_rn) FROM ("
                f"    SELECT *, row_number() OVER ("
                f"      PARTITION BY ts_code ORDER BY "
                f"        CASE WHEN board_id LIKE 'sw:801%' THEN 0 WHEN board_id LIKE 'sw:%' THEN 1 ELSE 2 END, "
                f"        board_id DESC"
                f"    ) AS _rn "
                f"    FROM {view} WHERE trade_date = (SELECT max(trade_date) FROM {view}){cond_sql}"
                f"  ) t WHERE _rn = 1"
                f"), emp_s AS ("
                f"  SELECT ts_code, valuation_odds, fundamental_accel, composite_score FROM {emp_join_tbl} WHERE {e_dt_cond}"
                f") SELECT base_s.*, emp_s.valuation_odds, emp_s.fundamental_accel, emp_s.composite_score "
                f"FROM base_s LEFT JOIN emp_s USING (ts_code)"
            )
            all_p = [*params, *e_params]
        else:
            base_sql = (
                f"SELECT * EXCLUDE (_rn) FROM ("
                f"  SELECT *, row_number() OVER ("
                f"    PARTITION BY ts_code ORDER BY "
                f"      CASE WHEN board_id LIKE 'sw:801%' THEN 0 WHEN board_id LIKE 'sw:%' THEN 1 ELSE 2 END, "
                f"      board_id DESC"
                f"  ) AS _rn "
                f"  FROM {view} WHERE trade_date = (SELECT max(trade_date) FROM {view}){cond_sql}"
                f") t WHERE _rn = 1"
            )
            all_p = list(params)
        total = int(views.query(f"SELECT count(*) AS n FROM ({base_sql}) c", all_p)["n"].iloc[0])
        df_res = views.query(
            f"SELECT * FROM ({base_sql}) q ORDER BY {sort} {order} NULLS LAST LIMIT ? OFFSET ?",
            [*all_p, limit, offset],
        )
        rows = views.records(df_res)
    else:
        if emp_join_tbl and sort in ("composite_score", "valuation_odds", "fundamental_accel"):
            cond_sql = (" AND " + " AND ".join(where)) if where else ""
            e_dt_cond = "trade_date = ?" if (is_replay and eff_date and emp_join_tbl == "v_empirical_stock_hist") else f"trade_date = (SELECT max(trade_date) FROM {emp_join_tbl})"
            e_params = [eff_date] if (is_replay and eff_date and emp_join_tbl == "v_empirical_stock_hist") else []
            base_sql = (
                f"WITH base_s AS (SELECT * FROM {view} WHERE trade_date = (SELECT max(trade_date) FROM {view}){cond_sql}), "
                f"emp_s AS (SELECT ts_code, valuation_odds, fundamental_accel, composite_score FROM {emp_join_tbl} WHERE {e_dt_cond}) "
                f"SELECT base_s.*, emp_s.valuation_odds, emp_s.fundamental_accel, emp_s.composite_score FROM base_s LEFT JOIN emp_s USING (ts_code)"
            )
            all_p = [*params, *e_params]
            total = int(views.query(f"SELECT count(*) AS n FROM ({base_sql}) c", all_p)["n"].iloc[0])
            df_res = views.query(
                f"SELECT * FROM ({base_sql}) q ORDER BY {sort} {order} NULLS LAST LIMIT ? OFFSET ?",
                [*all_p, limit, offset],
            )
            rows = views.records(df_res)
        else:
            rows, total = _rank_query(view, where=where, params=params, sort=sort,
                                      order=order, limit=limit, offset=offset)
    if rows:
        scodes = sorted({str(r["ts_code"]) for r in rows if r.get("ts_code")})
        emap: dict[str, dict[str, Any]] = {}
        if scodes:
            ph = ",".join("?" for _ in scodes)
            if is_replay and eff_date and views.table_exists("v_empirical_stock_hist"):
                edf = views.query(
                    f"SELECT ts_code, rhythm_code, quintile, risk_gate "
                    f"FROM v_empirical_stock_hist WHERE ts_code IN ({ph}) AND trade_date = ?",
                    [*scodes, eff_date],
                )
                for rec in views.records(edf):
                    rc = str(rec.get("rhythm_code") or "NEUTRAL")
                    rec["rhythm_label"] = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])["label"]
                    emap[str(rec["ts_code"])] = rec
                if views.table_exists("v_company_trend"):
                    pdf = views.query(
                        f"SELECT ts_code, close_fwd FROM v_company_trend WHERE ts_code IN ({ph}) AND trade_date = ?",
                        [*scodes, eff_date],
                    )
                    pmap = {str(x["ts_code"]): x.get("close_fwd") for x in views.records(pdf)}
                    for r in rows:
                        r["trade_date"] = eff_date
                        if str(r.get("ts_code") or "") in pmap:
                            r["v_close_fwd"] = pmap[str(r["ts_code"])]
            elif views.table_exists("v_empirical_stock"):
                edf = views.query(
                    f"SELECT ts_code, rhythm_code, rhythm_label, quintile, risk_gate "
                    f"FROM v_empirical_stock WHERE ts_code IN ({ph}) "
                    f"AND trade_date = (SELECT max(trade_date) FROM v_empirical_stock)",
                    scodes,
                )
                emap = {str(r["ts_code"]): r for r in views.records(edf)}

            bmap: dict[str, str] = {}
            bids = sorted({str(r["board_id"]) for r in rows if r.get("board_id")})
            if bids:
                bph = ",".join("?" for _ in bids)
                if is_replay and eff_date and views.table_exists("v_empirical_board_hist"):
                    bdf = views.query(
                        f"SELECT board_id, rhythm_code FROM v_empirical_board_hist "
                        f"WHERE board_id IN ({bph}) AND trade_date = ?",
                        [*bids, eff_date],
                    )
                    bmap = {str(x["board_id"]): str(x.get("rhythm_code") or "") for x in views.records(bdf)}
                elif views.table_exists("v_empirical_board"):
                    bdf = views.query(
                        f"SELECT board_id, rhythm_code FROM v_empirical_board "
                        f"WHERE board_id IN ({bph}) AND trade_date = (SELECT max(trade_date) FROM v_empirical_board)",
                        bids,
                    )
                    bmap = {str(x["board_id"]): str(x.get("rhythm_code") or "") for x in views.records(bdf)}

            panic = float(cur_mr.get("panic_ratio") or 0.5) if cur_mr else 0.5
            if strat_sig_map is None and scodes:
                strat_sig_map, _ = strategies.evaluate_stock_strategies(
                    eff_date or "", is_replay, cur_mr, ts_codes=scodes,
                )
            for r in rows:
                code = str(r.get("ts_code") or "")
                er = emap.get(code)
                if er:
                    rc = str(er.get("rhythm_code") or "")
                    r["rhythm_code"] = rc
                    r["rhythm_label"] = er.get("rhythm_label")
                    r["empirical_quintile"] = er.get("quintile")
                    r["empirical_gate"] = er.get("risk_gate")
                    sigs = (strat_sig_map or {}).get(code) or []
                    if sigs:
                        r["strategy_signals"] = sigs
                        top_s = sigs[0]
                        r["strategy_label"] = top_s["label"]
                        r["strategy_summary"] = top_s["summary"]
                        if top_s["group"] in ("PRIME_RIGHT", "PRIME_RIGHT_PRO"):
                            r["is_prime_right"] = True
                            r["prime_right_tag"] = top_s["label"]
                            r["prime_right_horizons"] = top_s["summary"]
                    if rc in ("GOLDEN_CAPITULATION", "CAPITULATION"):
                        brc = bmap.get(str(r.get("board_id") or ""), "")
                        if panic < 0.30 and brc in ("RIGHT_SWEET", "SHORT_OVERHEAT"):
                            r["board_sync_tag"] = "⚠强板块孤立跌"
                            r["board_sync_tone"] = "risk"
                        elif panic < 0.30 and brc in ("BEAR_WEAK", "CAPITULATION", "GOLDEN_CAPITULATION"):
                            r["board_sync_tag"] = "★板块同冷高低切"
                            r["board_sync_tone"] = "left"
                        elif panic >= 0.65:
                            r["board_sync_tag"] = "★系统性共振"
                            r["board_sync_tone"] = "left"
                        elif brc in ("BEAR_WEAK", "CAPITULATION", "GOLDEN_CAPITULATION"):
                            r["board_sync_tag"] = "板块同冷"
                            r["board_sync_tone"] = "trend"
                        elif brc in ("RIGHT_SWEET", "SHORT_OVERHEAT"):
                            r["board_sync_tag"] = "⚠板块偏强"
                            r["board_sync_tone"] = "edge"
        if is_replay and eff_date and show_future:
            replay.attach_stock_future_returns(rows, eff_date)
    return _envelope({
        "total": total, "rows": rows, "sort": sort, "order": order,
        "anchor_date": eff_date,
        "is_replay": is_replay,
        "show_future": bool(is_replay and show_future),
        "market_regime": cur_mr,
        "role_note": dc.ROLE_NOTE,
        "note": "同一只股票可能属于多个板块，未指定 board_id 时会重复出现，属预期。",
    })


# ---------------------------------------------------------------- 板块详情
@router.get("/boards/{board_id}")
def board_detail(
    board_id: str,
    days: int = Query(250, ge=30, le=3000),
    asof: str | None = Query(None, description="历史回放日期 YYYY-MM-DD"),
    show_future: bool = Query(False, description="回放模式下是否显示后续 60 日真实走势"),
) -> dict[str, Any]:
    from . import replay

    if not views.table_exists("v_board_rank"):
        raise HTTPException(status_code=503, detail="板块榜尚未生成")
    head = views.query(
        "SELECT * FROM v_board_rank WHERE board_id = ? "
        "AND trade_date = (SELECT max(trade_date) FROM v_board_rank) "
        "ORDER BY trade_date DESC LIMIT 1",
        [board_id],
    )
    if head.empty:
        raise HTTPException(status_code=404, detail=f"板块 {board_id} 不在当前榜单内")
    info = views.records(head)[0]
    latest_anchor = str(info["trade_date"])
    eff_date, _, is_replay = replay.resolve_asof(asof)
    anchor = eff_date if (is_replay and eff_date) else latest_anchor
    end_date = replay.future_end_date(anchor, 60) if (is_replay and show_future) else (anchor if is_replay else None)

    if end_date:
        trend = views.query(
            "SELECT trade_date, close, ma20, ma60, ret20, ret60, drawdown60, amount_pct20 "
            "FROM v_board_trend WHERE board_id = ? AND trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
            [board_id, end_date, days],
        ).sort_values("trade_date")
    else:
        trend = views.query(
            "SELECT trade_date, close, ma20, ma60, ret20, ret60, drawdown60, amount_pct20 "
            "FROM v_board_trend WHERE board_id = ? ORDER BY trade_date DESC LIMIT ?",
            [board_id, days],
        ).sort_values("trade_date")

    breadth = pd.DataFrame()
    if views.table_exists("v_board_breadth"):
        if end_date:
            breadth = views.query(
                "SELECT trade_date, up_ratio, above_ma20_ratio, new_high_20_ratio, valid_member_count "
                "FROM v_board_breadth WHERE board_id = ? AND trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
                [board_id, end_date, days],
            ).sort_values("trade_date")
        else:
            breadth = views.query(
                "SELECT trade_date, up_ratio, above_ma20_ratio, new_high_20_ratio, valid_member_count "
                "FROM v_board_breadth WHERE board_id = ? ORDER BY trade_date DESC LIMIT ?",
                [board_id, days],
            ).sort_values("trade_date")

    etfs: list[dict[str, Any]] = []
    if views.table_exists("v_etf_rank"):
        etfs = views.records(views.query(
            "SELECT * FROM v_etf_rank WHERE board_id = ? "
            "AND trade_date = (SELECT max(trade_date) FROM v_etf_rank)",
            [board_id],
        ))

    roles: list[dict[str, Any]] = []
    if views.table_exists("v_stock_rank"):
        roles = views.records(views.query(
            "SELECT ts_code, name, role_tags, risk_tags, ret20, ret20_pct, dd20, pb_pct, ep_pct, "
            "circ_mv, amt20, v_close_fwd FROM v_stock_rank WHERE board_id = ? "
            "AND trade_date = (SELECT max(trade_date) FROM v_stock_rank) "
            "ORDER BY ret20_pct DESC LIMIT 50",
            [board_id],
        ))

    news: list[dict[str, Any]] = []
    if views.table_exists("v_news_board"):
        news = views.records(views.query(
            "SELECT trade_date, news_count, titles FROM v_news_board WHERE board_id = ? "
            "ORDER BY trade_date DESC LIMIT 5",
            [board_id],
        ))

    track = []
    try:
        from .rules import pool_track

        track = pool_track(board_id, limit=52)
    except Exception:  # noqa: BLE001
        track = []

    reference: dict[str, Any] = {}
    if views.table_exists("v_vehicle_compare"):
        ref = views.query(
            "SELECT segment, vehicle, role, top_n, excess_ann, gross_excess_ann, cost_drag_ann, "
            "ann_turnover, random_p99_2, oos_label FROM v_vehicle_compare "
            "ORDER BY segment DESC, vehicle_key"
        )
        reference = {
            "rows": views.records(ref),
            "note": "板块层参照 P7 三载体结论；segment=BURNED_OOS 的行已打标，不可当作干净样本外。",
        }

    cockpit_row: dict[str, Any] = {}
    if views.table_exists("v_cockpit_snapshot"):
        ck = views.query(
            "SELECT * FROM v_cockpit_snapshot WHERE board_id = ? ORDER BY trade_date DESC LIMIT 1",
            [board_id],
        )
        if not ck.empty:
            cockpit_row = views.records(ck)[0]

    cockpit_history: list[dict[str, Any]] = []
    try:
        from .cockpit import board_history

        cockpit_history = board_history(
            board_id, days=int(days), latest_snapshot=cockpit_row or None,
        )
    except Exception as exc:  # noqa: BLE001 - 单测桩缺表时安全降级为空列表
        logger.debug("board_history skipped for %s: %s", board_id, exc)
        cockpit_history = []

    empirical_row: dict[str, Any] | None = None
    if views.table_exists("v_empirical_board"):
        emp_df = views.query(
            "SELECT * FROM v_empirical_board WHERE board_id = ? "
            "AND trade_date = (SELECT max(trade_date) FROM v_empirical_board) LIMIT 1",
            [board_id],
        )
        if not emp_df.empty:
            empirical_row = _format_empirical(views.records(emp_df)[0], "board")

    empirical_history: list[dict[str, Any]] = []
    if views.table_exists("v_empirical_board_hist"):
        if end_date:
            eh_df = views.query(
                "SELECT trade_date, valuation_odds, fundamental_accel, trend_structure, flow_resonance, "
                "composite_score, quintile, risk_gate, risk_flag_count, risk_mask, rhythm_code "
                "FROM v_empirical_board_hist WHERE board_id = ? AND trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
                [board_id, end_date, days],
            ).sort_values("trade_date")
        else:
            eh_df = views.query(
                "SELECT trade_date, valuation_odds, fundamental_accel, trend_structure, flow_resonance, "
                "composite_score, quintile, risk_gate, risk_flag_count, risk_mask, rhythm_code "
                "FROM v_empirical_board_hist WHERE board_id = ? ORDER BY trade_date DESC LIMIT ?",
                [board_id, days],
            ).sort_values("trade_date")
        empirical_history = _enrich_empirical_history(views.records(eh_df), "board")

    breadth_recs = views.records(breadth)
    board_local_map: dict[str, dict[str, Any]] = {}
    for br in breadth_recs:
        td = str(br.get("trade_date") or "")
        board_local_map[td] = {
            "above_ma20_ratio": br.get("above_ma20_ratio"),
            "up_ratio": br.get("up_ratio"),
        }
    for row in empirical_history:
        td = str(row.get("trade_date") or "")
        loc = dict(board_local_map.get(td) or {})
        if td == latest_anchor:
            loc["crowding_pct"] = info.get("crowding_pct")
            loc["pb_pct"] = info.get("valuation_pct")
        row["local_temp"] = _build_local_temp(row, side="board", local_row=loc)

    if is_replay:
        matched = next((r for r in empirical_history if str(r.get("trade_date")) == anchor), None)
        if matched:
            empirical_row = matched
    elif empirical_row:
        td = str(empirical_row.get("trade_date") or latest_anchor)
        loc = {
            **(board_local_map.get(td) or {}),
            "crowding_pct": info.get("crowding_pct"),
            "pb_pct": info.get("valuation_pct"),
        }
        if loc.get("above_ma20_ratio") is None:
            loc["above_ma20_ratio"] = info.get("above_ma20_ratio")
        if loc.get("up_ratio") is None:
            loc["up_ratio"] = info.get("up_ratio")
        empirical_row["local_temp"] = _build_local_temp(empirical_row, side="board", local_row=loc)

    if empirical_row:
        from . import strategies

        b_sigs = strategies.evaluate_board_strategies(
            anchor, is_replay, empirical_row.get("market_regime"), board_ids=[board_id],
        ).get(board_id, [])
        empirical_row["strategy_signals"] = b_sigs

    return _envelope({
        "board_id": board_id,
        "anchor_date": anchor,
        "replay_asof": anchor if is_replay else None,
        "is_replay": is_replay,
        "show_future": bool(is_replay and show_future),
        "oos_label": dc.oos_label(anchor),
        "info": info,
        "cockpit": cockpit_row,
        "cockpit_history": cockpit_history,
        "empirical": empirical_row,
        "empirical_history": empirical_history,
        "trend": views.records(trend),
        "breadth": breadth_recs,
        "etfs": etfs,
        "roles": roles,
        "news": news,
        "pool_track": track,
        "reference": reference,
        "price_note": "趋势/广度曲线为板块指数收盘（价格指数，不含分红）；个股价格列为 v_close_fwd 动态前复权。",
    })


# ---------------------------------------------------------------- 影子账本
@router.get("/shadow/ledger")
def shadow_ledger(limit: int = Query(500, ge=1, le=5000)) -> dict[str, Any]:
    if not views.table_exists("v_shadow_log"):
        return _envelope({"rows": [], "total": 0, "status": "empty",
                          "note": "尚未产生冻结记录；调度脚本运行后自动追加。"})
    df = views.query("SELECT * FROM v_shadow_log ORDER BY trade_date DESC, pool_rank LIMIT ?", [limit])
    total = views.query("SELECT count(DISTINCT trade_date) AS n FROM v_shadow_log")
    return _envelope({
        "rows": views.records(df),
        "total": int(total["n"].iloc[0]) if not total.empty else 0,
        "status": "ok",
        "label": dc.SHADOW_LIVE,
        "note": "影子账本只增不改，用于 2027 年起干净样本外的现场检验；不参与任何历史统计。",
    })


# ---------------------------------------------------------------- 口径页
@router.get("/methodology")
def methodology() -> dict[str, Any]:
    return _envelope(dc.methodology_payload())


# ---------------------------------------------------------------- 产业链与细分环节
def _parse_upstream(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    try:
        val = json.loads(str(raw))
        return [str(x) for x in val] if isinstance(val, list) else []
    except Exception:  # noqa: BLE001
        return []


@router.get("/chains/overview")
def chains_overview(
    style: str | None = None,
    asof: str | None = Query(None, description="历史回放日期 YYYY-MM-DD"),
    show_future: bool = Query(False, description="回放模式下是否附带 T+5/T+20 真实后续涨跌"),
) -> dict[str, Any]:
    """全市场产业链机会总览：走强方向 / 刚启动细分 / 极低估环节 / 拥挤预警 / 上下游传导差，支持近 5 年历史回放。"""
    from . import replay
    from ..research.empirical import RHYTHM_META

    if not views.table_exists("v_chain_snapshot"):
        raise HTTPException(status_code=503, detail="产业链快照尚未生成，请先运行 build_chain_snapshots")
    df = views.query(
        "SELECT * FROM v_chain_snapshot "
        "WHERE trade_date = (SELECT max(trade_date) FROM v_chain_snapshot)"
    )
    if df.empty:
        raise HTTPException(status_code=503, detail="产业链快照为空")
    latest_anchor = str(df["trade_date"].max())
    eff_date, _, is_replay = replay.resolve_asof(asof)
    anchor = eff_date if (is_replay and eff_date) else latest_anchor
    if style:
        df = df[df["style"] == style]
    recs = views.records(df)
    for r in recs:
        r["upstream_ids"] = _parse_upstream(r.get("upstream_ids"))

    if is_replay and views.table_exists("v_chain_trend"):
        tdf = views.query(
            "SELECT chain_id, node_id, close, ret20, above_ma20_ratio, q_pb, q_amt_share "
            "FROM v_chain_trend WHERE trade_date = ?",
            [anchor],
        )
        tmap = {(str(x["chain_id"]), str(x["node_id"])): x for x in views.records(tdf)}
        for r in recs:
            r["trade_date"] = anchor
            tr = tmap.get((str(r["chain_id"]), str(r["node_id"])))
            if tr:
                r["close"] = tr.get("close")
                r["ret20"] = tr.get("ret20")
                r["above_ma20_ratio"] = tr.get("above_ma20_ratio")
                r["q_pb"] = tr.get("q_pb")
                r["q_amt_share"] = tr.get("q_amt_share")

    chains = [r for r in recs if r.get("is_chain")]
    nodes = [r for r in recs if not r.get("is_chain")]

    by_chain: dict[str, list[dict[str, Any]]] = {}
    for nd in nodes:
        by_chain.setdefault(str(nd["chain_id"]), []).append(nd)
    for ch in chains:
        c_nodes = by_chain.get(str(ch["chain_id"]), [])
        ch["node_count"] = len(c_nodes)
        ch["nodes_brief"] = [
            {
                "node_id": n["node_id"],
                "node_name": n["node_name"],
                "stage": n["stage"],
                "ret20": n.get("ret20"),
                "zone_label": n.get("zone_label"),
            }
            for n in c_nodes
        ]
    chains.sort(key=lambda r: -(r.get("ret20") if r.get("ret20") is not None else -999))

    strengthening = sorted(
        [n for n in nodes if (n.get("ret20") or 0) > 0 and (is_replay or n.get("cond_trend_turn"))],
        key=lambda r: -(r.get("ret20") or -999),
    )[:8]
    starting = sorted(
        [
            n for n in nodes
            if n.get("zone_label") == "右侧机会区"
            or (n.get("cond_trend_turn") and (n.get("q_amt_share") or 0) <= 0.70 and (n.get("risk_level") or 0) < 50)
        ],
        key=lambda r: (-(r.get("opportunity_readiness") or 0), -(r.get("ret5") or -999)),
    )[:8]
    deep_value = sorted(
        [n for n in nodes if (n.get("q_pb") is not None and n["q_pb"] <= 0.25) or (not is_replay and n.get("cond_val_low"))],
        key=lambda r: (r.get("q_pb") if r.get("q_pb") is not None else 999),
    )[:8]
    crowded = sorted(
        [n for n in nodes if (n.get("q_amt_share") is not None and n["q_amt_share"] >= 0.75) or (not is_replay and (n.get("flag_crowd_high") or (n.get("risk_level") or 0) >= 50))],
        key=lambda r: (-(r.get("q_amt_share") or -999), -(r.get("risk_level") or 0)),
    )[:8]
    transmission = sorted(
        [n for n in nodes if n.get("spread_vs_upstream") is not None and n["spread_vs_upstream"] <= -0.04],
        key=lambda r: r["spread_vs_upstream"],
    )[:8]

    rhythm_radar: dict[str, list[dict[str, Any]]] = {
        "capitulation_nodes": [],
        "left_trial_nodes": [],
        "overheat_nodes": [],
    }
    ec_map: dict[tuple[str, str], dict[str, Any]] = {}
    if is_replay and views.table_exists("v_empirical_chain_hist"):
        ec = views.records(views.query(
            "SELECT chain_id, node_id, composite_score, quintile, risk_gate, rhythm_code "
            "FROM v_empirical_chain_hist WHERE trade_date = ?",
            [anchor],
        ))
        for rec in ec:
            rc = str(rec.get("rhythm_code") or "NEUTRAL")
            rec["rhythm_label"] = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])["label"]
            ec_map[(str(rec["chain_id"]), str(rec["node_id"]))] = rec
    elif views.table_exists("v_empirical_chain"):
        ec = views.records(views.query(
            "SELECT chain_id, node_id, chain_name, node_name, is_chain, composite_score, quintile, "
            "risk_gate, rhythm_code, rhythm_label, empirical_rr_60d "
            "FROM v_empirical_chain WHERE trade_date = (SELECT max(trade_date) FROM v_empirical_chain)"
        ))
        ec_map = {(str(r["chain_id"]), str(r["node_id"])): r for r in ec}

    if ec_map:
        for n in nodes:
            er = ec_map.get((str(n["chain_id"]), str(n["node_id"])))
            if er:
                n["rhythm_code"] = er.get("rhythm_code")
                n["rhythm_label"] = er.get("rhythm_label")
                n["empirical_quintile"] = er.get("quintile")
                n["empirical_score"] = er.get("composite_score")
        rhythm_radar["capitulation_nodes"] = sorted(
            [n for n in nodes if n.get("rhythm_code") in ("GOLDEN_CAPITULATION", "CAPITULATION")],
            key=lambda x: (0 if x.get("rhythm_code") == "GOLDEN_CAPITULATION" else 1, -(x.get("empirical_score") or 0)),
        )[:10]
        rhythm_radar["left_trial_nodes"] = sorted(
            [n for n in nodes if n.get("rhythm_code") == "LEFT_TRIAL"],
            key=lambda x: -(x.get("empirical_score") or 0),
        )[:10]
        rhythm_radar["overheat_nodes"] = sorted(
            [n for n in nodes if n.get("rhythm_code") == "SHORT_OVERHEAT"],
            key=lambda x: -(x.get("ret20") or 0),
        )[:10]

    if is_replay and show_future:
        replay.attach_chain_future_returns(chains + nodes, anchor)

    from . import strategies

    ct_map = strategies.evaluate_chain_transmission(anchor, is_replay)
    transmission_radar: list[dict[str, Any]] = []
    for nd in nodes:
        sigs = ct_map.get((str(nd.get("chain_id") or ""), str(nd.get("node_id") or "")), [])
        if sigs:
            nd["strategy_signals"] = sigs
            transmission_radar.append({
                "chain_id": nd.get("chain_id"),
                "chain_name": nd.get("chain_name"),
                "node_id": nd.get("node_id"),
                "node_name": nd.get("node_name"),
                "signal": sigs[0],
            })

    mr_cur = _market_regime_map([anchor]).get(anchor) if is_replay else _latest_market_regime()
    m_state = replay.market_state_asof(anchor) if is_replay else _market_state()
    action_brief = replay.build_action_brief(anchor, is_replay, mr_cur)
    return _envelope({
        "anchor_date": anchor,
        "is_replay": is_replay,
        "show_future": bool(is_replay and show_future),
        "oos_label": dc.oos_label(anchor),
        "market_state": m_state,
        "market_regime": mr_cur,
        "action_brief": action_brief,
        "total_chains": len(chains),
        "total_nodes": len(nodes),
        "chains": chains,
        "rhythm_radar": rhythm_radar,
        "transmission_radar": transmission_radar,
        "highlights": {
            "strengthening": strengthening,
            "starting": starting,
            "deep_value": deep_value,
            "crowded": crowded,
            "transmission": transmission,
        },
    })


@router.get("/chains/{chain_id}")
def chain_detail(
    chain_id: str,
    days: int = Query(250, ge=30, le=1500),
    asof: str | None = Query(None, description="历史回放日期 YYYY-MM-DD"),
    show_future: bool = Query(False, description="回放模式下是否显示后续 60 日真实走势"),
) -> dict[str, Any]:
    """单条产业链地图：上游 → 中游 → 下游拓扑关系、各环节表现与传导差。"""
    from . import replay

    if not views.table_exists("v_chain_snapshot"):
        raise HTTPException(status_code=503, detail="产业链快照尚未生成")
    df = views.query(
        "SELECT * FROM v_chain_snapshot WHERE chain_id = ? "
        "AND trade_date = (SELECT max(trade_date) FROM v_chain_snapshot)",
        [chain_id],
    )
    if df.empty:
        raise HTTPException(status_code=404, detail=f"产业链 {chain_id} 不存在")
    recs = views.records(df)
    for r in recs:
        r["upstream_ids"] = _parse_upstream(r.get("upstream_ids"))

    chain_row = next((r for r in recs if r.get("is_chain")), recs[0])
    latest_anchor = str(chain_row["trade_date"])
    eff_date, _, is_replay = replay.resolve_asof(asof)
    anchor = eff_date if (is_replay and eff_date) else latest_anchor
    end_date = replay.future_end_date(anchor, 60) if (is_replay and show_future) else (anchor if is_replay else None)
    nodes = [r for r in recs if not r.get("is_chain")]
    node_name_map = {str(n["node_id"]): str(n["node_name"]) for n in nodes}
    edges: list[dict[str, str]] = []
    for n in nodes:
        for u in n["upstream_ids"]:
            if u in node_name_map:
                edges.append({
                    "from": u, "from_name": node_name_map[u],
                    "to": str(n["node_id"]), "to_name": str(n["node_name"]),
                })

    stages = [
        {"stage": "upstream", "label": "上游材料 / 设备", "nodes": [n for n in nodes if n["stage"] == "upstream"]},
        {"stage": "midstream", "label": "中游制造 / 模组", "nodes": [n for n in nodes if n["stage"] == "midstream"]},
        {"stage": "downstream", "label": "下游整机 / 应用", "nodes": [n for n in nodes if n["stage"] == "downstream"]},
    ]

    trend: list[dict[str, Any]] = []
    if views.table_exists("v_chain_trend"):
        if end_date:
            tdf = views.query(
                "SELECT trade_date, close, ma20, ma60, ret20, above_ma20_ratio, amt_share, q_pb, q_amt_share "
                "FROM v_chain_trend WHERE chain_id = ? AND node_id = '__chain__' AND trade_date <= ? "
                "ORDER BY trade_date DESC LIMIT ?",
                [chain_id, end_date, days],
            ).sort_values("trade_date")
        else:
            tdf = views.query(
                "SELECT trade_date, close, ma20, ma60, ret20, above_ma20_ratio, amt_share, q_pb, q_amt_share "
                "FROM v_chain_trend WHERE chain_id = ? AND node_id = '__chain__' "
                "ORDER BY trade_date DESC LIMIT ?",
                [chain_id, days],
            ).sort_values("trade_date")
        trend = views.records(tdf)

    empirical_chain: dict[str, Any] | None = None
    if views.table_exists("v_empirical_chain"):
        edf = views.query(
            "SELECT * FROM v_empirical_chain WHERE chain_id = ? "
            "AND trade_date = (SELECT max(trade_date) FROM v_empirical_chain)",
            [chain_id],
        )
        emp_by_node = {str(r["node_id"]): r for r in views.records(edf)}
        if "__chain__" in emp_by_node:
            empirical_chain = _format_empirical(emp_by_node["__chain__"], "chain")
        for n in nodes:
            er = emp_by_node.get(str(n["node_id"]))
            if er:
                n["empirical_score"] = er.get("composite_score")
                n["empirical_quintile"] = er.get("quintile")
                n["empirical_gate"] = er.get("risk_gate")
                n["empirical_rr_60d"] = er.get("empirical_rr_60d")
                n["win_rate_60d"] = er.get("win_rate_60d")

    empirical_history: list[dict[str, Any]] = []
    if views.table_exists("v_empirical_chain_hist"):
        if end_date:
            eh_df = views.query(
                "SELECT trade_date, valuation_odds, fundamental_accel, trend_structure, chain_resonance, "
                "composite_score, quintile, risk_gate, risk_flag_count, risk_mask, rhythm_code "
                "FROM v_empirical_chain_hist WHERE chain_id = ? AND node_id = '__chain__' AND trade_date <= ? "
                "ORDER BY trade_date DESC LIMIT ?",
                [chain_id, end_date, days],
            ).sort_values("trade_date")
        else:
            eh_df = views.query(
                "SELECT trade_date, valuation_odds, fundamental_accel, trend_structure, chain_resonance, "
                "composite_score, quintile, risk_gate, risk_flag_count, risk_mask, rhythm_code "
                "FROM v_empirical_chain_hist WHERE chain_id = ? AND node_id = '__chain__' "
                "ORDER BY trade_date DESC LIMIT ?",
                [chain_id, days],
            ).sort_values("trade_date")
        empirical_history = _enrich_empirical_history(views.records(eh_df), "chain")

    chain_local_map = {
        str(t.get("trade_date") or ""): {
            "above_ma20_ratio": t.get("above_ma20_ratio"),
            "pb_pct": (float(t["q_pb"]) * 100.0) if t.get("q_pb") is not None else None,
            "crowding_pct": (float(t["q_amt_share"]) * 100.0) if t.get("q_amt_share") is not None else None,
        }
        for t in trend
    }
    for row in empirical_history:
        td = str(row.get("trade_date") or "")
        row["local_temp"] = _build_local_temp(row, side="chain", local_row=chain_local_map.get(td) or {})

    if is_replay:
        matched = next((r for r in empirical_history if str(r.get("trade_date")) == anchor), None)
        if matched:
            empirical_chain = matched
    elif empirical_chain:
        td = str(empirical_chain.get("trade_date") or latest_anchor)
        loc = chain_local_map.get(td) or {
            "above_ma20_ratio": chain_row.get("above_ma20_ratio"),
            "pb_pct": (float(chain_row["q_pb"]) * 100.0) if chain_row.get("q_pb") is not None else None,
            "crowding_pct": (float(chain_row["q_amt_share"]) * 100.0) if chain_row.get("q_amt_share") is not None else None,
        }
        empirical_chain["local_temp"] = _build_local_temp(empirical_chain, side="chain", local_row=loc)

    return _envelope({
        "anchor_date": anchor,
        "replay_asof": anchor if is_replay else None,
        "is_replay": is_replay,
        "show_future": bool(is_replay and show_future),
        "oos_label": dc.oos_label(anchor),
        "chain": chain_row,
        "empirical": empirical_chain,
        "empirical_history": empirical_history,
        "stages": stages,
        "edges": edges,
        "trend": trend,
    })


@router.get("/chains/{chain_id}/nodes/{node_id}")
def chain_node_detail(
    chain_id: str,
    node_id: str,
    days: int = Query(250, ge=30, le=1500),
    asof: str | None = Query(None, description="历史回放日期 YYYY-MM-DD"),
    show_future: bool = Query(False, description="回放模式下是否显示后续 60 日真实走势"),
) -> dict[str, Any]:
    """细分环节详情：供需逻辑、5+4 机会风险灯牌、净值与广度趋势、核心受益股明细与上下游导航。"""
    from . import replay

    if not views.table_exists("v_chain_snapshot"):
        raise HTTPException(status_code=503, detail="产业链快照尚未生成")
    df = views.query(
        "SELECT * FROM v_chain_snapshot WHERE chain_id = ? "
        "AND trade_date = (SELECT max(trade_date) FROM v_chain_snapshot)",
        [chain_id],
    )
    if df.empty:
        raise HTTPException(status_code=404, detail=f"产业链 {chain_id} 不存在")
    recs = views.records(df)
    for r in recs:
        r["upstream_ids"] = _parse_upstream(r.get("upstream_ids"))

    node = next((r for r in recs if str(r.get("node_id")) == node_id), None)
    if node is None:
        raise HTTPException(status_code=404, detail=f"细分环节 {node_id} 不存在")
    latest_anchor = str(node["trade_date"])
    eff_date, _, is_replay = replay.resolve_asof(asof)
    anchor = eff_date if (is_replay and eff_date) else latest_anchor
    end_date = replay.future_end_date(anchor, 60) if (is_replay and show_future) else (anchor if is_replay else None)

    all_nodes = [r for r in recs if not r.get("is_chain")]
    up_set = set(node["upstream_ids"])
    upstream_nodes = [
        {"node_id": n["node_id"], "node_name": n["node_name"], "ret20": n.get("ret20"), "zone_label": n.get("zone_label")}
        for n in all_nodes if str(n["node_id"]) in up_set
    ]
    downstream_nodes = [
        {"node_id": n["node_id"], "node_name": n["node_name"], "ret20": n.get("ret20"), "zone_label": n.get("zone_label")}
        for n in all_nodes if node_id in n["upstream_ids"]
    ]

    trend: list[dict[str, Any]] = []
    if views.table_exists("v_chain_trend"):
        if end_date:
            tdf = views.query(
                "SELECT trade_date, close, ma20, ma60, ret20, above_ma20_ratio, amt_share, q_pb, q_amt_share "
                "FROM v_chain_trend WHERE chain_id = ? AND node_id = ? AND trade_date <= ? "
                "ORDER BY trade_date DESC LIMIT ?",
                [chain_id, node_id, end_date, days],
            ).sort_values("trade_date")
        else:
            tdf = views.query(
                "SELECT trade_date, close, ma20, ma60, ret20, above_ma20_ratio, amt_share, q_pb, q_amt_share "
                "FROM v_chain_trend WHERE chain_id = ? AND node_id = ? "
                "ORDER BY trade_date DESC LIMIT ?",
                [chain_id, node_id, days],
            ).sort_values("trade_date")
        trend = views.records(tdf)

    stocks: list[dict[str, Any]] = []
    if views.table_exists("v_chain_stocks"):
        sdf = views.query(
            "SELECT * FROM v_chain_stocks WHERE chain_id = ? AND node_id = ? "
            "AND trade_date = (SELECT max(trade_date) FROM v_chain_stocks) "
            "ORDER BY ret20 DESC NULLS LAST",
            [chain_id, node_id],
        )
        stocks = views.records(sdf)
        if stocks and views.table_exists("v_empirical_stock"):
            scodes = [str(s["ts_code"]) for s in stocks if s.get("ts_code")]
            if scodes:
                ph = ",".join("?" for _ in scodes)
                edf = views.query(
                    f"SELECT ts_code, composite_score, quintile, quintile_label, risk_gate, "
                    f"rhythm_code, rhythm_label, win_rate_60d, empirical_rr_60d FROM v_empirical_stock "
                    f"WHERE ts_code IN ({ph}) AND trade_date = (SELECT max(trade_date) FROM v_empirical_stock)",
                    scodes,
                )
                emp_map = {str(r["ts_code"]): r for r in views.records(edf)}
                for s in stocks:
                    er = emp_map.get(str(s.get("ts_code") or ""))
                    if er:
                        s["empirical_score"] = er.get("composite_score")
                        s["empirical_quintile"] = er.get("quintile")
                        s["empirical_gate"] = er.get("risk_gate")
                        s["empirical_rr_60d"] = er.get("empirical_rr_60d")
                        s["win_rate_60d"] = er.get("win_rate_60d")
                        s["rhythm_code"] = er.get("rhythm_code")
                        s["rhythm_label"] = er.get("rhythm_label")

    announcements: list[dict[str, Any]] = []
    if stocks and views.table_exists("v_company_ann"):
        codes = [str(s["ts_code"]) for s in stocks if s.get("ts_code")]
        if codes:
            placeholders = ",".join("?" for _ in codes)
            adf = views.query(
                f"SELECT ts_code, ann_date, title, category, is_risk, pdf_url "
                f"FROM v_company_ann WHERE ts_code IN ({placeholders}) "
                f"ORDER BY ann_date DESC LIMIT 20",
                codes,
            )
            name_map = {str(s["ts_code"]): str(s.get("name", "")) for s in stocks}
            announcements = views.records(adf)
            for a in announcements:
                a["name"] = name_map.get(str(a["ts_code"]), "")

    empirical_node: dict[str, Any] | None = None
    if views.table_exists("v_empirical_chain"):
        edf = views.query(
            "SELECT * FROM v_empirical_chain WHERE chain_id = ? AND node_id = ? "
            "AND trade_date = (SELECT max(trade_date) FROM v_empirical_chain) LIMIT 1",
            [chain_id, node_id],
        )
        if not edf.empty:
            empirical_node = _format_empirical(views.records(edf)[0], "chain")

    empirical_history: list[dict[str, Any]] = []
    if views.table_exists("v_empirical_chain_hist"):
        if end_date:
            eh_df = views.query(
                "SELECT trade_date, valuation_odds, fundamental_accel, trend_structure, chain_resonance, "
                "composite_score, quintile, risk_gate, risk_flag_count, risk_mask, rhythm_code "
                "FROM v_empirical_chain_hist WHERE chain_id = ? AND node_id = ? AND trade_date <= ? "
                "ORDER BY trade_date DESC LIMIT ?",
                [chain_id, node_id, end_date, days],
            ).sort_values("trade_date")
        else:
            eh_df = views.query(
                "SELECT trade_date, valuation_odds, fundamental_accel, trend_structure, chain_resonance, "
                "composite_score, quintile, risk_gate, risk_flag_count, risk_mask, rhythm_code "
                "FROM v_empirical_chain_hist WHERE chain_id = ? AND node_id = ? "
                "ORDER BY trade_date DESC LIMIT ?",
                [chain_id, node_id, days],
            ).sort_values("trade_date")
        empirical_history = _enrich_empirical_history(views.records(eh_df), "chain")

    node_local_map = {
        str(t.get("trade_date") or ""): {
            "above_ma20_ratio": t.get("above_ma20_ratio"),
            "pb_pct": (float(t["q_pb"]) * 100.0) if t.get("q_pb") is not None else None,
            "crowding_pct": (float(t["q_amt_share"]) * 100.0) if t.get("q_amt_share") is not None else None,
        }
        for t in trend
    }
    for row in empirical_history:
        td = str(row.get("trade_date") or "")
        row["local_temp"] = _build_local_temp(row, side="chain", local_row=node_local_map.get(td) or {})

    if is_replay:
        matched = next((r for r in empirical_history if str(r.get("trade_date")) == anchor), None)
        if matched:
            empirical_node = matched
    elif empirical_node:
        td = str(empirical_node.get("trade_date") or latest_anchor)
        loc = node_local_map.get(td) or {
            "above_ma20_ratio": node.get("above_ma20_ratio"),
            "pb_pct": (float(node["q_pb"]) * 100.0) if node.get("q_pb") is not None else None,
            "crowding_pct": (float(node["q_amt_share"]) * 100.0) if node.get("q_amt_share") is not None else None,
        }
        empirical_node["local_temp"] = _build_local_temp(empirical_node, side="chain", local_row=loc)

    if empirical_node:
        from . import strategies

        empirical_node["strategy_signals"] = strategies.evaluate_chain_transmission(
            anchor, is_replay,
        ).get((chain_id, node_id), [])

    # 基于环节日频趋势实时还原历史 5+4 机会与风险判定，实现点击历史任意日期同步回看
    cockpit_history = _build_chain_node_cockpit_history(trend, latest_node=node)

    return _envelope({
        "anchor_date": anchor,
        "replay_asof": anchor if is_replay else None,
        "is_replay": is_replay,
        "show_future": bool(is_replay and show_future),
        "oos_label": dc.oos_label(anchor),
        "node": node,
        "empirical": empirical_node,
        "empirical_history": empirical_history,
        "cockpit_history": cockpit_history,
        "upstream_nodes": upstream_nodes,
        "downstream_nodes": downstream_nodes,
        "trend": trend,
        "stocks": stocks,
        "announcements": announcements,
    })


# ---------------------------------------------------------------- 7 年实证 4 维赔率
def _load_empirical_meta() -> dict[str, Any]:
    path = layer_dir("research") / "p8_empirical_meta.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


_QUINTILE_LABELS = {
    5: "Q5 高赔率优势区",
    4: "Q4 偏优区",
    3: "Q3 中性观察区",
    2: "Q2 偏弱区",
    1: "Q1 低赔率/过热区",
}


_RISK_MASK_SPEC: dict[str, list[tuple[int, str, str, str]]] = {
    "board": [
        (1, "high", "换手率极端拥挤", "当日板块换手率处于近 3 年 ≥90% 分位"),
        (2, "high", "成交额占比过热", "当日全市场成交额占比处于近 3 年 ≥90% 分位"),
        (4, "medium", "估值处于历史高位", "当日板块 PB 中位数处于近 3 年 ≥85% 分位"),
        (8, "high", "基本面失速", "当日披露口径下营收同比为负且扣非净利同比 <-10%"),
        (16, "medium", "跌破MA60中期走弱", "当日收盘低于 MA60 且站上 MA20 占比 <35%"),
        (32, "high", "短期急涨高乖离", "当日近 5 日涨幅 ≥8% 或偏离 MA20 ≥6%（7年实证5日大跌踩雷率 14.9%，禁追阳线）"),
    ],
    "chain": [
        (1, "high", "换手率极端拥挤", "当日环节换手率中位数处于近 3 年 ≥88% 分位"),
        (2, "high", "短期急涨过热", "当日近 20 个交易日等权涨幅 ≥22%，追高赔率显著衰减"),
        (4, "medium", "估值处于3年高位", "当日环节 PB 中位数处于近 3 年 ≥85% 分位"),
        (8, "high", "环节基本面承压", "当日环节营收扣非双降或亏损股占比 ≥45%"),
        (16, "medium", "跌破MA60中期走弱", "当日环节指数低于 MA60 且站上 MA20 广度 <35%"),
        (32, "high", "短期急涨高乖离", "当日近 5 日涨幅 ≥8% 或偏离 MA20 ≥6%（切勿追阳线，等回踩 MA20）"),
    ],
    "stock": [
        (1, "high", "财务承压/亏损", "当日 TTM 净利润为负或资产负债率 >70%"),
        (2, "high", "追涨反转过热", "当日近 20 日涨幅 ≥25%，短期获利盘丰厚、反杀风险高"),
        (4, "high", "换手率极端拥挤", "当日换手率处于自身历史 ≥92% 分位，筹码过热"),
        (8, "medium", "估值处于历史高位", "当日 PB 处于自身历史 ≥88% 分位，安全边际薄"),
        (16, "medium", "跌破MA60中期走弱", "当日收盘低于 60 日均线"),
        (32, "high", "短期急涨高乖离", "当日近 5 日涨幅 ≥10% 或偏离 MA20 ≥8%（7年实证5日大跌踩雷率 19.1%，等回踩）"),
    ],
}


def _decode_risk_mask(mask: Any, side: str) -> list[dict[str, str]]:
    if mask is None:
        return []
    try:
        m = int(mask)
    except (TypeError, ValueError):
        return []
    if m <= 0:
        return []
    flags: list[dict[str, str]] = []
    for bit, level, tag, detail in _RISK_MASK_SPEC.get(side, []):
        if m & bit:
            flags.append({"level": level, "tag": tag, "detail": detail})
    return flags


def _build_chain_node_cockpit_history(
    trend: list[dict[str, Any]],
    *,
    latest_node: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """复用驾驶舱同一套 5+4 规则，基于环节历史日频序列实时还原每日 5+4 状态。"""
    if not trend:
        return []
    from .cockpit import THRESHOLDS, evaluate, humanize

    df = pd.DataFrame(trend)
    for c in ("close", "ma20", "ma60", "ret20", "above_ma20_ratio", "amt_share", "q_pb", "q_amt_share"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        else:
            df[c] = float("nan")

    df["ma20_5ago"] = df["ma20"].shift(5)
    df["close_20max"] = df["close"].rolling(20, min_periods=5).max()
    df["above_ma20_chg10"] = df["above_ma20_ratio"].diff(10)
    df["breadth_dd20"] = df["above_ma20_ratio"].rolling(20, min_periods=5).max() - df["above_ma20_ratio"]
    df["ma60_dev"] = df["close"] / df["ma60"].replace(0, float("nan")) - 1.0
    df["ret20_pct"] = df["ret20"].expanding(min_periods=20).rank(pct=True)
    df["ma60_dev_pct"] = df["ma60_dev"].expanding(min_periods=20).rank(pct=True)

    latest_date = str(latest_node.get("trade_date") or "") if latest_node else ""
    out: list[dict[str, Any]] = []
    for _, r in df.iterrows():
        td = str(r["trade_date"])
        if latest_node and td == latest_date:
            out.append({
                "trade_date": td,
                "zone_label": latest_node.get("zone_label"),
                "zone_subtitle": latest_node.get("zone_subtitle"),
                "opportunity_readiness": latest_node.get("opportunity_readiness", 0.0),
                "risk_level": latest_node.get("risk_level", 0.0),
                "cond_val_low": bool(latest_node.get("cond_val_low")),
                "cond_crowd_low": bool(latest_node.get("cond_crowd_low")),
                "cond_trend_turn": bool(latest_node.get("cond_trend_turn")),
                "cond_breadth_up": bool(latest_node.get("cond_breadth_up")),
                "cond_flow_ok": bool(latest_node.get("cond_flow_ok")),
                "flag_crowd_high": bool(latest_node.get("flag_crowd_high")),
                "flag_accel_high": bool(latest_node.get("flag_accel_high")),
                "flag_breadth_div": bool(latest_node.get("flag_breadth_div")),
                "flag_leader_drop": bool(latest_node.get("flag_leader_drop")),
                "met_conditions": latest_node.get("met_conditions", ""),
                "missing_conditions": latest_node.get("missing_conditions", ""),
                "wait_for_trigger": latest_node.get("wait_for_trigger", ""),
            })
            continue
        close_v = r["close"]
        ma20_v = r["ma20"]
        ma20_5 = r["ma20_5ago"]
        c20max = r["close_20max"]
        row_in = {
            "q_pb": None if pd.isna(r["q_pb"]) else float(r["q_pb"]),
            "q_ep": None,
            "q_dv": None,
            "q_amt_share": None if pd.isna(r["q_amt_share"]) else float(r["q_amt_share"]),
            "q_turn": None if pd.isna(r["q_amt_share"]) else float(r["q_amt_share"]),
            "q_mf": None,
            "close_over_ma20": bool(pd.notna(close_v) and pd.notna(ma20_v) and close_v > ma20_v),
            "ma20_rising": bool(pd.notna(ma20_v) and pd.notna(ma20_5) and ma20_v > ma20_5),
            "above_ma20_ratio": None if pd.isna(r["above_ma20_ratio"]) else float(r["above_ma20_ratio"]),
            "above_ma20_chg10": None if pd.isna(r["above_ma20_chg10"]) else float(r["above_ma20_chg10"]),
            "breadth_dd20": None if pd.isna(r["breadth_dd20"]) else float(r["breadth_dd20"]),
            "ret20_pct": None if pd.isna(r["ret20_pct"]) else float(r["ret20_pct"]),
            "ma60_dev_pct": None if pd.isna(r["ma60_dev_pct"]) else float(r["ma60_dev_pct"]),
            "near_20d_high": bool(pd.notna(close_v) and pd.notna(c20max) and close_v >= c20max * (1.0 - THRESHOLDS["near_high_gap"])),
            "leader_dd_max": None,
        }
        ev = evaluate(row_in)
        txt = humanize(row_in, ev)
        out.append({"trade_date": td, **ev, **txt})
    return out


def _clean_regime_row(r: dict[str, Any] | None) -> dict[str, Any] | None:
    if not r:
        return None
    return {k: v for k, v in r.items() if k not in ("year", "fetched_at")}


def _latest_market_regime() -> dict[str, Any] | None:
    if not views.table_exists("v_market_regime"):
        return None
    df = views.query(
        "SELECT * FROM v_market_regime "
        "WHERE trade_date = (SELECT max(trade_date) FROM v_market_regime) LIMIT 1"
    )
    if df.empty:
        return None
    return _clean_regime_row(views.records(df)[0])


def _market_regime_map(dates: list[str]) -> dict[str, dict[str, Any]]:
    uniq = sorted({str(d) for d in dates if d})
    if not uniq or not views.table_exists("v_market_regime"):
        return {}
    ph = ",".join("?" for _ in uniq)
    df = views.query(f"SELECT * FROM v_market_regime WHERE trade_date IN ({ph})", uniq)
    return {str(r["trade_date"]): _clean_regime_row(r) for r in views.records(df) if r.get("trade_date")}


def _build_local_temp(
    item: dict[str, Any],
    *,
    side: str,
    local_row: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """结合「实体自身/所属板块水温」与「当日全市场宏观水温」生成紧凑的自身水温与共振策略提示。"""
    from ..research.empirical import RHYTHM_META

    loc = local_row or {}
    mr = item.get("market_regime") or {}
    rc = str(item.get("rhythm_code") or "NEUTRAL")
    is_cap = rc in ("GOLDEN_CAPITULATION", "CAPITULATION")
    panic = mr.get("panic_ratio")
    overheat = mr.get("overheat_ratio")
    pb_mkt = mr.get("pb_pct750")
    vol_mkt = mr.get("amt_pct250")
    mkt_code = str(mr.get("mkt_regime_code") or "")
    mkt_label = str(mr.get("mkt_regime_label") or "")

    metrics: list[dict[str, str]] = []
    scope_label = ""
    temp_label = "中性"
    temp_tone = "normal"
    res_badge = ""
    res_tone = "normal"
    hint_parts: list[str] = []

    if side in ("board", "chain"):
        title = "本板块自身水温" if side == "board" else "本产业链/环节自身水温"
        ma20_r = loc.get("above_ma20_ratio")
        pb_p = loc.get("pb_pct")
        cr_p = loc.get("crowding_pct")
        up_r = loc.get("up_ratio")
        if ma20_r is not None:
            metrics.append({"label": "站上MA20广度", "value": f"{float(ma20_r)*100:.1f}%"})
            if float(ma20_r) <= 0.20:
                temp_label, temp_tone = "自身极寒(广度≤20%)", "left"
            elif float(ma20_r) <= 0.40:
                temp_label, temp_tone = "自身偏冷(20%~40%)", "trend"
            elif float(ma20_r) >= 0.70:
                temp_label, temp_tone = "自身偏热(广度≥70%)", "risk"
            else:
                temp_label, temp_tone = "自身中性(40%~70%)", "normal"
        if up_r is not None and side == "board":
            metrics.append({"label": "当日上涨占比", "value": f"{float(up_r)*100:.0f}%"})
        if pb_p is not None:
            metrics.append({"label": "自身PB分位", "value": f"{float(pb_p):.0f}%"})
        if cr_p is not None:
            metrics.append({"label": "自身拥挤分位", "value": f"{float(cr_p):.0f}%"})

        if is_cap:
            if panic is not None and float(panic) < 0.30 and ma20_r is not None and float(ma20_r) <= 0.20:
                res_badge, res_tone = "★ 暖市高低切换冰点（7.5年T+20胜率79.3%）", "left"
                hint_parts.append("大盘水温高而本板块跌透，属于高胜率高低切换补涨窗口")
            elif pb_mkt is not None and float(pb_mkt) <= 0.25 and panic is not None and float(panic) >= 0.65:
                res_badge, res_tone = "★ 全A低估共振冰点（T+20胜率91.6%）", "left"
                hint_parts.append("全A低估与系统性恐慌双重共振，重手左侧抄底窗口")
            elif panic is not None and float(panic) >= 0.65:
                res_badge, res_tone = "★ 系统性恐慌共振冰点（T+20胜率77.0%）", "left"
                hint_parts.append("全市场系统性恐慌出清，冰点反抽胜率显著高于常态期")
            else:
                res_badge, res_tone = "⚠ 常态区局部冰点（30%~65%谨慎轻仓）", "edge"
                hint_parts.append("大盘处于常态震荡中间地带，冰点胜率偏低，建议分批轻仓")
        elif rc == "SHORT_OVERHEAT":
            if pb_mkt is not None and float(pb_mkt) <= 0.25:
                res_badge, res_tone = "底部低估区急涨（注意节奏·未必见顶）", "edge"
                hint_parts.append("全A处于低估区间，急涨多为估值修复，但不宜追高、等回踩")
            else:
                res_badge, res_tone = "⚠ 过热防追高红牌（5日踩雷率15%+）", "risk"
                hint_parts.append("短期乖离过大且非全A底部低估区，严禁追阳线")
        elif rc == "RIGHT_SWEET":
            if mkt_code == "BEAR" and vol_mkt is not None and float(vol_mkt) <= 0.25:
                res_badge, res_tone = "⚠ 地量空头右侧降权（历史胜率45.6%）", "edge"
                hint_parts.append("大盘处于空头极度地量，右侧突破延续性弱，宜控仓等放量")
            elif mkt_code == "RANGE":
                res_badge, res_tone = "★ 震荡市右侧甜蜜期（T+20胜率59.4%）", "right"
                hint_parts.append("震荡过渡市温和右侧胜率高且回撤可控，适合逢阴线低吸")
            else:
                res_badge, res_tone = "右侧温和运行", "right"
                hint_parts.append("自身筹码未过热，可按均线趋势持有或回踩低吸")
        else:
            res_badge = str(mr.get("capitulation_grade") or "结合大盘观察")
            res_tone = str(mr.get("strategy_tone") or "normal")
            if mr.get("strategy_hint"):
                hint_parts.append(str(mr["strategy_hint"]))
    else:
        title = "所属板块自身水温"
        bname = str(loc.get("board_name") or "")
        brc = str(loc.get("board_rhythm_code") or "")
        brm = RHYTHM_META.get(brc, {})
        blabel = str(brm.get("label") or loc.get("board_rhythm_label") or "未知")
        btone = str(brm.get("tone") or "normal")
        bma20 = loc.get("board_above_ma20_ratio")
        scope_label = bname
        temp_label = blabel
        temp_tone = btone
        if bname:
            metrics.append({"label": "所属板块", "value": bname})
        if blabel and blabel != "未知":
            metrics.append({"label": "板块当日节奏", "value": blabel})
        if bma20 is not None:
            metrics.append({"label": "板块MA20广度", "value": f"{float(bma20)*100:.1f}%"})

        if is_cap:
            if panic is not None and float(panic) < 0.30 and brc in ("RIGHT_SWEET", "SHORT_OVERHEAT"):
                res_badge, res_tone = "⚠ 强板块孤立暴跌·防个股雷（T+20胜率仅43.3%）", "risk"
                hint_parts.append("大盘偏暖且所属板块强势，唯独该股跌至冰点，高概率为基本面/资金单边抛弃，切忌盲目抄底")
            elif panic is not None and float(panic) < 0.30 and brc in ("BEAR_WEAK", "CAPITULATION", "GOLDEN_CAPITULATION"):
                res_badge, res_tone = "★ 板块同冷·暖市高低切换（T+5胜率77.8%）", "left"
                hint_parts.append("大盘偏暖而整个所属板块同步跌透，属于高胜率行业轮动补涨窗口")
            elif panic is not None and float(panic) >= 0.65:
                res_badge, res_tone = "★ 系统性恐慌共振冰点（T+20胜率61%+）", "left"
                hint_parts.append("全市场系统性恐慌出清，个股冰点具备集体修复基础")
            elif brc in ("RIGHT_SWEET", "SHORT_OVERHEAT"):
                res_badge, res_tone = "⚠ 板块强于个股·谨防补跌/基本面掉队", "edge"
                hint_parts.append("所属板块节奏强于该股，抄底前务必核查业绩与公告风险")
            else:
                res_badge, res_tone = "常态区板块同冷冰点（分批试错）", "trend"
                hint_parts.append("所属板块同步回调，结合大盘常态震荡水位建议分 2 批轻仓试错")
        elif rc == "SHORT_OVERHEAT":
            res_badge, res_tone = "⚠ 个股急涨乖离·严禁追高", "risk"
            hint_parts.append("短期乖离偏大，A股个股短期动量易反转，等回踩再看")
        elif rc == "RIGHT_SWEET":
            if mkt_code == "BEAR" and vol_mkt is not None and float(vol_mkt) <= 0.25:
                res_badge, res_tone = "⚠ 地量空头右侧降权", "edge"
                hint_parts.append("全市场处于极度地量空头环境，个股右侧突破易假突破，宜控仓")
            else:
                res_badge, res_tone = "右侧温和运行", "right"
                hint_parts.append("趋势温和未过热，结合所属板块节奏与基本面跟踪")
        else:
            res_badge = f"大盘背景：{mkt_label}" if mkt_label else "常态观察"
            res_tone = str(mr.get("strategy_tone") or "normal")
            if mr.get("strategy_hint"):
                hint_parts.append(str(mr["strategy_hint"]))

    # 附上一句简短宏观背景锚，不占版面但透明呈现参与计算的宏观因子
    macro_brief: list[str] = []
    if mkt_label:
        macro_brief.append(mkt_label)
    if vol_mkt is not None:
        macro_brief.append(f"成交额{float(vol_mkt)*100:.0f}%分位")
    if pb_mkt is not None:
        macro_brief.append(f"全A PB {float(pb_mkt)*100:.0f}%分位")
    if panic is not None:
        macro_brief.append(f"恐慌{float(panic)*100:.0f}%")
    if overheat is not None and float(overheat) >= 0.25:
        macro_brief.append(f"过热{float(overheat)*100:.0f}%")
    ctx_str = f"（当日宏观锚：{' · '.join(macro_brief)}）" if macro_brief else ""

    return {
        "title": title,
        "scope_label": scope_label,
        "temp_label": temp_label,
        "temp_tone": temp_tone,
        "metrics": metrics,
        "resonance_badge": res_badge,
        "resonance_tone": res_tone,
        "hint": "".join(hint_parts) + ctx_str,
    }


def _enrich_empirical_history(rows: list[dict[str, Any]], side: str) -> list[dict[str, Any]]:
    if not rows:
        return []
    from ..research.empirical import RHYTHM_META

    meta = _load_empirical_meta().get(side) or {}
    weights = meta.get("weights") or {}
    date_range = meta.get("date_range") or []
    regime = meta.get("regime_lookup") or {}
    rstats_map = meta.get("rhythm_stats") or {}
    mr_map = _market_regime_map([str(r.get("trade_date") or "") for r in rows])
    out: list[dict[str, Any]] = []
    for r in rows:
        q = int(r.get("quintile") or 3)
        gate = str(r.get("risk_gate") or "CAUTION")
        grp = "PASS" if gate == "PASS" else "WARN"
        odds = regime.get(f"{q}:{grp}") or {}
        flags = _decode_risk_mask(r.get("risk_mask"), side)
        rc = str(r.get("rhythm_code") or "NEUTRAL")
        rm = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])
        clean = {k: v for k, v in r.items() if k != "risk_mask"}
        td = str(r.get("trade_date") or "")
        out.append({
            **clean,
            "quintile": q,
            "quintile_label": _QUINTILE_LABELS.get(q, f"Q{q}"),
            "risk_gate": gate,
            "risk_flags": flags,
            "rhythm_code": rc,
            "rhythm_label": rm["label"],
            "rhythm_tone": rm["tone"],
            "rhythm_hint": rm["hint"],
            "rhythm_stats": rstats_map.get(rc),
            "market_regime": mr_map.get(td),
            "weights": weights,
            "date_range": date_range,
            **odds,
        })
    return out


def _format_empirical(row: dict[str, Any], side: str) -> dict[str, Any]:
    from ..research.empirical import RHYTHM_META

    meta = _load_empirical_meta().get(side) or {}
    out = {k: v for k, v in row.items() if not k.endswith("_json") and k not in ("year", "fetched_at", "source")}
    out["risk_flags"] = _parse_json_list(row.get("risk_flags_json"))
    out["weights"] = meta.get("weights") or {}
    out["date_range"] = meta.get("date_range") or []
    rc = str(row.get("rhythm_code") or "NEUTRAL")
    rm = RHYTHM_META.get(rc, RHYTHM_META["NEUTRAL"])
    out["rhythm_code"] = rc
    out["rhythm_label"] = rm["label"]
    out["rhythm_tone"] = rm["tone"]
    out["rhythm_hint"] = rm["hint"]
    out["rhythm_stats"] = (meta.get("rhythm_stats") or {}).get(rc)
    td = str(row.get("trade_date") or "")
    out["market_regime"] = _market_regime_map([td]).get(td) if td else _latest_market_regime()
    return out


@router.get("/empirical/report")
def empirical_report() -> dict[str, Any]:
    """返回板块与个股 7 年 Walk-Forward IC/IR 检验报告、收缩权重与 Q1..Q5 单调性分布。"""
    meta = _load_empirical_meta()
    if not meta:
        raise HTTPException(status_code=503, detail="实证检验报告尚未生成")
    return _envelope({"report": meta})


# ---------------------------------------------------------------- 公司深度研究
def _parse_json_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    try:
        val = json.loads(str(raw))
        return val if isinstance(val, list) else []
    except Exception:  # noqa: BLE001
        return []


@router.get("/companies/{ts_code}")
def company_detail(
    ts_code: str,
    days: int = Query(250, ge=30, le=1500),
    asof: str | None = Query(None, description="历史回放日期 YYYY-MM-DD"),
    show_future: bool = Query(False, description="回放模式下是否显示后续 60 日真实走势"),
) -> dict[str, Any]:
    """公司深度研究页：产业链位置、主营营收构成、近 8 期财务、技术走势、反方证据与巨潮公告，支持近 5 年历史回放。"""
    from . import replay

    code = ts_code.strip().upper()
    eff_date, _, is_replay = replay.resolve_asof(asof)
    end_date = replay.future_end_date(eff_date, 60) if (is_replay and eff_date and show_future) else (eff_date if is_replay else None)
    profile: dict[str, Any] | None = None
    in_chain_pool = False

    if views.table_exists("v_company_profile"):
        df = views.query(
            "SELECT * FROM v_company_profile WHERE ts_code = ? "
            "AND trade_date = (SELECT max(trade_date) FROM v_company_profile) LIMIT 1",
            [code],
        )
        if not df.empty:
            profile = views.records(df)[0]
            in_chain_pool = True

    if profile is None:
        # 优雅降级：非产业链核心池的个股从 v_stock_rank 取基础展示信息
        if views.table_exists("v_stock_rank"):
            sr = views.query(
                "SELECT * FROM v_stock_rank WHERE ts_code = ? "
                "AND trade_date = (SELECT max(trade_date) FROM v_stock_rank) LIMIT 1",
                [code],
            )
            if not sr.empty:
                r = views.records(sr)[0]
                profile = {
                    "trade_date": r.get("trade_date"),
                    "ts_code": code,
                    "name": r.get("name") or code,
                    "industry": "",
                    "list_date": "",
                    "close": r.get("v_close_fwd"),
                    "ret5": None,
                    "ret20": r.get("ret20"),
                    "ret60": None,
                    "drawdown60": r.get("dd20"),
                    "above_ma20": None,
                    "pb": None,
                    "pe_ttm": None,
                    "dv_ttm": None,
                    "circ_mv": r.get("circ_mv"),
                    "amt20": r.get("amt20"),
                    "pb_pct_3y": r.get("pb_pct"),
                    "pe_pct_3y": None,
                    "role_tags": r.get("role_tags") or "",
                    "risk_tags": r.get("risk_tags") or "",
                    "mainbz_date": "",
                    "mainbz_json": "[]",
                    "fin_json": "[]",
                    "chain_positions_json": "[]",
                    "counter_evidence_json": "[]",
                    "ann_count": 0,
                    "risk_ann_count": 0,
                }
    if profile is None:
        raise HTTPException(status_code=404, detail=f"未找到公司 {code}")

    trend: list[dict[str, Any]] = []
    if views.table_exists("v_company_trend"):
        if end_date:
            tdf = views.query(
                "SELECT trade_date, close_fwd AS close, ma20, ma60, amount "
                "FROM v_company_trend WHERE ts_code = ? AND trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
                [code, end_date, days],
            ).sort_values("trade_date")
        else:
            tdf = views.query(
                "SELECT trade_date, close_fwd AS close, ma20, ma60, amount "
                "FROM v_company_trend WHERE ts_code = ? ORDER BY trade_date DESC LIMIT ?",
                [code, days],
            ).sort_values("trade_date")
        trend = views.records(tdf)

    announcements: list[dict[str, Any]] = []
    if views.table_exists("v_company_ann"):
        adf = views.query(
            "SELECT ts_code, ann_date, title, category, is_risk, pdf_url "
            "FROM v_company_ann WHERE ts_code = ? ORDER BY ann_date DESC LIMIT 25",
            [code],
        )
        announcements = views.records(adf)

    empirical_row: dict[str, Any] | None = None
    if views.table_exists("v_empirical_stock"):
        edf = views.query(
            "SELECT * FROM v_empirical_stock WHERE ts_code = ? "
            "AND trade_date = (SELECT max(trade_date) FROM v_empirical_stock) LIMIT 1",
            [code],
        )
        if not edf.empty:
            empirical_row = _format_empirical(views.records(edf)[0], "stock")

    empirical_history: list[dict[str, Any]] = []
    if views.table_exists("v_empirical_stock_hist"):
        if end_date:
            eh_df = views.query(
                "SELECT trade_date, valuation_odds, fundamental_accel, trend_structure, chain_resonance, "
                "composite_score, quintile, risk_gate, risk_flag_count, risk_mask, rhythm_code "
                "FROM v_empirical_stock_hist WHERE ts_code = ? AND trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
                [code, end_date, days],
            ).sort_values("trade_date")
        else:
            eh_df = views.query(
                "SELECT trade_date, valuation_odds, fundamental_accel, trend_structure, chain_resonance, "
                "composite_score, quintile, risk_gate, risk_flag_count, risk_mask, rhythm_code "
                "FROM v_empirical_stock_hist WHERE ts_code = ? ORDER BY trade_date DESC LIMIT ?",
                [code, days],
            ).sort_values("trade_date")
        empirical_history = _enrich_empirical_history(views.records(eh_df), "stock")

    # 查该股所属申万板块及其逐日节奏与内部广度，用于「所属板块自身水温 + 共振/防雷提示」（支持历史点击同步切换）
    stock_board_id = ""
    stock_board_name = str(profile.get("industry") or "")
    if views.table_exists("v_stock_rank"):
        bm_df = views.query(
            "SELECT board_id FROM v_stock_rank WHERE ts_code = ? "
            "AND board_id LIKE 'sw:%' "
            "AND trade_date = (SELECT max(trade_date) FROM v_stock_rank) "
            "ORDER BY board_id DESC LIMIT 1",
            [code],
        )
        if not bm_df.empty:
            stock_board_id = str(bm_df["board_id"].iloc[0] or "")
            if stock_board_id and views.table_exists("v_board_rank"):
                bn_df = views.query(
                    "SELECT board_name FROM v_board_rank WHERE board_id = ? "
                    "AND trade_date = (SELECT max(trade_date) FROM v_board_rank) LIMIT 1",
                    [stock_board_id],
                )
                if not bn_df.empty:
                    stock_board_name = str(bn_df["board_name"].iloc[0] or stock_board_name)

    board_rhythm_by_date: dict[str, str] = {}
    board_breadth_by_date: dict[str, float] = {}
    if stock_board_id:
        all_dates = sorted({
            str(x.get("trade_date") or "")
            for x in ([empirical_row] if empirical_row else []) + empirical_history
            if x.get("trade_date")
        })
        if all_dates:
            dph = ",".join("?" for _ in all_dates)
            if views.table_exists("v_empirical_board_hist"):
                br_df = views.query(
                    f"SELECT trade_date, rhythm_code FROM v_empirical_board_hist "
                    f"WHERE board_id = ? AND trade_date IN ({dph})",
                    [stock_board_id, *all_dates],
                )
                board_rhythm_by_date = {
                    str(r["trade_date"]): str(r.get("rhythm_code") or "")
                    for r in views.records(br_df)
                }
            if views.table_exists("v_board_breadth"):
                bb_df = views.query(
                    f"SELECT trade_date, above_ma20_ratio FROM v_board_breadth "
                    f"WHERE board_id = ? AND trade_date IN ({dph})",
                    [stock_board_id, *all_dates],
                )
                board_breadth_by_date = {
                    str(r["trade_date"]): float(r["above_ma20_ratio"])
                    for r in views.records(bb_df)
                    if r.get("above_ma20_ratio") is not None
                }

    if empirical_row:
        td = str(empirical_row.get("trade_date") or "")
        empirical_row["local_temp"] = _build_local_temp(
            empirical_row,
            side="stock",
            local_row={
                "board_name": stock_board_name,
                "board_rhythm_code": board_rhythm_by_date.get(td, ""),
                "board_above_ma20_ratio": board_breadth_by_date.get(td),
            },
        )
    for row in empirical_history:
        td = str(row.get("trade_date") or "")
        row["local_temp"] = _build_local_temp(
            row,
            side="stock",
            local_row={
                "board_name": stock_board_name,
                "board_rhythm_code": board_rhythm_by_date.get(td, ""),
                "board_above_ma20_ratio": board_breadth_by_date.get(td),
            },
        )

    anchor = eff_date if (is_replay and eff_date) else str(profile.get("trade_date") or "")
    if is_replay and eff_date:
        matched = next((r for r in empirical_history if str(r.get("trade_date")) == eff_date), None)
        if matched:
            empirical_row = matched
        matched_tr = next((t for t in trend if str(t.get("trade_date")) == eff_date), None)
        if matched_tr and matched_tr.get("close") is not None:
            profile["close"] = matched_tr["close"]
            profile["trade_date"] = eff_date
    if empirical_row and anchor:
        from . import strategies

        s_sigs_map, s_tel_map = strategies.evaluate_stock_strategies(
            anchor, is_replay, empirical_row.get("market_regime"), ts_codes=[code],
        )
        empirical_row["strategy_signals"] = s_sigs_map.get(code, [])
        if code in s_tel_map:
            empirical_row["tech_telemetry"] = s_tel_map[code]

    from . import commodity_api, delivery_api, top_risk_api

    tr_dates = sorted({
        str(x.get("trade_date") or "")
        for x in ([empirical_row] if empirical_row else []) + empirical_history
        if x.get("trade_date")
    })
    if tr_dates:
        tr_map = top_risk_api.get_top_risk_map(code, tr_dates)
        if empirical_row:
            empirical_row["top_risk"] = tr_map.get(str(empirical_row.get("trade_date") or ""))
        for row in empirical_history:
            row["top_risk"] = tr_map.get(str(row.get("trade_date") or ""))

    linked_commodities = commodity_api.get_stock_linked_commodities(code, anchor)
    fundamental_delivery = delivery_api.get_fundamental_delivery(code, anchor)

    return _envelope({
        "anchor_date": anchor,
        "replay_asof": anchor if is_replay else None,
        "is_replay": is_replay,
        "show_future": bool(is_replay and show_future),
        "oos_label": dc.oos_label(anchor) if anchor else "",
        "in_chain_pool": in_chain_pool,
        "profile": {
            **{k: v for k, v in profile.items() if not k.endswith("_json")},
            "mainbz": _parse_json_list(profile.get("mainbz_json")),
            "financials": _parse_json_list(profile.get("fin_json")),
            "chain_positions": _parse_json_list(profile.get("chain_positions_json")),
            "counter_evidence": _parse_json_list(profile.get("counter_evidence_json")),
        },
        "empirical": empirical_row,
        "empirical_history": empirical_history,
        "trend": trend,
        "announcements": announcements,
        "commodities": linked_commodities,
        "fundamental_delivery": fundamental_delivery,
    })


@router.get("/companies/{ts_code}/delivery")
def company_fundamental_delivery(
    ts_code: str,
    asof: str | None = Query(None, description="严格 PIT 查询日期 YYYY-MM-DD"),
) -> dict[str, Any]:
    """按指定历史日期严格 PIT 查询单只股票的 6 项透明财务兑现度与同业对比。"""
    from . import delivery_api, replay

    eff_date, _, _ = replay.resolve_asof(asof)
    payload = delivery_api.get_fundamental_delivery(ts_code, eff_date)
    return _envelope({"fundamental_delivery": payload})


# ---------------------------------------------------------------- 商品期货周期先导雷达（Phase 3）
@router.get("/commodities")
def list_commodities(
    asof: str | None = Query(default=None, description="历史回放截止日期 YYYY-MM-DD"),
    show_future: bool = Query(default=False, description="回放模式下是否附带 T+5/T+20 后续验证"),
) -> dict[str, Any]:
    """48 个核心商品期货主连 × 三层验真周期股总览与实证信号雷达。"""
    from . import commodity_api

    return _envelope(commodity_api.list_commodities_payload(as_of=asof, show_future=show_future))


@router.get("/commodities/{fut_code}")
def commodity_detail(
    fut_code: str,
    days: int = Query(default=360, ge=60, le=1200),
    stock_code: str | None = Query(default=None, description="同屏对照的核心映射周期股代码"),
    asof: str | None = Query(default=None, description="历史回放截止日期 YYYY-MM-DD"),
    show_future: bool = Query(default=False, description="回放模式下是否展示锚点之后的走势"),
) -> dict[str, Any]:
    """单个商品期货品种走势 + 映射周期股同屏双轴对照与逐日共振/逃顶信号。"""
    from . import commodity_api

    return _envelope(
        commodity_api.commodity_detail_payload(
            fut_code, days=days, stock_code=stock_code, as_of=asof, show_future=show_future,
        )
    )


@router.get("/shadow/strategies")
def shadow_strategies(limit: int = Query(default=120, ge=20, le=500)) -> dict[str, Any]:
    """主力策略前瞻活体影子账本（双轨去重 + 买卖单边显式成本 + T+1 开盘真实净收益）。"""
    from . import strategy_shadow

    return _envelope(strategy_shadow.strategy_shadow_summary(limit=limit))
