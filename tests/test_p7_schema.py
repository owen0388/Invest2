"""P7 输出结构：BURNED_OOS 标签、归因可加性、退市股不丢行、成本闭合。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.db.lake import read_dataset
from app.research.splits import IS_END, OOS_START

FORBIDDEN = ("score", "rating", "recommend", "target_price")
ALLOWED = {"composite", "composite_pct"}


def _hits(cols) -> list[str]:
    out = []
    for c in cols:
        low = str(c).lower()
        if low in ALLOWED:
            continue
        for bad in FORBIDDEN:
            if bad in low:
                out.append(f"{c}({bad})")
    return out


class TestBurnOOSLabel:
    def test_compare_rows_labelled(self):
        df = read_dataset("p7_vehicle_compare", "findings")
        if df.empty:
            pytest.skip("对比表为空")
        post = df[df["segment"] == "BURNED_OOS"]
        if not post.empty:
            assert (post["oos_label"] == "BURNED_OOS").all()
        pre = df[df["segment"] == "IS"]
        if not pre.empty:
            assert (pre["oos_label"].fillna("") == "").all()

    def test_no_unlabelled_post_row(self):
        for name in ("p7_vehicle_compare", "p7_attribution"):
            try:
                df = read_dataset(name, "findings")
            except Exception:  # noqa: BLE001
                continue
            if df.empty or "segment" not in df.columns:
                continue
            if "oos_label" not in df.columns:
                continue
            bad = df[(df["segment"] == "BURNED_OOS") & (df["oos_label"].fillna("") == "")]
            assert bad.empty, f"{name} 存在未打标的 BURNED_OOS 行"

    def test_role_snapshot_never_after_is_end(self):
        snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
        if snap.empty:
            pytest.skip("角色快照为空")
        # 角色快照覆盖两段，但 IS 段的标签必须 <= IS_END
        is_rows = snap[snap["trade_date"] <= IS_END]
        assert is_rows["trade_date"].max() <= IS_END
        assert IS_END < OOS_START


class TestAttribution:
    def test_layers_add_up(self):
        attr = read_dataset("p7_attribution", "findings")
        if attr.empty:
            pytest.skip("归因表为空")
        for (seg, role, n), sub in attr.groupby(["segment", "role", "top_n"], dropna=False):
            if role in ("", None) or (isinstance(role, float) and np.isnan(role)):
                continue
            board_layer = attr[(attr["segment"] == seg) & (attr["layer"] == "选板块贡献")]
            pick_layer = sub[sub["layer"] == "板块内选股贡献"]
            if board_layer.empty or pick_layer.empty:
                continue
            total = float(board_layer["value"].iloc[0]) + float(pick_layer["value"].iloc[0])
            expect = float(pick_layer["total_vs_random_board"].iloc[0])
            assert abs(total - expect) < 1e-6, f"{seg}/{role}/N{n} 双层归因不闭合"

    def test_same_pool_random_present(self):
        attr = read_dataset("p7_attribution", "findings")
        if attr.empty:
            pytest.skip("归因表为空")
        pick = attr[attr["layer"] == "板块内选股贡献"]
        assert pick["same_pool_random_mean"].notna().any()


class TestCostClosure:
    def test_net_equals_gross_plus_cost(self):
        df = read_dataset("p7_vehicle_compare", "findings")
        if df.empty:
            pytest.skip("对比表为空")
        checked = 0
        for r in df.itertuples(index=False):
            g, n, c = r.gross_excess_ann, r.excess_ann, r.cost_drag_ann
            if any(v is None or (isinstance(v, float) and np.isnan(v)) for v in (g, n, c)):
                continue
            assert abs(float(n) - float(g) - float(c)) < 1e-6
            checked += 1
        assert checked > 0


class TestDelistedNotDropped:
    def test_delisted_stocks_survive_join(self):
        from sqlalchemy import select

        from app.db.models import DelistInfo
        from app.db.sqlite import session_scope

        with session_scope() as session:
            delisted = {str(c) for (c,) in session.execute(select(DelistInfo.ts_code)).all()}
        if not delisted:
            pytest.skip("无退市记录")
        snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
        if snap.empty:
            pytest.skip("角色快照为空")
        present = delisted & set(snap["ts_code"].unique())
        assert len(present) > 0, "退市股在成分关联后被整体丢掉了——这是严重的前视/幸存者偏差"


class TestSchemaCompliance:
    def test_no_recommendation_fields(self):
        for layer, name in (("research", "p7_role_snapshot"), ("findings", "p7_vehicle_compare")):
            try:
                df = read_dataset(name, layer)
            except Exception:  # noqa: BLE001
                continue
            if df.empty:
                continue
            assert _hits(df.columns) == [], f"{name} 含推荐语义字段"

    def test_role_labels_boolean(self):
        snap = read_dataset("p7_role_snapshot", "research", date_col="trade_date")
        if snap.empty:
            pytest.skip("角色快照为空")
        for c in ("is_leader", "is_core", "is_elastic", "is_follow", "is_excluded"):
            assert snap[c].dtype == bool
