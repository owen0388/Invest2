"""P1 数据集注册表：每个数据集如何取数、如何标准化、主键是什么。

设计原则
--------
* **取数粒度跟着接口能力走**：能按天取的全市场接口（``daily`` / ``daily_basic`` /
  ``fund_daily``）按交易日取；财务 VIP 接口按 ``period`` 取全市场；单票历史接口
  （``fund_share`` / ``sw_daily``）按 ``ts_code`` 一次拉全区间。
* **标准化只做四件事**：补 ``instrument_id``、日期转 ISO、加 ``year`` 分区键、
  补 ``source`` / ``fetched_at``。字段名保持 Tushare 原名，便于回溯原始口径。
* **主键必须能唯一确定一行**，否则重跑就不幂等。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable

import pandas as pd

from ..core.instrument_id import build_instrument_id, parse_ts_code

TRADE_DATE = "trade_date"


def compact(key: str) -> str:
    """ISO 日期 -> Tushare 需要的紧凑日期（``2020-01-02`` -> ``20200102``）。"""
    return str(key).replace("-", "").replace("/", "")[:8]


def fetch_end() -> str:
    """取数右边界（紧凑日期）。

    历史上这里写死 ``20261231``，进入 2027 年后交易日历与行业指数将再也取不到
    新数据（区间被截断成空），日更会「跑完但零新增」。改成「当年 + 1 年 12-31」，
    既覆盖到未来，也不会一次请求过长的区间。
    """
    return f"{date.today().year + 1}1231"


# ---------------------------------------------------------------- 标准化工具
def iso_from_compact(value: Any) -> str | None:
    """``20200102`` / ``2020-01-02`` -> ``2020-01-02``；空值返回 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("nan", "none", "nat"):
        return None
    digits = text.replace("-", "").replace("/", "")[:8]
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    return text or None


def _to_iso_col(df: pd.DataFrame, *cols: str) -> pd.DataFrame:
    for col in cols:
        if col in df.columns:
            df[col] = df[col].map(iso_from_compact)
    return df


def _instrument_ids(df: pd.DataFrame, ctx: dict[str, Any], default_type: str) -> pd.Series:
    mapping: dict[str, str] = ctx.get("instrument_map", {})
    fallback = ctx.get("fallback_ids", {})

    def resolve(ts_code: Any) -> str:
        code = str(ts_code or "").strip()
        if not code:
            return "unknown"
        if code in mapping:
            return mapping[code]
        if code in fallback:
            return fallback[code]
        try:
            symbol, exchange = parse_ts_code(code)
            itype = default_type
            suffix = code.rsplit(".", 1)[-1].upper()
            if suffix in ("SI",):
                itype = "sw"
            elif suffix in ("SHF", "DCE", "ZCE", "CFX", "INE", "GFE"):
                itype = "future"
            elif suffix in ("OF",):
                itype = "etf"
            fallback[code] = build_instrument_id(itype, exchange, symbol)
            return fallback[code]
        except Exception:  # noqa: BLE001
            return "unknown"

    return df["ts_code"].map(resolve)


def _finish(
    df: pd.DataFrame,
    ctx: dict[str, Any],
    *,
    date_cols: tuple[str, ...] = (),
    instrument_type: str = "stock",
    year_from: str | None = None,
) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    out = _to_iso_col(out, *date_cols)
    if "ts_code" in out.columns:
        out["instrument_id"] = _instrument_ids(out, ctx, instrument_type)
    else:
        out["instrument_id"] = "unknown"
    ycol = year_from or (date_cols[0] if date_cols else None)
    if ycol and ycol in out.columns:
        out["year"] = out[ycol].map(lambda v: int(str(v)[:4]) if v and str(v)[:4].isdigit() else 0)
    else:
        out["year"] = 0
    out["source"] = ctx.get("source", "unknown")
    out["fetched_at"] = ctx.get("fetched_at")
    return out


