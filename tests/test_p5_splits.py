"""P5 切分与防泄露：段边界、walk-forward 无前视、OOS 守卫、三档判定。"""

from __future__ import annotations

import pandas as pd
import pytest

from app.research.splits import (
    BONFERRONI_ALPHA,
    EVAL_START,
    IS1_END,
    IS2_START,
    IS_END,
    OOSLeakError,
    OOS_START,
    RANDOM_SEED_COUNT,
    SEGMENTS,
    VERDICT_CONTINUE,
    VERDICT_DOWNGRADE,
    VERDICT_REJECT,
    assert_screening_scope,
    clip,
    decide_route,
    is_only,
    walk_forward_windows,
)


def _dates() -> list[str]:
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-06-03", "2026-11-25")]


class TestSegments:
    def test_segments_are_adjacent_and_disjoint(self):
        assert SEGMENTS["IS1"][1] < SEGMENTS["IS2"][0]
        assert SEGMENTS["IS2"][1] < SEGMENTS["OOS"][0]
        assert SEGMENTS["IS"] == (SEGMENTS["IS1"][0], SEGMENTS["IS2"][1])
        assert SEGMENTS["OOS"][0] == OOS_START
        assert SEGMENTS["IS"][1] == IS_END == "2024-06-30"

    def test_is_end_is_before_oos_start(self):
        assert IS_END < OOS_START

    def test_eval_start_matches_p4(self):
        assert EVAL_START == "2020-01-02"

    def test_bonferroni_alpha(self):
        assert BONFERRONI_ALPHA == pytest.approx(0.05 / 6)
        assert RANDOM_SEED_COUNT == 1000


class TestOOSGuard:
    def test_clip_removes_oos(self):
        df = pd.DataFrame({"trade_date": ["2023-06-01", "2024-08-01", "2026-01-01"]})
        out = clip(df, "IS")
        assert list(out["trade_date"]) == ["2023-06-01"]

    def test_assert_raises_on_oos(self):
        df = pd.DataFrame({"trade_date": ["2023-06-01", "2024-08-01"]})
        with pytest.raises(OOSLeakError):
            assert_screening_scope(df, purpose="单测")

    def test_assert_passes_within_is(self):
        df = pd.DataFrame({"trade_date": ["2020-01-02", IS_END]})
        assert_screening_scope(df, purpose="单测")  # 不抛

    def test_is_only_clips_then_passes(self):
        df = pd.DataFrame({"trade_date": ["2023-01-03", "2025-05-05"]})
        out = is_only(df, purpose="单测")
        assert out["trade_date"].max() <= IS_END

    def test_empty_frame_is_safe(self):
        assert_screening_scope(pd.DataFrame(), purpose="空表")


class TestWalkForward:
    @pytest.fixture(scope="class")
    def windows(self):
        return walk_forward_windows(_dates())

    def test_has_windows(self, windows):
        assert len(windows) >= 12

    def test_no_lookahead_train_ends_before_hold(self, windows):
        for w in windows:
            assert w.train_end < w.hold_start, f"窗口 {w.index} 训练窗越过了持有窗"

    def test_train_window_is_24_months(self, windows):
        for w in windows:
            span = (pd.Timestamp(w.train_end) - pd.Timestamp(w.train_start)).days
            assert 660 <= span <= 760, f"窗口 {w.index} 训练窗 {span} 天，偏离 24 个月"

    def test_hold_window_is_3_months(self, windows):
        for w in windows:
            span = (pd.Timestamp(w.hold_end) - pd.Timestamp(w.hold_start)).days
            if w.partial:
                # 末窗被数据末日截断，只断言它确实被标记为 partial
                assert span < 60, f"窗口 {w.index} 被标记 partial 却满 3 个月"
                continue
            assert 60 <= span <= 100, f"窗口 {w.index} 持有窗 {span} 天，偏离 3 个月"

    def test_only_last_window_can_be_partial(self, windows):
        partial = [w.index for w in windows if w.partial]
        assert all(i == len(windows) - 1 for i in partial)

    def test_windows_are_ordered_and_non_overlapping(self, windows):
        for a, b in zip(windows, windows[1:]):
            assert a.hold_start < b.hold_start
            assert a.hold_end < b.hold_start

    def test_oos_flag_matches_date(self, windows):
        for w in windows:
            assert w.oos == (w.hold_start >= OOS_START)

    def test_first_window_starts_at_eval_start(self, windows):
        assert windows[0].train_start == EVAL_START

    def test_no_future_dates_in_hold(self, windows):
        last = _dates()[-1]
        assert all(w.hold_end <= last for w in windows)


class TestVerdict:
    def test_all_pass_is_continue(self):
        d = decide_route(oos_beat_random=True, oos_beat_equal=True,
                         wf_beat_random=True, wf_beat_equal=True)
        assert d["verdict"] == VERDICT_CONTINUE

    def test_only_one_side_is_downgrade(self):
        d = decide_route(oos_beat_random=True, oos_beat_equal=True,
                         wf_beat_random=False, wf_beat_equal=False)
        assert d["verdict"] == VERDICT_DOWNGRADE

    def test_none_is_reject(self):
        d = decide_route(oos_beat_random=False, oos_beat_equal=False,
                         wf_beat_random=True, wf_beat_equal=False)
        assert d["verdict"] == VERDICT_REJECT

    def test_partial_within_one_side_still_rejects(self):
        """同一条证据里只满足一条（跑赢随机但没跑赢等权）——正是 P4 的坑，不算通过。"""
        d = decide_route(oos_beat_random=True, oos_beat_equal=False,
                         wf_beat_random=True, wf_beat_equal=False)
        assert d["verdict"] == VERDICT_REJECT
        assert d["oos"]["pass"] is False and d["walk_forward"]["pass"] is False

    def test_criteria_carried_in_verdict(self):
        d = decide_route(oos_beat_random=False, oos_beat_equal=False,
                         wf_beat_random=False, wf_beat_equal=False)
        assert d["criteria"]["random_percentile"] == 99.2
        assert d["criteria"]["random_seeds"] == 1000
