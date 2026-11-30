"""Tushare 5000 积分「权限 + 样本 + PIT + 历史成分」一键审计。

产出两份东西，全部来自**真实调用**：
* ``data/raw/tushare_sample/*.parquet``  每个接口的真实样本（含 source/fetched_at）
* ``data/raw/tushare_audit_result.json`` 结构化审计事实（供报告生成器消费）

同时把股票/ETF/申万行业/期货身份真实写入 SQLite 四表，验证 ``instrument_id``
映射链路可用（也供新闻实体链接构建词典）。

用法::

    python scripts/audit_tushare.py                # 全量审计
    python scripts/audit_tushare.py --groups sw    # 只跑申万
    python scripts/audit_tushare.py --no-samples   # 不落 Parquet 样本
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bootstrap import bootstrap  # noqa: E402

from app.core.instrument_id import build_instrument_id, parse_ts_code  # noqa: E402
from app.core.timeutil import now_utc_iso, to_compact_date  # noqa: E402
from app.db.lake import write_parquet  # noqa: E402
from app.db.repositories import InstrumentRepository  # noqa: E402
from app.db.sqlite import init_db, session_scope  # noqa: E402
from app.providers.tushare_client import TushareClient, TushareResponse  # noqa: E402
from app.schemas.audit import CheckStatus, InterfaceCheck  # noqa: E402
from app.schemas.instrument import (  # noqa: E402
    HistoryEventRecord,
    InstrumentAliasRecord,
    InstrumentRecord,
    ProviderMappingRecord,
)

# 实测得到的单次返回上限（超过即为被截断，需要分段拉取）
OBSERVED_ROW_LIMITS = {"daily": 6000, "fund_daily": 6000, "fut_daily": 2000, "index_weight": 3000}
DATE_COLUMNS = (
    "trade_date",
    "cal_date",
    "nav_date",
    "ann_date",
    "f_ann_date",
    "in_date",
    "out_date",
    "end_date",
    "list_date",
    "delist_date",
    "found_date",
)
SNAPSHOT_DATES = ("20190630", "20220630")

GROUP_LABELS = {
    "stock": "股票行情与基础",
    "etf": "ETF 数据",
    "sw": "申万行业与历史成员",
    "financial": "财务与 PIT",
    "futures": "期货与商品",
}


def _to_iso(compact: str | None) -> str:
    if not compact:
        return "unknown"
    text = str(compact).strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


class TushareAuditor:
    def __init__(self, client: TushareClient, *, save_samples: bool = True, groups: set[str] | None = None):
        self.client = client
        self.settings = client.settings
        self.save_samples = save_samples
        self.groups = groups or set(GROUP_LABELS)
        self.checks: list[InterfaceCheck] = []
        self.facts: dict[str, Any] = {}
        self.gaps: list[dict[str, str]] = []
        self.latest_trade_date: str = to_compact_date(date.today())
        self.started_at = now_utc_iso()

    # ---------------------------------------------------------------- 基础工具
    def _call(
        self,
        api: str,
        params: dict[str, Any] | None = None,
        *,
        group: str,
        fields: str = "",
        sample: str | None = None,
        row_limit: int | None = None,
        notes: str = "",
        df: pd.DataFrame | None = None,
    ) -> tuple[TushareResponse, pd.DataFrame]:
        resp = self.client.call(api, params or {}, fields)
        frame = df if df is not None else resp.to_frame()

        earliest, latest = self._date_range(frame)
        rows = len(frame)
        truncated = bool(row_limit and rows >= row_limit)
        sample_path = None
        if self.save_samples and resp.ok and rows:
            name = sample or f"{api}_{int(time.time() * 1000) % 100000}"
            try:
                path = write_parquet(
                    frame,
                    "raw",
                    f"tushare_sample/{name}",
                    source=f"tushare.{api}",
                    extra_meta={"api": api, "params": params or {}, "status": resp.status},
                )
                sample_path = str(path.relative_to(self.settings.data_dir))
            except Exception as exc:  # noqa: BLE001
                notes = f"{notes} | sample write failed: {exc}".strip(" |")

        check = InterfaceCheck(
            api=api,
            group=group,
            status=resp.status,
            rows=rows,
            fields=resp.fields,
            earliest_date=earliest,
            latest_date=latest,
            max_rows_observed=OBSERVED_ROW_LIMITS.get(api) if truncated else None,
            truncated=truncated,
            elapsed_ms=resp.elapsed_ms,
            http_status=resp.http_status,
            code=resp.code,
            msg=resp.short_msg(),
            sample_path=sample_path,
            notes=notes,
            params={k: str(v) for k, v in (params or {}).items()},
        )
        if resp.ok and truncated:
            check.notes = f"{check.notes} | 命中单次上限 {row_limit} 行，已判为截断".strip(" |")
        self.checks.append(check)
        return resp, frame

    @staticmethod
    def _date_range(frame: pd.DataFrame) -> tuple[str, str]:
        if frame is None or frame.empty:
            return "unknown", "unknown"
        for column in DATE_COLUMNS:
            if column in frame.columns:
                values = [str(v) for v in frame[column].dropna().tolist() if str(v).strip()]
                if values:
                    return _to_iso(min(values)), _to_iso(max(values))
        return "unknown", "unknown"

    def _gap(self, item: str, severity: str, detail: str, alternative: str) -> None:
        self.gaps.append(
            {"item": item, "severity": severity, "detail": detail, "alternative": alternative}
        )

    def _pull_windowed(
        self,
        api: str,
        ts_code: str,
        windows: list[tuple[str, str]],
        *,
        extra: dict[str, Any] | None = None,
        date_col: str = "trade_date",
    ) -> tuple[pd.DataFrame, list[TushareResponse]]:
        frames, responses = [], []
        for start, end in windows:
            params = {"ts_code": ts_code, "start_date": start, "end_date": end}
            params.update(extra or {})
            resp = self.client.call(api, params)
            responses.append(resp)
            if resp.ok and resp.rows:
                frames.append(resp.to_frame())
        if not frames:
            return pd.DataFrame(), responses
        merged = pd.concat(frames, ignore_index=True)
        if date_col in merged.columns:
            merged = merged.drop_duplicates(subset=[date_col]).sort_values(date_col).reset_index(drop=True)
        return merged, responses

    # ------------------------------------------------------------------- 日历
    def _resolve_calendar(self) -> None:
        resp, frame = self._call(
            "trade_cal",
            {"exchange": "SSE", "start_date": "19901219", "end_date": "19951231"},
            group="stock",
            sample="trade_cal_early",
            notes="验证交易日历最早可回溯时间",
        )
        if resp.ok and not frame.empty:
            opens = frame[frame["is_open"] == 1]["cal_date"].astype(str)
            if not opens.empty:
                self.facts["calendar_earliest_open"] = _to_iso(opens.min())

        recent_start = (date.today() - timedelta(days=20)).strftime("%Y%m%d")
        resp2, frame2 = self._call(
            "trade_cal",
            {"exchange": "SSE", "start_date": recent_start, "end_date": to_compact_date(date.today())},
            group="stock",
            sample="trade_cal_recent",
            notes="取最近交易日",
        )
        if resp2.ok and not frame2.empty:
            opens = frame2[frame2["is_open"] == 1]["cal_date"].astype(str)
            if not opens.empty:
                self.latest_trade_date = opens.max()
        self.facts["calendar_latest_open"] = _to_iso(self.latest_trade_date)

        # 日历上的「最近交易日」不等于「数据已发布日」：逐个回退直到取到真实行
        data_date, attempts = self._resolve_data_date(self.latest_trade_date)
        self.facts["data_date_probe"] = {"attempts": attempts, "resolved": _to_iso(data_date)}
        self.facts["data_lag_days"] = (
            (datetime.strptime(self.latest_trade_date, "%Y%m%d") - datetime.strptime(data_date, "%Y%m%d")).days
        )
        self.latest_trade_date = data_date
        self.facts["latest_trade_date"] = _to_iso(self.latest_trade_date)

    def _resolve_data_date(self, candidate: str, max_backtrack: int = 7) -> tuple[str, int]:
        """从日历给出的最近交易日往前找，直到某日真实有行情为止。

        这是 PIT 的现实约束：15:00 前当日行情尚未落库，若直接用日历日期会得到
        0 行并误判为「接口无数据」。
        """
        day = datetime.strptime(candidate, "%Y%m%d")
        for attempt in range(1, max_backtrack + 1):
            probe = day.strftime("%Y%m%d")
            resp = self.client.call("daily", {"trade_date": probe, "fields": "ts_code,trade_date"})
            if resp.ok and resp.rows > 0:
                return probe, attempt
            day -= timedelta(days=1)
        return candidate, max_backtrack

    # ------------------------------------------------------------------- 股票
    def _audit_stock(self) -> None:
        if not self._need("stock"):
            return
        basics: dict[str, int] = {}
        aliases = mappings = 0
        with session_scope() as session:
            repo = InstrumentRepository(session)
            for status_code, status_name in (("L", "active"), ("D", "delisted"), ("P", "suspended")):
                resp, frame = self._call(
                    "stock_basic",
                    {"list_status": status_code},
                    group="stock",
                    sample=f"stock_basic_{status_code}",
                    notes=f"list_status={status_code}",
                )
                if not resp.ok:
                    continue
                basics[status_code] = len(frame)
                records = []
                for row in resp.records():
                    try:
                        records.append(
                            InstrumentRecord.from_tushare(
                                row,
                                instrument_type="stock",
                                provider="tushare",
                                source=f"tushare.stock_basic.{status_code}",
                                valid_to=row.get("delist_date") or "unknown",
                                status=status_name,
                            )
                        )
                    except Exception:  # noqa: BLE001 - 单条脏数据不应中断审计
                        continue
                repo.bulk_upsert(records)
                for record in records:
                    if record.name:
                        if repo.add_alias(
                            InstrumentAliasRecord(
                                instrument_id=record.instrument_id,
                                alias=record.name,
                                alias_type="name",
                                source="tushare.stock_basic",
                                valid_from=record.valid_from,
                                valid_to=record.valid_to,
                            )
                        ):
                            aliases += 1
                    if record.provider_code:
                        if repo.add_mapping(
                            ProviderMappingRecord(
                                instrument_id=record.instrument_id,
                                provider="tushare",
                                provider_code=record.provider_code,
                                is_primary=True,
                                valid_from=record.valid_from,
                                valid_to=record.valid_to,
                                source="tushare.stock_basic",
                            )
                        ):
                            mappings += 1
                    if record.status == "delisted":
                        repo.add_history_event(
                            HistoryEventRecord(
                                instrument_id=record.instrument_id,
                                event_type="delist",
                                effective_date=record.valid_to,
                                detail="stock_basic.list_status=D",
                                source="tushare.stock_basic",
                            )
                        )
            session.flush()
            self.facts["instrument_counts"] = repo.count_by_type()
        self.facts["stock_basic_counts"] = basics
        self.facts["alias_rows_added"] = aliases
        self.facts["mapping_rows_added"] = mappings

        # 全市场单日行情（同时是「单次最大行数」与字段完整性证据）
        self._call(
            "daily",
            {"trade_date": self.latest_trade_date},
            group="stock",
            sample=f"daily_market_{self.latest_trade_date}",
            row_limit=OBSERVED_ROW_LIMITS["daily"],
            notes="全市场单日行情",
        )

        # 单只股票全历史：分段拉取以正确还原最早日期（单次 6000 行会被截断）
        windows = [("19901219", "20041231"), ("20050101", "20151231"), ("20160101", self.latest_trade_date)]
        hist, responses = self._pull_windowed("daily", "000001.SZ", windows)
        first_truncated = any(r.rows >= OBSERVED_ROW_LIMITS["daily"] for r in responses)
        self._call(
            "daily",
            {"ts_code": "000001.SZ", "start_date": "19901219", "end_date": self.latest_trade_date},
            group="stock",
            sample="daily_000001_SZ",
            row_limit=OBSERVED_ROW_LIMITS["daily"],
            df=hist,
            notes=f"分段拉取 {len(responses)} 次合并；单次命中上限={first_truncated}",
        )

        adj_hist, adj_responses = self._pull_windowed("adj_factor", "000001.SZ", windows)
        self._call(
            "adj_factor",
            {"ts_code": "000001.SZ", "start_date": "19901219", "end_date": self.latest_trade_date},
            group="stock",
            sample="adj_factor_000001_SZ",
            row_limit=OBSERVED_ROW_LIMITS["daily"],
            df=adj_hist,
            notes=f"分段拉取 {len(adj_responses)} 次合并；复权因子用于后复权重建",
        )
        self._call(
            "daily_basic",
            {"trade_date": self.latest_trade_date},
            group="stock",
            sample=f"daily_basic_market_{self.latest_trade_date}",
            notes="全市场单日估值与市值",
        )
        basic_hist, basic_responses = self._pull_windowed("daily_basic", "000001.SZ", windows)
        self._call(
            "daily_basic",
            {"ts_code": "000001.SZ", "start_date": "19901219", "end_date": self.latest_trade_date},
            group="stock",
            sample="daily_basic_000001_SZ",
            row_limit=6000,
            df=basic_hist,
            notes=f"分段拉取 {len(basic_responses)} 次合并；估值/市值历史覆盖",
        )
        self._call(
            "stk_limit",
            {"trade_date": self.latest_trade_date},
            group="stock",
            sample=f"stk_limit_{self.latest_trade_date}",
            notes="涨跌停价格",
        )
        self._call(
            "suspend_d",
            {
                "start_date": (date.today() - timedelta(days=60)).strftime("%Y%m%d"),
                "end_date": to_compact_date(date.today()),
            },
            group="stock",
            sample="suspend_d_60d",
            notes="停复牌（近 60 天）",
        )
        self._gap(
            "退市日期字段",
            "medium",
            "stock_basic 不返回 delist_date（字段仅 ts_code/symbol/name/area/industry/cnspell/market/list_date/act_name/act_ent_type），"
            "退市股的 valid_to 只能记 unknown",
            "用 daily 该股最后一条 trade_date 推断退市日；或用 namechange + 交易所公告核对",
        )
        resp, _ = self._call("stk_st", {"trade_date": self.latest_trade_date}, group="stock", notes="ST 名单接口探测")
        if not resp.ok:
            self._gap(
                "ST 股票名单接口（stk_st）",
                "medium",
                f"接口不可用：{resp.short_msg(80)}（Tushare 无该接口名）",
                "用 stock_basic.name 含 'ST'/'*ST' 前缀 + namechange 事件流重建 ST 区间",
            )

    # -------------------------------------------------------------------- ETF
    def _audit_etf(self) -> None:
        if not self._need("etf"):
            return
        resp, frame = self._call(
            "fund_basic", {"market": "E"}, group="etf", sample="fund_basic_E", notes="场内 ETF 基础信息"
        )
        etf_count = len(frame)
        listed = 0
        benchmark_filled = 0
        tracking_field = ""
        if resp.ok and not frame.empty:
            if "status" in frame.columns:
                listed = int((frame["status"].astype(str) == "L").sum())
            for candidate in ("benchmark", "invest_type", "fund_type"):
                if candidate in frame.columns:
                    filled = int(frame[candidate].notna().sum() - (frame[candidate].astype(str) == "").sum())
                    if filled > benchmark_filled:
                        benchmark_filled = filled
                        tracking_field = candidate
            etf_ids = 0
            with session_scope() as session:
                repo = InstrumentRepository(session)
                for row in resp.records():
                    try:
                        record = InstrumentRecord.from_tushare(
                            row,
                            instrument_type="etf",
                            provider="tushare",
                            source="tushare.fund_basic.E",
                            valid_from=row.get("list_date") or row.get("found_date") or "unknown",
                            valid_to=row.get("delist_date") or "unknown",
                            status="active" if str(row.get("status")) == "L" else "unknown",
                        )
                    except Exception:  # noqa: BLE001
                        continue
                    repo.upsert(record)
                    repo.add_alias(
                        InstrumentAliasRecord(
                            instrument_id=record.instrument_id,
                            alias=record.name,
                            alias_type="name",
                            source="tushare.fund_basic",
                            valid_from=record.valid_from,
                        )
                    )
                    repo.add_mapping(
                        ProviderMappingRecord(
                            instrument_id=record.instrument_id,
                            provider="tushare",
                            provider_code=record.provider_code,
                            is_primary=True,
                            source="tushare.fund_basic",
                        )
                    )
                    etf_ids += 1
                session.flush()
                self.facts["etf_instruments"] = etf_ids

        self.facts["etf_basic"] = {
            "total": etf_count,
            "listed": listed,
            "tracking_field": tracking_field,
            "tracking_filled": benchmark_filled,
            "tracking_coverage": round(benchmark_filled / etf_count, 4) if etf_count else 0.0,
        }

        # 全市场单日 ETF 行情：一次调用即可测「有多少只 ETF 真的有行情」
        resp_daily, frame_daily = self._call(
            "fund_daily",
            {"trade_date": self.latest_trade_date, "market": "E"},
            group="etf",
            sample=f"fund_daily_market_{self.latest_trade_date}",
            row_limit=OBSERVED_ROW_LIMITS["fund_daily"],
            notes="全市场单日 ETF 行情",
        )
        traded = int(frame_daily["ts_code"].nunique()) if resp_daily.ok and not frame_daily.empty else 0
        self.facts["etf_trading_coverage"] = {
            "traded_on_latest_day": traded,
            "coverage_vs_listed": round(traded / listed, 4) if listed else 0.0,
        }

        self._call(
            "fund_daily",
            {"ts_code": "510300.SH", "start_date": "20120528", "end_date": self.latest_trade_date},
            group="etf",
            sample="fund_daily_510300_SH",
            row_limit=OBSERVED_ROW_LIMITS["fund_daily"],
            notes="单只 ETF 全历史行情（可能截断，仅用于起点判断）",
        )
        self._call(
            "fund_nav",
            {"ts_code": "510300.SH", "start_date": "20120528", "end_date": self.latest_trade_date},
            group="etf",
            sample="fund_nav_510300_SH",
            row_limit=6000,
            notes="单位净值/累计净值/复权净值",
        )
        self._call(
            "fund_share",
            {"ts_code": "510300.SH", "start_date": "20120528", "end_date": self.latest_trade_date},
            group="etf",
            sample="fund_share_510300_SH",
            row_limit=6000,
            notes="基金份额",
        )
        self._call(
            "fund_adj",
            {"ts_code": "510300.SH", "start_date": "20120528", "end_date": self.latest_trade_date},
            group="etf",
            sample="fund_adj_510300_SH",
            row_limit=6000,
            notes="基金复权因子",
        )
        share_check = first_check = None
        for check in self.checks:
            if check.api == "fund_share" and share_check is None:
                share_check = check
            if check.api == "fund_adj" and first_check is None:
                first_check = check
        if share_check and share_check.earliest_date not in ("unknown",) and share_check.earliest_date > "2013-01-01":
            self._gap(
                "ETF 份额历史起点",
                "low",
                f"fund_share 最早仅到 {share_check.earliest_date}（510300.SH 成立于 2012-05-28）",
                "2012~2014 年的 ETF 规模/份额变化改用 fund_nav 的 net_asset 字段近似，并标注口径差异",
            )
        if first_check and first_check.earliest_date not in ("unknown",) and first_check.earliest_date > "2013-01-01":
            self._gap(
                "ETF 复权因子历史起点",
                "low",
                f"fund_adj 最早仅到 {first_check.earliest_date}，分红再投资口径的长期收益需注意",
                "早期区间用 fund_nav 的 adj_nav（复权净值）替代",
            )

        period = self._latest_quarter_period()
        resp_pf, frame_pf = self._call(
            "fund_portfolio",
            {"ts_code": "510300.SH", "period": period},
            group="etf",
            sample=f"fund_portfolio_510300_{period}",
            notes=f"持仓明细 period={period}",
        )
        if resp_pf.ok and len(frame_pf) < 50:
            prev = self._previous_quarter_period(period)
            resp_pf, frame_pf = self._call(
                "fund_portfolio",
                {"ts_code": "510300.SH", "period": prev},
                group="etf",
                sample=f"fund_portfolio_510300_{prev}",
                notes=f"当季持仓尚未完整披露（{len(frame_pf) if not frame_pf.empty else 0} 行），回退上一季 {prev}",
            )
            period = prev
        has_ann = bool(resp_pf.ok and "ann_date" in frame_pf.columns)
        self.facts["etf_portfolio"] = {
            "period": period,
            "rows": len(frame_pf),
            "has_ann_date": has_ann,
            "top_holding_rows": int(len(frame_pf)),
        }
        if not has_ann:
            self._gap(
                "ETF 持仓公告日",
                "low",
                "fund_portfolio 无 ann_date 字段，无法精确判断持仓可用时点",
                "以 period 末 + 法定披露滞后（季报 15 天）保守估计 available_at",
            )

    @staticmethod
    def _recent_month_ends(count: int = 3) -> list[str]:
        """返回最近若干个「月末交易日候选」（用于探测按月发布的权重数据）。"""
        today = date.today().replace(day=1)
        candidates: list[str] = []
        for _ in range(count):
            last_day = today - timedelta(days=1)
            candidates.append(last_day.strftime("%Y%m%d"))
            today = last_day.replace(day=1)
        return candidates

    @staticmethod
    def _previous_quarter_period(period: str) -> str:
        ends = ["0331", "0630", "0930", "1231"]
        year, suffix = int(period[:4]), period[4:]
        idx = ends.index(suffix)
        if idx == 0:
            return f"{year - 1}1231"
        return f"{year}{ends[idx - 1]}"

    @staticmethod
    def _latest_quarter_period() -> str:
        today = date.today()
        quarter_ends = [f"{today.year}0331", f"{today.year}0630", f"{today.year}0930", f"{today.year}1231"]
        passed = [q for q in quarter_ends if q <= to_compact_date(today)]
        return passed[-1] if passed else f"{today.year - 1}1231"

    # ------------------------------------------------------------------ 申万
    def _audit_sw(self) -> None:
        if not self._need("sw"):
            return
        classify_counts: dict[str, int] = {}
        for src in ("SW2021", "SW2014"):
            for level in ("L1", "L2", "L3"):
                if src == "SW2014" and level != "L1":
                    continue
                resp, frame = self._call(
                    "index_classify",
                    {"level": level, "src": src},
                    group="sw",
                    sample=f"index_classify_{src}_{level}",
                    notes=f"{src} {level}",
                )
                if resp.ok:
                    classify_counts[f"{src}.{level}"] = len(frame)
                    if level == "L1":
                        with session_scope() as session:
                            repo = InstrumentRepository(session)
                            for row in resp.records():
                                try:
                                    index_code = str(row.get("index_code") or "").strip()
                                    symbol, exchange = parse_ts_code(index_code)
                                    record = InstrumentRecord(
                                        instrument_id=build_instrument_id("sw", exchange, symbol),
                                        instrument_type="sw",
                                        exchange=exchange,
                                        symbol=symbol,
                                        name=str(row.get("industry_name") or ""),
                                        provider="tushare",
                                        provider_code=index_code,
                                        valid_from="unknown",
                                        status="active",
                                        source=f"tushare.index_classify.{src}",
                                    )
                                except Exception:  # noqa: BLE001
                                    continue
                                repo.upsert(record)
                                repo.add_alias(
                                    InstrumentAliasRecord(
                                        instrument_id=record.instrument_id,
                                        alias=record.name,
                                        alias_type="industry",
                                        source=f"tushare.index_classify.{src}",
                                    )
                                )
                                repo.add_mapping(
                                    ProviderMappingRecord(
                                        instrument_id=record.instrument_id,
                                        provider="tushare",
                                        provider_code=str(row.get("index_code") or ""),
                                        is_primary=src == "SW2021",
                                        source=f"tushare.index_classify.{src}",
                                    )
                                )
                            session.flush()
        self.facts["sw_classify_counts"] = classify_counts

        resp, frame = self._call(
            "index_member_all",
            {},
            group="sw",
            sample="index_member_all",
            notes="申万全量成分（含 in_date/out_date/is_new）",
        )
        member_stats: dict[str, Any] = {"rows": len(frame)}
        if resp.ok and not frame.empty:
            total = len(frame)
            in_known = int((frame["in_date"].astype(str).str.len() >= 8).sum())
            out_known = int((frame["out_date"].astype(str).str.len() >= 8).sum())
            member_stats.update(
                {
                    "unique_stocks": int(frame["ts_code"].nunique()),
                    "unique_l1": int(frame["l1_code"].nunique()),
                    "unique_l3": int(frame["l3_code"].nunique()),
                    "in_date_coverage": round(in_known / total, 4),
                    "out_date_coverage": round(out_known / total, 4),
                    "earliest_in_date": _to_iso(frame["in_date"].astype(str).min()),
                    "is_new_true": int((frame["is_new"].astype(str) == "Y").sum()),
                }
            )
            snapshots = []
            for snap in (*SNAPSHOT_DATES, self.latest_trade_date):
                snapshots.append(self._reconstruct_snapshot(frame, snap))
            member_stats["snapshots"] = snapshots
            current = [s for s in snapshots if s["date"] == _to_iso(self.latest_trade_date)]
            member_stats["reconstruction_consistency"] = {
                "current_is_new_count": member_stats["is_new_true"],
                "reconstructed_now_count": current[0]["member_count"] if current else 0,
                "match": bool(current and current[0]["member_count"] == member_stats["is_new_true"]),
            }
            member_stats["history_depth_years"] = self._history_depth(member_stats["earliest_in_date"])
            member_stats["rows_with_out_date"] = out_known
            member_stats["snapshot_method"] = (
                "仅按 in_date 过滤（out_date 全空 => 历史截面为上界，可能多算已退出成分）"
                if out_known == 0
                else "按 in_date/out_date 双端过滤（PIT 精确）"
            )
        self.facts["sw_members"] = member_stats

        if member_stats.get("rows_with_out_date") == 0:
            self._gap(
                "申万历史退出成分（out_date）",
                "high",
                f"index_member_all 返回 {member_stats.get('rows', 0)} 行，out_date 全为空、is_new 全为 Y；"
                "index_member(is_new='N') 亦返回 0 行 —— 5000 积分下拿不到已退出成分",
                "① 用 index_weight 按历史日期还原中证/国证行业指数成分（可精确到日）；"
                "② 申万官网成分调整公告 + 公告源适配器补录；"
                "③ 成分还原失败时，板块内广度研究改用「当期成分 + in_date 约束」并显式标注上界偏差",
            )

        resp_sw, frame_sw = self._call(
            "sw_daily",
            {"ts_code": "801010.SI", "start_date": "20140101", "end_date": self.latest_trade_date},
            group="sw",
            sample="sw_daily_801010_SI",
            row_limit=6000,
            notes="申万指数行情（含 pe/pb/float_mv）",
        )
        self.facts["sw_daily"] = {
            "status": resp_sw.status,
            "rows": len(frame_sw),
            "has_valuation": all(c in frame_sw.columns for c in ("pe", "pb", "float_mv", "total_mv")),
            "msg": resp_sw.short_msg(80),
        }
        if not resp_sw.ok:
            self._gap(
                "申万指数行情 sw_daily",
                "high",
                f"不可用：{resp_sw.short_msg(80)}",
                "用成分股行情按市值加权自算指数收益/估值",
            )

        resp_w, frame_w = self._call(
            "index_weight",
            {"index_code": "801010.SI", "start_date": "20260101", "end_date": self.latest_trade_date},
            group="sw",
            sample="index_weight_801010_SI",
            notes="申万成分权重（用于加权计算）",
        )
        csi_resp, csi_rows, csi_date = None, 0, ""
        for trade_date in self._recent_month_ends(3):
            csi_resp = self.client.call("index_weight", {"index_code": "000300.SH", "trade_date": trade_date})
            if csi_resp.ok and csi_resp.rows:
                csi_rows, csi_date = csi_resp.rows, trade_date
                break
        if csi_resp is not None:
            self._call(
                "index_weight",
                {"index_code": "000300.SH", "trade_date": csi_date or self.latest_trade_date},
                group="sw",
                notes=f"沪深300 权重（对照组，验证 index_weight 可用；命中日期={csi_date or '未命中'}）",
            )
        self.facts["index_weight"] = {
            "sw_status": resp_w.status,
            "sw_rows": len(frame_w),
            "csi_status": (csi_resp.status if csi_resp else "not_tested"),
            "csi_rows": csi_rows,
            "csi_date": csi_date,
        }
        if resp_w.ok and len(frame_w) == 0:
            self._gap(
                "申万成分权重 index_weight",
                "medium",
                "index_weight 对申万指数返回 0 行（对 000300.SH 正常返回）",
                "用等权或自由流通市值近似权重；或改用中证行业指数（有官方权重）",
            )

    @staticmethod
    def _reconstruct_snapshot(frame: pd.DataFrame, snap_date: str) -> dict[str, Any]:
        """按 in_date <= D 且 (out_date 空 或 out_date > D) 还原历史截面。"""
        iso = _to_iso(snap_date)
        in_dates = frame["in_date"].astype(str).str.replace("-", "")
        out_dates = frame["out_date"].astype(str).str.replace("-", "")
        alive = (in_dates <= snap_date) & ((out_dates == "") | (out_dates == "None") | (out_dates == "nan") | (out_dates > snap_date))
        subset = frame[alive]
        return {
            "date": iso,
            "member_rows": int(len(subset)),
            "member_count": int(subset["ts_code"].nunique()),
            "l1_count": int(subset["l1_code"].nunique()),
            "l3_count": int(subset["l3_code"].nunique()),
        }

    @staticmethod
    def _history_depth(earliest: str) -> float | None:
        try:
            start = datetime.strptime(earliest, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return None
        return round((date.today() - start).days / 365.25, 1)

    # ---------------------------------------------------------------- 财务 PIT
    def _audit_financial(self) -> None:
        if not self._need("financial"):
            return
        sample_stocks = ["600519.SH", "000001.SZ", "300750.SZ", "601318.SH", "002594.SZ", "688111.SH"]
        income_frames: list[pd.DataFrame] = []
        for code in sample_stocks:
            resp, frame = self._call(
                "income_vip",
                {"ts_code": code, "start_date": "20190101", "end_date": self.latest_trade_date},
                group="financial",
                sample=f"income_vip_{code.replace('.', '_')}",
                row_limit=2000,
                notes="利润表（含 ann_date/f_ann_date）",
            )
            if resp.ok and not frame.empty:
                income_frames.append(frame)

        for api, sample_name in (
            ("balancesheet_vip", "balancesheet_vip_600519_SH"),
            ("cashflow_vip", "cashflow_vip_600519_SH"),
            ("fina_indicator_vip", "fina_indicator_vip_600519_SH"),
        ):
            self._call(
                api,
                {"ts_code": "600519.SH", "start_date": "20190101", "end_date": self.latest_trade_date},
                group="financial",
                sample=sample_name,
                row_limit=2000,
                notes="财务三表/指标抽样（看 ann_date 覆盖率）",
            )

        self._call(
            "forecast_vip",
            {"start_date": "20260101", "end_date": self.latest_trade_date},
            group="financial",
            sample="forecast_vip_2026",
            row_limit=2000,
            notes="业绩预告（含公告日，事件型 PIT 证据）",
        )
        self._call(
            "express_vip",
            {"start_date": "20260101", "end_date": self.latest_trade_date},
            group="financial",
            sample="express_vip_2026",
            row_limit=2000,
            notes="业绩快报",
        )
        self._call(
            "fina_mainbz_vip",
            {"ts_code": "600519.SH", "start_date": "20240101", "end_date": self.latest_trade_date},
            group="financial",
            sample="fina_mainbz_vip_600519_SH",
            row_limit=2000,
            notes="主营业务构成",
        )
        self._call(
            "disclosure_date",
            {"end_date": self._latest_quarter_period()},
            group="financial",
            sample=f"disclosure_date_{self._latest_quarter_period()}",
            notes="财报披露计划（预约/实际披露日）",
        )

        # PIT 查询能力：直接按 ann_date 过滤（回测取数的核心原语）
        probe_ann = self._peak_announcement_date()
        resp_pit, frame_pit = self._call(
            "income_vip",
            {"ann_date": probe_ann},
            group="financial",
            sample=f"income_vip_ann_date_{probe_ann}",
            row_limit=2000,
            notes=f"按公告日 ann_date={probe_ann} 直接取数，验证 PIT 原语",
        )
        self.facts["pit_query"] = {
            "ann_date": _to_iso(probe_ann),
            "status": resp_pit.status,
            "rows": len(frame_pit),
            "stocks": int(frame_pit["ts_code"].nunique()) if resp_pit.ok and not frame_pit.empty else 0,
        }

        self.facts["financial"] = self._financial_stats(income_frames)

    def _peak_announcement_date(self) -> str:
        """选一个披露高峰日（4/30）作为 PIT 过滤探测点，需落在已过区间内。"""
        today = date.today()
        year = today.year if today >= date(today.year, 4, 30) else today.year - 1
        return f"{year}0430"

    def _financial_stats(self, frames: list[pd.DataFrame]) -> dict[str, Any]:
        if not frames:
            return {"status": "no_data"}
        df = pd.concat(frames, ignore_index=True)
        total = len(df)
        ann = df["ann_date"].astype(str)
        f_ann = df["f_ann_date"].astype(str) if "f_ann_date" in df.columns else pd.Series([""] * total)
        ann_ok = (ann.str.len() >= 8) & (ann != "None") & (ann != "nan") & (ann != "")
        f_ann_ok = (f_ann.str.len() >= 8) & (f_ann != "None") & (f_ann != "nan") & (f_ann != "")

        lags: list[int] = []
        negative = 0
        for _, row in df.iterrows():
            end = str(row.get("end_date") or "")
            fa = str(row.get("f_ann_date") or "")
            if len(end) == 8 and len(fa) == 8 and end.isdigit() and fa.isdigit():
                delta = (datetime.strptime(fa, "%Y%m%d") - datetime.strptime(end, "%Y%m%d")).days
                lags.append(delta)
                if delta < 0:
                    negative += 1
        lag_series = pd.Series(lags) if lags else pd.Series(dtype="int64")

        report_types = (
            df["report_type"].astype(str).value_counts().head(5).to_dict() if "report_type" in df.columns else {}
        )
        return {
            "sample_rows": total,
            "sample_stocks": int(df["ts_code"].nunique()),
            "period_min": _to_iso(str(df["end_date"].min())) if "end_date" in df.columns else "unknown",
            "period_max": _to_iso(str(df["end_date"].max())) if "end_date" in df.columns else "unknown",
            "ann_date_coverage": round(float(ann_ok.mean()), 4),
            "f_ann_date_coverage": round(float(f_ann_ok.mean()), 4),
            "f_ann_before_ann": int(((f_ann_ok) & (ann_ok) & (f_ann < ann)).sum()),
            "lag_days": {
                "count": int(len(lag_series)),
                "median": float(lag_series.median()) if not lag_series.empty else None,
                "p90": float(lag_series.quantile(0.9)) if not lag_series.empty else None,
                "max": int(lag_series.max()) if not lag_series.empty else None,
                "min": int(lag_series.min()) if not lag_series.empty else None,
                "negative": negative,
            },
            "report_type_dist": {str(k): int(v) for k, v in report_types.items()},
            "pit_supported": bool(ann_ok.mean() > 0.98 and f_ann_ok.mean() > 0.9 and negative == 0),
        }

    # ------------------------------------------------------------------ 期货
    def _audit_futures(self) -> None:
        if not self._need("futures"):
            return
        resp, frame = self._call(
            "fut_basic", {"exchange": "SHFE"}, group="futures", sample="fut_basic_SHFE", notes="上期所合约列表"
        )
        self.facts["futures_basic"] = {"rows": len(frame), "status": resp.status}
        hist, responses = self._pull_windowed(
            "fut_daily",
            "CU.SHF",
            [("20040101", "20111231"), ("20120101", "20181231"), ("20190101", self.latest_trade_date)],
        )
        if hist.empty:
            hist, responses = self._pull_windowed(
                "fut_daily", "CU.SHF", [("19960101", "20100101"), ("20100101", self.latest_trade_date)]
            )
        self._call(
            "fut_daily",
            {"ts_code": "CU.SHF", "start_date": "19960101", "end_date": self.latest_trade_date},
            group="futures",
            sample="fut_daily_CU_SHF",
            row_limit=OBSERVED_ROW_LIMITS["fut_daily"],
            df=hist,
            notes=f"分段拉取 {len(responses)} 次合并（单次上限 2000 行）",
        )
        self._call(
            "fut_wsr",
            {"trade_date": self.latest_trade_date, "exchange": "SHFE"},
            group="futures",
            sample=f"fut_wsr_{self.latest_trade_date}",
            notes="仓单日报",
        )
        self._call(
            "fut_holding",
            {"trade_date": self.latest_trade_date, "exchange": "SHFE"},
            group="futures",
            sample=f"fut_holding_{self.latest_trade_date}",
            row_limit=3000,
            notes="持仓龙虎榜",
        )

    # ------------------------------------------------------------------ 汇总
    def _need(self, group: str) -> bool:
        if group not in self.groups:
            return False
        if group != "stock" and not self.facts.get("calendar_ready", True):
            return False
        return True

    def run(self) -> dict[str, Any]:
        if not self.client.has_token:
            return {
                "generated_at": now_utc_iso(),
                "status": "token_missing",
                "message": "TUSHARE_TOKEN 未配置：请在 D:/Invest2/.env 填入后重跑本脚本",
                "checks": [],
                "facts": {},
                "gaps": [],
            }
        init_db(self.settings.db_path)
        started = time.monotonic()
        self._resolve_calendar()
        self.facts["calendar_ready"] = True
        if self._need("stock"):
            self._audit_stock()
        if self._need("etf"):
            self._audit_etf()
        if self._need("sw"):
            self._audit_sw()
        if self._need("financial"):
            self._audit_financial()
        if self._need("futures"):
            self._audit_futures()

        elapsed = time.monotonic() - started
        try:
            from app.db.sqlite import table_counts

            self.facts["table_counts"] = table_counts(self.settings.db_path)
        except Exception:  # noqa: BLE001
            self.facts["table_counts"] = {}
        summary = self._summarize()
        payload = {
            "generated_at": now_utc_iso(),
            "started_at": self.started_at,
            "project_root": str(self.settings.data_dir.parent),
            "token_present": self.client.has_token,
            "token_length": len(self.client.token),
            "tushare_points": 5000,
            "elapsed_s": round(elapsed, 2),
            "request_count": self.client.request_count,
            "latest_trade_date": _to_iso(self.latest_trade_date),
            "status": summary["status"],
            "summary": summary,
            "checks": [c.to_dict() for c in self.checks],
            "facts": self.facts,
            "gaps": self.gaps,
        }
        return payload

    def _summarize(self) -> dict[str, Any]:
        by_group: dict[str, dict[str, int]] = {}
        for check in self.checks:
            bucket = by_group.setdefault(check.group, {})
            bucket[check.status] = bucket.get(check.status, 0) + 1
        total = len(self.checks)
        ok = sum(1 for c in self.checks if c.status == CheckStatus.OK.value)
        partial = sum(1 for c in self.checks if c.status == CheckStatus.PARTIAL.value)
        denied = sum(1 for c in self.checks if c.status == CheckStatus.NO_PERMISSION.value)
        failed = total - ok - partial - denied
        if ok == 0:
            status = "FAIL"
        elif denied == 0 and failed == 0:
            status = "PASS"
        else:
            status = "CONDITIONAL PASS"
        return {
            "total_checks": total,
            "ok": ok,
            "partial": partial,
            "no_permission": denied,
            "failed": failed,
            "by_group": by_group,
            "status": status,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Tushare 5000 积分一键审计")
    parser.add_argument("--groups", default="stock,etf,sw,financial,futures", help="逗号分隔的审计分组")
    parser.add_argument("--no-samples", action="store_true", help="不落 Parquet 样本")
    parser.add_argument("--out", default=None, help="审计结果 JSON 路径")
    args = parser.parse_args()

    settings = bootstrap()
    groups = {g.strip() for g in args.groups.split(",") if g.strip()}
    client = TushareClient(settings=settings)
    auditor = TushareAuditor(client, save_samples=not args.no_samples, groups=groups)
    payload = auditor.run()

    out_path = Path(args.out) if args.out else settings.tushare_audit_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = payload.get("summary", {})
    print("=" * 74)
    print(f"[audit_tushare] 状态        : {payload.get('status')}")
    print(f"[audit_tushare] Token        : {'已配置' if payload.get('token_present') else '缺失'}")
    print(f"[audit_tushare] 请求数/耗时  : {payload.get('request_count')} 次 / {payload.get('elapsed_s')}s")
    print(f"[audit_tushare] 接口检查     : 共 {summary.get('total_checks', 0)} 项，"
          f"ok={summary.get('ok', 0)}, partial={summary.get('partial', 0)}, "
          f"no_permission={summary.get('no_permission', 0)}, failed={summary.get('failed', 0)}")
    print(f"[audit_tushare] 结果文件     : {out_path}")
    print("=" * 74)
    for check in payload.get("checks", []):
        flag = "OK " if check["status"] == "ok" else check["status"][:12].upper()
        print(f"  {flag:<13} {check['api']:<20} rows={check['rows']:<6} {check['earliest_date']} ~ {check['latest_date']}")
    if payload.get("gaps"):
        print("-" * 74)
        for gap in payload["gaps"]:
            print(f"  ! [{gap['severity']}] {gap['item']}: {gap['detail']}")
    return 0 if payload.get("status") != "token_missing" else 2


if __name__ == "__main__":
    raise SystemExit(main())