# ------------------------------------------------------------------- 规格定义
@dataclass
class DatasetDef:
    name: str
    group: str
    description: str
    granularity: str  # trade_date | period | ts_code | range | dimension
    pk: tuple[str, ...]
    date_col: str | None
    fetch: Callable[["SyncContext", str], tuple[list[pd.DataFrame], dict[str, Any]]]
    normalize: Callable[[pd.DataFrame, dict[str, Any]], pd.DataFrame]
    instrument_type: str = "stock"
    fetch_range: tuple[str, str] | None = None  # 数据集自身的硬性时间窗（财务预热期不同）
    gates: tuple[str, ...] = ("pk_unique",)
    row_jump_threshold: float = 0.15  # 单日行数骤降阈值（ETF 类波动更大，单独放宽）
    notes: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class SyncContext:
    """取数与标准化共享的上下文（避免在数据集定义里直接依赖引擎实例）。"""

    client: Any
    instrument_map: dict[str, str]
    fetched_at: str
    source: str = "unknown"
    fallback_ids: dict[str, str] = field(default_factory=dict)
    start_date: str | None = None
    end_date: str | None = None

    def call(self, api: str, params: dict[str, Any]):
        return self.client.call(api, params)


# ---------------------------------------------------------------------- 取数
def _fetch_by_trade_date(api: str, param: dict[str, Any] | None = None, date_param: str = "trade_date"):
    def fetch(ctx: SyncContext, key: str) -> tuple[list[pd.DataFrame], dict[str, Any]]:
        params = {date_param: compact(key)}
        if param:
            params.update(param)
        resp = ctx.call(api, params)
        return ([resp.to_frame()] if resp.ok and resp.rows else []), {
            "status": resp.status,
            "rows": resp.rows,
            "msg": resp.short_msg(80),
        }

    return fetch


def _fetch_period(
    api: str,
    extra: dict[str, Any] | None = None,
    page: int | None = None,
    max_offset: int = 100_000,
):
    """按报告期取全市场（VIP 接口），支持 offset 分页。

    Tushare 硬限制 ``offset <= 100000``（超出返回 50101），因此分页到上限即停，
    并在 meta 里标记 ``truncated``，由引擎写入备注，报告据此披露覆盖上限。
    """

    def fetch(ctx: SyncContext, key: str) -> tuple[list[pd.DataFrame], dict[str, Any]]:
        frames: list[pd.DataFrame] = []
        offset = 0
        total = 0
        last_status = "ok"
        truncated = False
        while True:
            params: dict[str, Any] = {"period": compact(key)}
            if extra:
                params.update(extra)
            if page:
                params["offset"] = offset
                params["limit"] = page
            resp = ctx.call(api, params)
            last_status = resp.status
            if not resp.ok or not resp.rows:
                break
            frames.append(resp.to_frame())
            total += resp.rows
            if not page or resp.rows < page:
                break
            offset += page
            if offset > max_offset:
                truncated = True
                break
        return frames, {"status": last_status, "rows": total, "msg": "", "truncated": truncated}

    return fetch


def _fetch_ts_code(api: str, start: str, end: str, extra: dict[str, Any] | None = None):
    def fetch(ctx: SyncContext, key: str) -> tuple[list[pd.DataFrame], dict[str, Any]]:
        lo = compact(ctx.start_date) if ctx.start_date else compact(start)
        hi = compact(ctx.end_date) if ctx.end_date else compact(end)
        params: dict[str, Any] = {"ts_code": key, "start_date": lo, "end_date": hi}
        if extra:
            params.update(extra)
        resp = ctx.call(api, params)
        return ([resp.to_frame()] if resp.ok and resp.rows else []), {
            "status": resp.status,
            "rows": resp.rows,
            "msg": resp.short_msg(80),
        }

    return fetch


def _fetch_range(api: str, start: str, end: str, extra: dict[str, Any] | None = None, by_year: bool = True):
    """按年切片拉区间数据（suspend_d / namechange / trade_cal）。"""

    def fetch(ctx: SyncContext, key: str) -> tuple[list[pd.DataFrame], dict[str, Any]]:
        year = int(key)
        lo = max(start, f"{year}0101")
        hi = min(end, f"{year}1231")
        params: dict[str, Any] = {"start_date": lo, "end_date": hi}
        if extra:
            params.update(extra)
        resp = ctx.call(api, params)
        return ([resp.to_frame()] if resp.ok and resp.rows else []), {
            "status": resp.status,
            "rows": resp.rows,
            "msg": resp.short_msg(80),
        }

    return fetch


