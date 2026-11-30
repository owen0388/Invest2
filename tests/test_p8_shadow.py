"""P8 影子账本：只增不改、幂等、与 BURNED_OOS 物理隔离。"""

from __future__ import annotations

import pytest

from app.db.lake import layer_dir, read_dataset
from app.p8 import discipline as dc
from app.p8.shadow import SHADOW_DATASET, SEGMENT, freeze


def _rows() -> "pd.DataFrame":  # noqa: F821
    try:
        return read_dataset(SHADOW_DATASET, "research", date_col="trade_date")
    except Exception:  # noqa: BLE001
        return __import__("pandas").DataFrame()


class TestFreeze:
    def test_freeze_is_idempotent(self):
        first = freeze()
        if first["status"] == "empty":
            pytest.skip("无快照可冻结")
        day = first["trade_date"]
        before = _rows()
        n_before = int((before["trade_date"].astype(str) == day).sum()) if not before.empty else 0

        second = freeze(day)
        assert second["status"] == "already_frozen"
        assert second["appended"] == 0

        after = _rows()
        n_after = int((after["trade_date"].astype(str) == day).sum())
        assert n_after == n_before, "重复冻结改动了已有记录"

    def test_rows_labelled_shadow_live(self):
        df = _rows()
        if df.empty:
            pytest.skip("账本为空")
        assert set(df["segment"].unique()) == {SEGMENT}
        # 冻结记录是上线后的现场，不应被误标成 BURNED_OOS
        assert (df["oos_label"].fillna("") == "").all()

    def test_physical_isolation(self):
        """与 P6/P7 的 BURNED_OOS 历史分区不在同一数据集目录。"""
        shadow_dir = layer_dir("research") / SHADOW_DATASET
        periods_dir = layer_dir("findings") / "p6_turnover_periods"
        assert shadow_dir.exists()
        assert shadow_dir.resolve() != periods_dir.resolve()

    def test_has_one_row_per_board(self):
        df = _rows()
        if df.empty:
            pytest.skip("账本为空")
        day = df["trade_date"].astype(str).max()
        sub = df[df["trade_date"].astype(str) == day]
        assert sub["board_id"].is_unique, "同一交易日同一板块出现多条记录"


class TestLabels:
    def test_shadow_label_constant(self):
        assert dc.SHADOW_LIVE == "SHADOW_LIVE"
        assert dc.BURNED_OOS == "BURNED_OOS"

    def test_oos_window_bounds(self):
        # 三段互斥：IS（<=2024-06-30）/ BURNED_OOS（2024-07-01~2026-11-24）/ LIVE 前瞻（>=2026-11-25）
        assert dc.oos_label("2024-06-28") == ""
        assert dc.oos_label("2024-07-01") == dc.BURNED_OOS
        assert dc.oos_label("2026-11-24") == dc.BURNED_OOS
        assert dc.oos_label("2026-11-25") == dc.LIVE_FORWARD
        assert dc.oos_label("2026-11-26") == dc.LIVE_FORWARD
        assert dc.oos_label(None) == ""

    def test_live_forward_is_not_burned_nor_is(self):
        """把新数据标成 IS 会让人以为还在样本内；标成 BURNED_OOS 又等于说不可用。"""
        assert dc.oos_label(dc.LIVE_FORWARD_START) not in ("", dc.BURNED_OOS)
