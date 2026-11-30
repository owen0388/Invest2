"""板块 → ETF 执行映射（as-of 动态生效）。

为什么必须动态：ETF 会上市、会清盘、会缩量、会换跟踪标的。用「今天的映射表」回测历史，
等于让 2020 年的策略买 2024 年才成立的基金——这是最典型也最致命的回测偏差之一。

调仓日 t 的候选 ETF 必须同时满足（P4 指令第 3 节任务 4）：

1. `list_date <= t`（首笔成交日），且已上市满 **60 个交易日**；
2. `t` 日往前 **20 个交易日均成交额 ≥ 5,000 千元**（≈500 万元/日）；
3. 持仓重叠用 **ann_date <= t 的最近一期** `etf_portfolio` 与**当期 as-of 成分**计算。
   **口径说明**：基金只披露前十大重仓，因此「板块覆盖率」分母一旦用板块成分数，
   银行 ETF 也只有 10/42≈24%，永远过不了门。这里改用**纯度**（precision）：
   `|交集| / |披露持仓数|`，即「这只 ETF 拿出来的前十大里，有多少落在该板块」，
   阈值 **0.60**；同时记录覆盖率（recall = |交集| / |板块成分数|）供审计参考。
   披露持仓少于 **5** 只的不参与判定（数据不完整）。

不满足者返回 `no_executable_etf`，该期该板块按**现金**处理（收益 0），
绝不拿别的板块的 ETF 顶上。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from ..core.logging import get_logger
from ..core.timeutil import now_utc_iso
from ..db.lake import read_dataset, read_dimension
from .adj_utils import attach_adj_factor
from ..db.sqlite import session_scope
from .members import csi_weight_frames, sw_members_asof

logger = get_logger(__name__)

MIN_LISTED_DAYS = 60
MIN_AMOUNT_20D = 5_000.0  # 千元，约 500 万元/日
MIN_PRECISION = 0.60      # 前十大中属于该板块的比例
MIN_WEIGHT_COVERAGE = 0.40  # 这些持仓合计占 ETF 净值的比例（真正的「装的是不是这个行业」）
MIN_DISCLOSED = 5
MAX_HOLDING_AGE_DAYS = 400  # 持仓快照超过 ~13 个月视为过期


@dataclass
class EtfMeta:
    ts_code: str
    name: str
    benchmark: str
    first_date: str        # 首笔成交日（= 上市日近似）
    last_date: str
    amount_ma20: dict[str, float] = field(default_factory=dict)
    fund_type: str = ""


@dataclass
class Resolution:
    board_id: str
    as_of: str
    etf_code: str | None
    reason: str
    overlap: float | None
    amount_ma20: float | None
    listed_days: int | None
    holding_end_date: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "board_id": self.board_id,
            "as_of_date": self.as_of,
            "etf_code": self.etf_code or "",
            "status": "ok" if self.etf_code else "no_executable_etf",
            "reason": self.reason,
            "overlap": self.overlap,
            "amount_ma20": self.amount_ma20,
            "listed_days": self.listed_days,
            "holding_end_date": self.holding_end_date,
        }


class EtfResolver:
    """带缓存的 as-of 解析器。一次构建，回测内反复使用。"""

    def __init__(self, universe: pd.DataFrame | None = None) -> None:
        self._meta: dict[str, EtfMeta] = {}
        self._trade_dates: list[str] = []
        self._date_index: dict[str, int] = {}
        self._holdings: dict[str, list[tuple[str, set[str]]]] = {}
        self._adj_close: pd.DataFrame | None = None
        self._board_members: dict[str, dict[str, set[str]]] = {}
        self._sw_snapshots: dict[str, dict[str, set[str]]] | None = None
        self._overlap_cache: dict[tuple[str, str, str, str], tuple[float, float]] = {}
        self._liquid: dict[str, list[str]] = {}
        self._shortlist: dict[str, list[str]] = {}
        self._resolved: dict[tuple[str, str], Resolution] = {}
        self._universe = universe
        self._loaded = False

    # ------------------------------------------------------------ 加载
    def load(self) -> "EtfResolver":
        if self._loaded:
            return self

        daily = read_dataset("etf_daily", "normalized", date_col="trade_date")
        adj = read_dataset("etf_adj_factor", "normalized", date_col="trade_date")
        if daily.empty:
            raise RuntimeError("etf_daily 为空，无法建立 ETF 映射")
        daily["close"] = pd.to_numeric(daily["close"], errors="coerce")
        daily["amount"] = pd.to_numeric(daily["amount"], errors="coerce")
        adj["adj_factor"] = pd.to_numeric(adj["adj_factor"], errors="coerce")

        # 统一走 adj_utils：左连接后按标的 ffill，只有整段无因子才兜底 1.0。
        merged = attach_adj_factor(daily, adj[["ts_code", "trade_date", "adj_factor"]])
        merged["close_adj"] = merged["close"] * merged["adj_factor"]

        self._trade_dates = sorted(merged["trade_date"].astype(str).unique())
        self._date_index = {d: i for i, d in enumerate(self._trade_dates)}

        close_pivot = merged.pivot_table(index="trade_date", columns="ts_code", values="close_adj")
        self._adj_close = close_pivot.sort_index()

        amount_pivot = merged.pivot_table(index="trade_date", columns="ts_code", values="amount").sort_index()
        amount_ma20 = amount_pivot.rolling(20, min_periods=10).mean()

        meta_rows = self._instrument_meta()
        for code, group in merged.groupby("ts_code", observed=True):
            dates = group["trade_date"].astype(str)
            info = meta_rows.get(code, {})
            name = info.get("name", "")
            benchmark = info.get("benchmark", "")
            self._meta[code] = EtfMeta(
                ts_code=code,
                name=name,
                benchmark=benchmark,
                fund_type=info.get("fund_type", ""),
                first_date=str(dates.min()),
                last_date=str(dates.max()),
                amount_ma20=amount_ma20[code].dropna().to_dict() if code in amount_ma20.columns else {},
            )

        self._load_holdings()
        self._loaded = True
        return self

    def _instrument_meta(self) -> dict[str, dict[str, str]]:
        if self._universe is not None and not self._universe.empty:
            return {
                str(r["ts_code"]): {
                    "name": str(r.get("name", "")),
                    "benchmark": str(r.get("benchmark", "")),
                    "fund_type": str(r.get("fund_type", "")),
                }
                for _, r in self._universe.iterrows()
            }
        import json

        out: dict[str, dict[str, str]] = {}
        with session_scope() as session:
            from sqlalchemy import text

            rows = session.execute(
                text("SELECT provider_code, name, extra_json FROM instrument_master WHERE instrument_type='etf'")
            ).all()
        for code, name, extra in rows:
            benchmark = ""
            fund_type = ""
            try:
                payload = json.loads(extra or "{}")
                benchmark = str(payload.get("benchmark") or "")
                fund_type = str(payload.get("fund_type") or "")
            except Exception:  # noqa: BLE001
                pass
            out[str(code)] = {"name": str(name or ""), "benchmark": benchmark, "fund_type": fund_type}
        return out

    def _load_holdings(self) -> None:
        port = read_dataset("etf_portfolio", "normalized", date_col="ann_date")
        if port.empty:
            return
        port = port[["ts_code", "ann_date", "end_date", "symbol", "stk_mkv_ratio"]].dropna(
            subset=["ts_code", "ann_date", "symbol"]
        )
        port["ann_date"] = port["ann_date"].astype(str)
        port["w"] = pd.to_numeric(port["stk_mkv_ratio"], errors="coerce").fillna(0.0)
        # 按 (fund, 公告日) 聚合为 symbol -> 占净值比；比值若明显是百分数则归一化到 0~1
        for (code, ann), group in port.groupby(["ts_code", "ann_date"], observed=True):
            weights = dict(zip(group["symbol"].astype(str), group["w"].astype(float)))
            total = sum(weights.values())
            if total > 1.5:
                weights = {k: v / 100.0 for k, v in weights.items()}
            self._holdings.setdefault(str(code), []).append((str(ann), weights))
        for code in self._holdings:
            self._holdings[code].sort(key=lambda x: x[0])

    # ------------------------------------------------------------ 板块成分
    def board_members(self, board_id: str, board_caliber: str) -> dict[str, set[str]]:
        """按快照日期索引的板块成员集合（csi 用逐期权重，sw 用 in_date 近似）。"""
        cached = self._board_members.get(board_id)
        if cached is not None:
            return cached

        if board_caliber == "csi":
            code = board_id.split(":", 1)[1]
            weights = csi_weight_frames()
            out: dict[str, set[str]] = {}
            if not weights.empty:
                sub = weights[weights["index_code"] == code]
                for day, group in sub.groupby("trade_date", observed=True):
                    out[str(day)] = set(group["con_code"].astype(str))
        else:
            out = {}
            snapshots = self._sw_snapshot_table()
            for day, by_board in snapshots.items():
                members = by_board.get(board_id)
                if members:
                    out[day] = members
        self._board_members[board_id] = out
        return out

    def _sw_snapshot_table(self) -> dict[str, dict[str, set[str]]]:
        """一次性把各季度末的申万成员按 board_id 归好，避免逐板块重复读库。"""
        if self._sw_snapshots is not None:
            return self._sw_snapshots
        table: dict[str, dict[str, set[str]]] = {}
        for day in self._quarter_dates():
            members = sw_members_asof(day)
            if members.empty:
                continue
            grouped = members.groupby("board_id", observed=True)["ts_code"].apply(lambda s: set(s.astype(str)))
            table[day] = grouped.to_dict()
        self._sw_snapshots = table
        return table

    def _quarter_dates(self) -> list[str]:
        """申万成员近似的重算日：每个季末交易日（成分变化按季度近似）。"""
        if not self._trade_dates:
            return []
        frame = pd.Series(self._trade_dates)
        quarters = pd.to_datetime(frame).dt.to_period("Q")
        return sorted(frame.groupby(quarters).max().tolist())

    def _members_asof(self, board_id: str, board_caliber: str, as_of: str) -> tuple[str | None, set[str]]:
        snaps = self.board_members(board_id, board_caliber)
        if not snaps:
            return None, set()
        eligible = [d for d in snaps if d <= as_of]
        if not eligible:
            return None, set()
        latest = max(eligible)
        return latest, snaps[latest]

    # ------------------------------------------------------------ 重叠率
    def _holdings_asof(self, etf_code: str, as_of: str) -> tuple[str | None, dict[str, float]]:
        snaps = self._holdings.get(etf_code, [])
        eligible = [s for s in snaps if s[0] <= as_of]
        if not eligible:
            return None, {}
        ann, stocks = eligible[-1]
        gap = (pd.Timestamp(as_of) - pd.Timestamp(ann)).days
        if gap > MAX_HOLDING_AGE_DAYS:
            return ann, {}  # 快照过期视为不可用
        return ann, stocks

    def _overlap_cached(
        self, board_id: str, etf_code: str, member_snap: str, ann: str, members: set[str],
        holdings: dict[str, float]
    ) -> tuple[float, float]:
        """返回**纯度**（披露持仓落在板块内的比例），按 (板块, 快照, ETF, 公告日) 缓存。

        纯度 = |交集| / |披露持仓|。这是「前十大重仓」披露口径下唯一可用的方向：
        一只银行 ETF 的前十大全是银行 → 纯度 100%；一只沪深300ETF 的前十大里只有两三只银行
        → 纯度 20~30%，不该被当成银行板块的执行工具。
        """
        key = (board_id, etf_code, member_snap, ann)
        cached = self._overlap_cache.get(key)
        if cached is not None:
            return cached
        hit = set(holdings) & members
        purity = len(hit) / max(len(holdings), 1)
        weight_cov = float(sum(holdings[s] for s in hit))
        self._overlap_cache[key] = (purity, weight_cov)
        return purity, weight_cov

    def _liquid_universe(self, as_of: str, limit: int = 420) -> list[str]:
        """按**截至 as_of** 的成交额中位数取最活跃的一批 A 股股票型 ETF。

        旧实现用全区间中位数排序：2023 年清盘的 ETF 会按它「后来才知道」的成交活跃度
        参与 2020 年的排序，属于幸存者偏差。改为只用 as_of 之前的数据。

        必须先剔除货币/债券/商品/跨境：它们的成交额常年霸榜，会把真正的行业 ETF 挤出候选面。
        """
        cached = self._liquid.get(as_of)
        if cached is not None:
            return cached
        excluded = ("货币", "债", "黄金", "原油", "商品", "QDII", "港", "纳指", "标普", "日经", "德国", "法国", "美国")
        scored = []
        for code, meta in self._meta.items():
            if not meta.amount_ma20:
                continue
            if meta.fund_type and "股票" not in meta.fund_type:
                continue
            label = f"{meta.name}{meta.benchmark}"
            if any(word in label for word in excluded):
                continue
            values = [v for d, v in meta.amount_ma20.items() if d <= as_of]
            if len(values) < 20:
                continue  # 当时还没有足够的成交历史 → 当时本来就不该进候选
            scored.append((float(np.median(values)), code))
        scored.sort(reverse=True)
        picked = [code for _, code in scored[:limit]]
        self._liquid[as_of] = picked
        return picked

    # ------------------------------------------------------------ 候选shortlist
    def _candidates_for(self, board_id: str, board_caliber: str, as_of: str) -> list[str]:
        """按**调仓日 as_of** 的成分与持仓粗筛候选 ETF，避免每个调仓日都扫全部 220 只。

        旧实现固定用 ``self._trade_dates[-1]``（全样本最后一天）做粗筛：任何在 2020-2024
        年存续、但在 2025 年前清盘的 ETF，因为在「最新日」没有持仓快照（>400 天）而在粗筛
        阶段就被清空，后续 ``resolve`` 再怎么 as-of 重算也看不到它——幸存者偏差。

        粗筛门槛放宽（纯度 ≥ 0.5 或权重覆盖 ≥ 0.3），严格判定仍在 ``resolve`` 里做。
        """
        cache_key = (board_id, as_of)
        cached = self._shortlist.get(cache_key)
        if cached is not None:
            return cached

        shortlist: list[tuple[float, str]] = []
        if as_of:
            snap, members = self._members_asof(board_id, board_caliber, as_of)
            if members:
                for code in self._liquid_universe(as_of):
                    ann, holdings = self._holdings_asof(code, as_of)
                    if not holdings:
                        continue
                    hit = set(holdings) & members
                    purity = len(hit) / len(holdings)
                    weight_cov = float(sum(holdings[s] for s in hit))
                    if purity >= 0.5 or weight_cov >= 0.3:
                        shortlist.append((weight_cov, code))
        shortlist.sort(reverse=True)
        codes = [c for _, c in shortlist[:30]]
        self._shortlist[cache_key] = codes
        return codes

    # ------------------------------------------------------------ 解析
    def resolve(self, board_id: str, board_caliber: str, as_of: str, *, top_k: int = 40) -> Resolution:
        """在 as_of 日为该板块挑一只可交易 ETF；找不到就明确返回 no_executable_etf。"""
        cache_key = (board_id, as_of)
        if cache_key in self._resolved:
            return self._resolved[cache_key]

        if not self._loaded:
            self.load()

        idx = self._date_index.get(as_of)
        if idx is None:
            res = Resolution(board_id, as_of, None, "as_of 不是交易日", None, None, None, None)
            self._resolved[cache_key] = res
            return res

        member_snap, members = self._members_asof(board_id, board_caliber, as_of)
        if not members:
            res = Resolution(board_id, as_of, None, "该板块在 as_of 日没有可用成分截面", None, None, None, None)
            self._resolved[cache_key] = res
            return res

        candidates: list[tuple[float, str, float, int, str | None, float, float]] = []
        for code in self._candidates_for(board_id, board_caliber, as_of):
            meta = self._meta.get(code)
            if meta is None:
                continue
            if meta.first_date > as_of or meta.last_date < as_of:
                continue
            listed_days = idx - self._date_index.get(meta.first_date, idx)
            if listed_days < MIN_LISTED_DAYS:
                continue
            amount = meta.amount_ma20.get(as_of)
            if amount is None or amount < MIN_AMOUNT_20D:
                continue
            ann, holdings = self._holdings_asof(code, as_of)
            if not holdings or len(holdings) < MIN_DISCLOSED:
                continue
            purity, weight_cov = self._overlap_cached(
                board_id, code, str(member_snap), str(ann), members, holdings
            )
            if purity < MIN_PRECISION or weight_cov < MIN_WEIGHT_COVERAGE:
                continue
            candidates.append((weight_cov, code, float(amount), listed_days, ann, purity, weight_cov))

        if not candidates:
            # 给出可读的原因，便于审计
            res = Resolution(board_id, as_of, None,
                             f"无 ETF 满足「上市满{MIN_LISTED_DAYS}日 + 20日均额≥{MIN_AMOUNT_20D:,.0f}千元 + 纯度≥{MIN_PRECISION:.0%}」",
                             None, None, None, None)
            self._resolved[cache_key] = res
            return res

        candidates.sort(key=lambda x: (-x[0], -x[2]))
        _, code, amount, listed_days, ann, purity, weight_cov = candidates[0]
        res = Resolution(
            board_id=board_id,
            as_of=as_of,
            etf_code=code,
            reason=(
                f"该 ETF 前十大中 {purity:.0%} 属本板块、合计占净值 {weight_cov:.0%}；"
                f"20日均额 {amount:,.0f} 千元，已上市 {listed_days} 个交易日，持仓公告日 {ann}"
            ),
            overlap=round(weight_cov, 4),
            amount_ma20=round(amount, 1),
            listed_days=listed_days,
            holding_end_date=ann,
        )
        self._resolved[cache_key] = res
        return res

    # ------------------------------------------------------------ 收益
    def return_between(self, etf_code: str, start: str, end: str) -> float | None:
        if self._adj_close is None or etf_code not in self._adj_close.columns:
            return None
        series = self._adj_close[etf_code].dropna()
        if start not in series.index or end not in series.index:
            return None
        p0, p1 = float(series.loc[start]), float(series.loc[end])
        if p0 <= 0:
            return None
        return p1 / p0 - 1.0

    def etf_name(self, code: str) -> str:
        meta = self._meta.get(code)
        return meta.name if meta else ""


def build_mapping_snapshot(as_of: str | None = None, *, persist: bool = True) -> dict[str, Any]:
    """例行刷新用：为全部板块出一张最新 as-of 映射表（仅供当日/前瞻，历史回测走动态解析）。"""
    from .boards import load_boards

    resolver = EtfResolver().load()
    as_of = as_of or (resolver._trade_dates[-1] if resolver._trade_dates else "unknown")
    boards = load_boards()
    rows = [resolver.resolve(b.board_id, b.caliber, as_of).as_dict() for b in boards]

    frame = pd.DataFrame(rows)
    if not frame.empty:
        frame["board_name"] = frame["board_id"].map({b.board_id: b.name for b in boards})
        frame["caliber"] = frame["board_id"].map({b.board_id: b.caliber for b in boards})
        frame["level"] = frame["board_id"].map({b.board_id: b.level for b in boards})
        frame["etf_name"] = frame["etf_code"].map(lambda c: resolver.etf_name(c) if c else "")
        frame["source"] = "p4.etf_map"
        frame["fetched_at"] = now_utc_iso()
        frame["year"] = int(str(as_of)[:4]) if str(as_of)[:4].isdigit() else 0
        if persist:
            from ..db.lake import upsert_year_partition

            upsert_year_partition(
                frame, "findings", "etf_board_map", pk=("as_of_date", "board_id"), source="p4.etf_map"
            )

    ok = int((frame["status"] == "ok").sum()) if not frame.empty else 0
    return {
        "status": "ok",
        "as_of": as_of,
        "rows": int(len(frame)),
        "executable": ok,
        "executable_ratio": round(ok / max(len(frame), 1), 4),
        "by_caliber": frame.groupby("caliber")["status"].apply(lambda s: int((s == "ok").sum())).to_dict()
        if not frame.empty
        else {},
    }