def _fetch_stock_basic(ctx: SyncContext, key: str) -> tuple[list[pd.DataFrame], dict[str, Any]]:
    resp = ctx.call("stock_basic", {"list_status": key})
    frame = resp.to_frame()
    if resp.ok and not frame.empty:
        frame["list_status"] = key  # API 不回传该字段，按请求参数补回，供退市识别
    return ([frame] if resp.ok and resp.rows else []), {
        "status": resp.status,
        "rows": resp.rows,
        "msg": resp.short_msg(80),
    }


def _fetch_sw_classify(ctx: SyncContext, key: str) -> tuple[list[pd.DataFrame], dict[str, Any]]:
    resp = ctx.call("index_classify", {"level": key, "src": "SW2021"})
    return ([resp.to_frame()] if resp.ok and resp.rows else []), {
        "status": resp.status,
        "rows": resp.rows,
        "msg": resp.short_msg(80),
    }


def _fetch_index_daily(ctx: SyncContext, key: str) -> tuple[list[pd.DataFrame], dict[str, Any]]:
    lo = compact(ctx.start_date) if ctx.start_date else "20190601"
    hi = compact(ctx.end_date) if ctx.end_date else fetch_end()
    resp = ctx.call("index_daily", {"ts_code": key, "start_date": lo, "end_date": hi})
    return ([resp.to_frame()] if resp.ok and resp.rows else []), {
        "status": resp.status,
        "rows": resp.rows,
        "msg": resp.short_msg(80),
    }


def _fetch_sw_member(ctx: SyncContext, key: str) -> tuple[list[pd.DataFrame], dict[str, Any]]:  # noqa: ARG001
    resp = ctx.call("index_member_all", {})
    return ([resp.to_frame()] if resp.ok and resp.rows else []), {
        "status": resp.status,
        "rows": resp.rows,
        "msg": resp.short_msg(80),
    }


def _fetch_csi_weight(ctx: SyncContext, key: str) -> tuple[list[pd.DataFrame], dict[str, Any]]:
    """按「行业」取中证行业指数权重：多候选代码 + 按年切片（避开单次 7000 行上限）。"""
    from datetime import date as _date

    if key in CSI_SUB_INDUSTRY:
        candidates = (key,)  # 细分行业直接用代码取数
    else:
        candidates = CSI_INDUSTRY_CANDIDATES.get(key, (key,))
    end_year = _date.today().year
    for code in candidates:
        frames: list[pd.DataFrame] = []
        total = 0
        last_status = "ok"
        for year in range(2019, end_year + 1):
            lo = max("20190601", f"{year}0101")
            hi = min(fetch_end(), f"{year}1231")
            resp = ctx.call(
                "index_weight", {"index_code": code, "start_date": lo, "end_date": hi}
            )
            last_status = resp.status
            if resp.ok and resp.rows:
                frames.append(resp.to_frame())
                total += resp.rows
        if total:
            return frames, {"status": "ok", "rows": total, "msg": f"index_code={code}"}
        if last_status not in ("ok", "partial"):
            return [], {"status": last_status, "rows": 0, "msg": f"{code}: {last_status}"}
    return [], {"status": "ok", "rows": 0, "msg": f"无候选代码有权重数据: {candidates}"}


# ---------------------------------------------------------------- 标准化实现
def norm_trade_cal(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("cal_date", "pretrade_date"), year_from="cal_date")


def norm_stock_basic(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    out = _finish(df, ctx, date_cols=("list_date", "delist_date"), instrument_type="stock", year_from="list_date")
    return out


def norm_stock_daily(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("trade_date",), instrument_type="stock")


def norm_daily_basic(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("trade_date",), instrument_type="stock")


def norm_etf_daily(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("trade_date",), instrument_type="etf")


def norm_etf_nav(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    out = _finish(df, ctx, date_cols=("nav_date", "ann_date"), instrument_type="etf", year_from="nav_date")
    return out


def norm_etf_share(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("trade_date",), instrument_type="etf")


def norm_etf_adj(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("trade_date",), instrument_type="etf")


def norm_etf_portfolio(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("end_date", "ann_date"), instrument_type="etf", year_from="end_date")


def norm_suspend(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("trade_date",), instrument_type="stock")


def norm_namechange(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("start_date", "end_date", "ann_date"), instrument_type="stock",
                   year_from="start_date")


def norm_sw_daily(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    out = _finish(df, ctx, date_cols=("trade_date",), instrument_type="sw")
    return out


def norm_sw_classify(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    out = df.copy()
    out = _to_iso_col(out)
    fallback = ctx.setdefault("fallback_ids", {}) if isinstance(ctx, dict) else {}

    def _sw_id(code: str) -> str:
        if code in fallback:
            return fallback[code]
        symbol, exchange = parse_ts_code(code)
        fallback[code] = build_instrument_id("sw", exchange, symbol)
        return fallback[code]

    out["instrument_id"] = out["index_code"].map(_sw_id)
    out["year"] = 0
    out["source"] = ctx.get("source")
    out["fetched_at"] = ctx.get("fetched_at")
    return out


def norm_sw_member(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    out = _finish(df, ctx, date_cols=("in_date", "out_date"), instrument_type="stock", year_from=None)
    return out


def norm_index_daily(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("trade_date",), instrument_type="index")


def norm_index_weight(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    out = _finish(df, ctx, date_cols=("trade_date",), instrument_type="stock")
    return out


def norm_fin(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("ann_date", "f_ann_date", "end_date"), instrument_type="stock",
                   year_from="end_date")


def norm_mainbz(df: pd.DataFrame, ctx: dict[str, Any]) -> pd.DataFrame:
    return _finish(df, ctx, date_cols=("end_date",), instrument_type="stock", year_from="end_date")


# ------------------------------------------------------------------- 数据集表
def _defs() -> dict[str, DatasetDef]:
    defs: list[DatasetDef] = [
        DatasetDef(
            name="trade_cal",
            group="reference",
            description="交易日历（SSE，2019-06-01 起，覆盖研究区间与预热期）",
            granularity="range",
            pk=("cal_date", "exchange"),
            date_col="cal_date",
            fetch=_fetch_range("trade_cal", "20190601", fetch_end(), {"exchange": "SSE"}),
            normalize=norm_trade_cal,
            instrument_type="index",
            gates=("pk_unique",),
            notes="区间按年切片，一年一次调用",
        ),
        DatasetDef(
            name="stock_basic",
            group="reference",
            description="股票基础信息（含退市/暂停）",
            granularity="dimension",
            pk=("ts_code",),
            date_col="list_date",
            fetch=_fetch_stock_basic,
            normalize=norm_stock_basic,
            instrument_type="stock",
        ),
        DatasetDef(
            name="stock_daily",
            group="stock",
            description="股票日线（未复权）",
            granularity="trade_date",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_by_trade_date("daily"),
            normalize=norm_stock_daily,
            gates=("pk_unique", "row_count_jump"),
        ),
        DatasetDef(
            name="stock_adj_factor",
            group="stock",
            description="复权因子",
            granularity="trade_date",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_by_trade_date("adj_factor"),
            normalize=norm_stock_daily,
            gates=("pk_unique", "row_count_jump"),
        ),
        DatasetDef(
            name="stock_daily_basic",
            group="stock",
            description="每日估值与市值（pe/pb/total_mv 等）",
            granularity="trade_date",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_by_trade_date("daily_basic"),
            normalize=norm_daily_basic,
            gates=("pk_unique", "row_count_jump"),
        ),
        DatasetDef(
            name="stock_limit",
            group="stock",
            description="涨跌停价格",
            granularity="trade_date",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_by_trade_date("stk_limit"),
            normalize=norm_stock_daily,
            gates=("pk_unique", "row_count_jump"),
        ),
        # ---------------- P5 资金维度：个股级接口（禁止用汇总级 moneyflow_hsgt / margin） ----------------
        DatasetDef(
            name="moneyflow",
            group="moneyflow",
            description="个股资金流向（P5 资金维度；大单/超大单净流入按成分聚合到板块）",
            granularity="trade_date",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_by_trade_date("moneyflow"),
            normalize=norm_stock_daily,
            gates=("pk_unique",),
            notes="个股级接口；moneyflow_hsgt 是汇总级，不可用于板块聚合",
        ),
        DatasetDef(
            name="margin_detail",
            group="moneyflow",
            description="个股融资融券明细（P5 资金维度；仅两融标的，缺失属正常）",
            granularity="trade_date",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_by_trade_date("margin_detail"),
            normalize=norm_stock_daily,
            gates=("pk_unique",),
            notes="个股级；margin 是汇总级，不可用于板块聚合。覆盖仅两融标的",
        ),
        DatasetDef(
            name="hk_hold",
            group="moneyflow",
            description="北向个股持股（P5 资金维度；2024-08 起港交所停发日频，改季频）",
            granularity="trade_date",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_by_trade_date("hk_hold"),
            normalize=norm_stock_daily,
            gates=("pk_unique",),
            notes=(
                "已知上游断档：2024-08-16 后由日频改季末快照（实测 gap 44/92/90/91 天），"
                "属上游事实，不当 Bug 修、不找替代源绕过"
            ),
        ),
        DatasetDef(
            name="stock_suspend",
            group="stock",
            description="停复牌记录（按年区间拉取）",
            granularity="range",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_range("suspend_d", "20190601", fetch_end()),
            normalize=norm_suspend,
            gates=("pk_unique",),
        ),
        DatasetDef(
            name="stock_namechange",
            group="stock",
            description="股票更名记录（ST 区间重建的数据源）",
            granularity="range",
            pk=("ts_code", "start_date"),
            date_col="start_date",
            fetch=_fetch_range("namechange", "20190601", fetch_end()),
            normalize=norm_namechange,
            gates=("pk_unique",),
        ),
        DatasetDef(
            name="etf_daily",
            row_jump_threshold=0.30,
            group="etf",
            description="场内 ETF 日线（market=E）",
            granularity="trade_date",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_by_trade_date("fund_daily", {"market": "E"}),
            normalize=norm_etf_daily,
            instrument_type="etf",
            gates=("pk_unique", "row_count_jump"),
        ),
        DatasetDef(
            name="etf_nav",
            row_jump_threshold=0.30,
            group="etf",
            description="ETF 净值（单位/累计/复权净值）",
            granularity="trade_date",
            pk=("nav_date", "ts_code"),
            date_col="nav_date",
            fetch=_fetch_by_trade_date("fund_nav", {"market": "E"}, date_param="nav_date"),
            normalize=norm_etf_nav,
            instrument_type="etf",
            gates=("pk_unique", "row_count_jump"),
            meta={"key_param": "nav_date"},
        ),
        DatasetDef(
            name="etf_adj_factor",
            row_jump_threshold=0.30,
            group="etf",
            description="ETF 复权因子",
            granularity="trade_date",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_by_trade_date("fund_adj", {"market": "E"}),
            normalize=norm_etf_adj,
            instrument_type="etf",
            gates=("pk_unique", "row_count_jump"),
        ),
        DatasetDef(
            name="etf_share",
            group="etf",
            description="ETF 份额（按 ts_code 拉全区间）",
            granularity="ts_code",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_ts_code("fund_share", "20190601", fetch_end()),
            normalize=norm_etf_share,
            instrument_type="etf",
            gates=("pk_unique",),
        ),
        DatasetDef(
            name="etf_portfolio",
            group="etf",
            description="ETF 持仓明细（按报告期分页）",
            granularity="period",
            pk=("end_date", "ts_code", "symbol"),
            date_col="end_date",
            fetch=_fetch_period("fund_portfolio", page=8000),
            normalize=norm_etf_portfolio,
            instrument_type="etf",
            gates=("pk_unique",),
        ),
        DatasetDef(
            name="sw_daily",
            group="sw",
            description="申万一级行业指数日线（含 pe/pb/float_mv）",
            granularity="ts_code",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_ts_code("sw_daily", "20190601", fetch_end()),
            normalize=norm_sw_daily,
            instrument_type="sw",
            gates=("pk_unique",),
        ),
        DatasetDef(
            name="sw_classify",
            group="sw",
            description="申万行业分类（SW2021 L1/L2/L3 + SW2014 L1）",
            granularity="dimension",
            pk=("index_code", "src", "level"),
            date_col=None,
            fetch=_fetch_sw_classify,
            normalize=norm_sw_classify,
            instrument_type="sw",
        ),
        DatasetDef(
            name="sw_member_raw",
            group="sw",
            description="申万成分原始快照（index_member_all，按运行日落盘）",
            granularity="dimension",
            pk=("ts_code",),
            date_col=None,
            fetch=_fetch_sw_member,
            normalize=norm_sw_member,
            instrument_type="stock",
        ),
        DatasetDef(
            name="index_daily",
            group="sw",
            description="宽基与行业指数日线（基准 000300.SH / 000985.CSI + 中证行业指数）",
            granularity="ts_code",
            pk=(TRADE_DATE, "ts_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_index_daily,
            normalize=norm_index_daily,
            instrument_type="index",
            gates=("pk_unique",),
        ),
        DatasetDef(
            name="csi_industry_weight",
            group="sw",
            description="中证一级行业指数历史权重（精确历史广度方案①）",
            granularity="ts_code",
            pk=(TRADE_DATE, "index_code", "con_code"),
            date_col=TRADE_DATE,
            fetch=_fetch_csi_weight,
            normalize=norm_index_weight,
            instrument_type="stock",
            gates=("pk_unique",),
        ),
        DatasetDef(
            name="fin_income",
            group="financial",
            description="利润表（VIP，按报告期全市场）",
            granularity="period",
            pk=("ts_code", "end_date", "report_type", "ann_date"),
            date_col="end_date",
            fetch=_fetch_period("income_vip"),
            normalize=norm_fin,
            fetch_range=("20180101", fetch_end()),
            gates=("pk_unique", "fin_ann_order"),
        ),
        DatasetDef(
            name="fin_balancesheet",
            group="financial",
            description="资产负债表（VIP，按报告期全市场）",
            granularity="period",
            pk=("ts_code", "end_date", "report_type", "ann_date"),
            date_col="end_date",
            fetch=_fetch_period("balancesheet_vip"),
            normalize=norm_fin,
            fetch_range=("20180101", fetch_end()),
            gates=("pk_unique", "fin_ann_order"),
        ),
        DatasetDef(
            name="fin_cashflow",
            group="financial",
            description="现金流量表（VIP，按报告期全市场）",
            granularity="period",
            pk=("ts_code", "end_date", "report_type", "ann_date"),
            date_col="end_date",
            fetch=_fetch_period("cashflow_vip"),
            normalize=norm_fin,
            fetch_range=("20180101", fetch_end()),
            gates=("pk_unique", "fin_ann_order"),
        ),
        DatasetDef(
            name="fin_indicator",
            group="financial",
            description="财务指标（VIP，按报告期全市场）",
            granularity="period",
            pk=("ts_code", "end_date", "ann_date"),
            date_col="end_date",
            fetch=_fetch_period("fina_indicator_vip"),
            normalize=norm_fin,
            fetch_range=("20180101", fetch_end()),
            gates=("pk_unique", "fin_ann_order"),
        ),
        DatasetDef(
            name="fin_forecast",
            group="financial",
            description="业绩预告（按公告日区间）",
            granularity="range",
            pk=("ts_code", "end_date", "ann_date"),
            date_col="end_date",
            fetch=_fetch_range("forecast_vip", "20180101", fetch_end()),
            normalize=norm_fin,
            fetch_range=("20180101", fetch_end()),
            gates=("pk_unique",),
        ),
        DatasetDef(
            name="fin_express",
            group="financial",
            description="业绩快报（按公告日区间）",
            granularity="range",
            pk=("ts_code", "end_date", "ann_date"),
            date_col="end_date",
            fetch=_fetch_range("express_vip", "20180101", fetch_end()),
            normalize=norm_fin,
            fetch_range=("20180101", fetch_end()),
            gates=("pk_unique",),
        ),
        DatasetDef(
            name="fin_mainbz",
            group="financial",
            description="主营业务构成（按报告期分页）",
            granularity="period",
            pk=("end_date", "ts_code", "bz_item"),
            date_col="end_date",
            fetch=_fetch_period("fina_mainbz_vip", page=10000),
            normalize=norm_mainbz,
            fetch_range=("20180101", fetch_end()),
            gates=("pk_unique",),
        ),
    ]
    return {d.name: d for d in defs}


DATASETS: dict[str, DatasetDef] = _defs()

# 申万一级行业指数代码（sw_daily / csi 使用）
SW_L1_CODES: tuple[str, ...] = (
    "801010.SI", "801030.SI", "801040.SI", "801050.SI", "801080.SI",
    "801110.SI", "801120.SI", "801130.SI", "801140.SI", "801150.SI",
    "801160.SI", "801170.SI", "801180.SI", "801200.SI", "801210.SI",
    "801230.SI", "801710.SI", "801720.SI", "801730.SI", "801740.SI",
    "801750.SI", "801760.SI", "801770.SI", "801780.SI", "801790.SI",
    "801880.SI", "801890.SI", "801950.SI", "801960.SI", "801970.SI",
    "801980.SI",
)

# 中证一级行业指数（精确历史广度方案①的数据来源）。
# 同一行业在不同发布口径下有多个代码（.SH 与 .CSI 后缀并存，且部分代码只在其中一种下有权重），
# 因此每个行业给一组候选，取数时按顺序尝试，命中即用。
CSI_INDUSTRY_CANDIDATES: dict[str, tuple[str, ...]] = {
    "能源": ("000928.SH", "000986.SH"),
    "材料": ("000987.SH", "000929.CSI"),
    "工业": ("000988.CSI", "000930.CSI"),
    "可选": ("000989.SH", "000931.CSI"),
    "消费": ("000932.SH", "000990.CSI"),
    "医药": ("000933.SH", "000991.SH"),
    "金融": ("000934.SH", "000992.SH"),
    "信息": ("000935.SH", "000993.SH"),
    "电信": ("000994.CSI", "000936.SH"),
    "公用": ("000995.CSI", "000937.CSI"),
}


# P3 中证细分行业指数（10 个，经实测筛出，互不重叠）。
# 选取标准：① index_weight 有 2019-06 起的逐期权重（否则无法精确广度）；
# ② 每期成分数 >= 13（太窄的行业广度没有统计意义）；
# ③ 彼此行业不重叠、且不与已有 10 个中证一级同名（禁止把 300能源/300材料 这类
#    一级变体原样搬进来）。映射值 = (展示名, 所属中证一级行业)。
CSI_SUB_INDUSTRY: dict[str, tuple[str, str]] = {
    "930679.CSI": ("500电子", "信息"),
    "930680.CSI": ("500计算机", "信息"),
    "930681.CSI": ("500医药", "医药"),
    "930682.CSI": ("500食品饮料", "消费"),
    "930683.CSI": ("500电力设备", "工业"),
    "930684.CSI": ("500机械", "工业"),
    "930694.CSI": ("500有色", "材料"),
    "930675.CSI": ("500传媒", "信息"),
    "930677.CSI": ("500汽车汽配", "可选"),
    "000820.CSI": ("煤炭指数", "能源"),
}


# 需要日线的指数：宽基基准 + 中证一级行业候选代码 + 中证细分行业（去重）
INDEX_DAILY_CODES: tuple[str, ...] = tuple(
    dict.fromkeys(
        ["000300.SH", "000985.CSI"]
        + [code for codes in CSI_INDUSTRY_CANDIDATES.values() for code in codes]
        + list(CSI_SUB_INDUSTRY)
    )
)


def quarter_periods(start: str, end: str) -> list[str]:
    """生成报告期列表（仅 3/6/9/12 月末），用于财务按 period 取数。"""
    lo, hi = int(start[:4]), int(end[:4])
    periods: list[str] = []
    for year in range(lo, hi + 1):
        for suffix in ("0331", "0630", "0930", "1231"):
            period = f"{year}{suffix}"
            if start <= period <= end:
                periods.append(period)
    return periods


def year_keys(start: str, end: str) -> list[str]:
    return [str(y) for y in range(int(start[:4]), int(end[:4]) + 1)]


def today_iso() -> str:
    return date.today().isoformat()


def parse_iso(value: str) -> date:
    return datetime.strptime(value.replace("-", ""), "%Y%m%d").date()
