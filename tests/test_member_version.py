"""板块成员版本表差分逻辑测试（申万快照差分用模拟快照验证）。"""

from __future__ import annotations

from sqlalchemy import text

from app.db.sqlite import session_scope
from app.research.members import build_member_version, member_version_stats


def _seed_snapshot(day: str, rows: list[tuple[str, str]]) -> None:
    """rows: [(l1_code, ts_code)]"""
    with session_scope() as session:
        for l1, ts_code in rows:
            session.execute(
                text(
                    "INSERT OR REPLACE INTO sw_member_snapshot "
                    "(as_of_date, ts_code, instrument_id, name, l1_code, l1_name, l2_code, l2_name, l3_code, l3_name,"
                    " in_date, out_date, is_new, source, fetched_at) VALUES "
                    "(:d, :ts, :iid, '', :l1, '', '', '', '', '', '2014-02-21', 'unknown', 'Y', 'test', '2026-01-01')"
                ),
                {"d": day, "ts": ts_code, "iid": f"stock:SSE:{ts_code[:6]}", "l1": l1},
            )
        # 清掉别的快照日，保证用例独立
        session.execute(text("DELETE FROM sw_member_snapshot WHERE as_of_date != :d"), {"d": day})


class TestSwSnapshotDiff:
    def test_enter_and_exit_events(self, p1_env):
        _seed_snapshot("2026-11-24", [("801780.SI", "600000.SH"), ("801780.SI", "600001.SH")])
        # 第二个快照：600000 保留、600001 退出、600002 进入
        for ts_code in ("600000.SH", "600002.SH"):
            with session_scope() as session:
                session.execute(
                    text(
                        "INSERT OR REPLACE INTO sw_member_snapshot "
                        "(as_of_date, ts_code, instrument_id, name, l1_code, l1_name, l2_code, l2_name, l3_code, l3_name,"
                        " in_date, out_date, is_new, source, fetched_at) VALUES "
                        "(:d, :ts, :iid, '', '801780.SI', '', '', '', '', '', '2014-02-21', 'unknown', 'Y', 'test', '2026-01-01')"
                    ),
                    {"d": "2026-11-25", "ts": ts_code, "iid": f"stock:SSE:{ts_code[:6]}"},
                )
        result = build_member_version(p1_env.db_path)
        assert result["sw_events"] == 2, f"应为 1 enter + 1 exit，实际 {result}"

        with session_scope() as session:
            rows = session.execute(
                text("SELECT ts_code, event, effective_date, caliber FROM board_member_version WHERE caliber='sw_snapshot'")
            ).all()
        events = {(r[0], r[1]) for r in rows}
        assert ("600002.SH", "enter") in events
        assert ("600001.SH", "exit") in events
        assert ("600000.SH", "enter") not in events and ("600000.SH", "exit") not in events, "保留成员不应产生事件"
        assert {r[2] for r in rows} == {"2026-11-25"}
        assert {r[3] for r in rows} == {"sw_snapshot"}

    def test_single_snapshot_produces_no_event(self, p1_env):
        _seed_snapshot("2026-11-24", [("801780.SI", "600000.SH")])
        result = build_member_version(p1_env.db_path)
        assert result["sw_events"] == 0
        assert result["snapshot_dates"] == ["2026-11-24"]

    def test_rebuild_is_idempotent(self, p1_env):
        _seed_snapshot("2026-11-24", [("801780.SI", "600000.SH")])
        with session_scope() as session:
            session.execute(
                text(
                    "INSERT OR REPLACE INTO sw_member_snapshot "
                    "(as_of_date, ts_code, instrument_id, name, l1_code, l1_name, l2_code, l2_name, l3_code, l3_name,"
                    " in_date, out_date, is_new, source, fetched_at) VALUES "
                    "('2026-11-25','600003.SH','stock:SSE:600003','','801780.SI','','','','','','2014-02-21','unknown','Y','test','2026-01-01')"
                )
            )
        build_member_version(p1_env.db_path)
        first = member_version_stats(p1_env.db_path)["total"]
        build_member_version(p1_env.db_path)
        second = member_version_stats(p1_env.db_path)["total"]
        assert first == second == 2  # 600003 enter + 600000 exit

    def test_events_carry_provenance(self, p1_env):
        _seed_snapshot("2026-11-24", [("801780.SI", "600000.SH")])
        with session_scope() as session:
            session.execute(
                text(
                    "INSERT OR REPLACE INTO sw_member_snapshot "
                    "(as_of_date, ts_code, instrument_id, name, l1_code, l1_name, l2_code, l2_name, l3_code, l3_name,"
                    " in_date, out_date, is_new, source, fetched_at) VALUES "
                    "('2026-11-25','600004.SH','stock:SSE:600004','','801780.SI','','','','','','2014-02-21','unknown','Y','test','2026-01-01')"
                )
            )
        build_member_version(p1_env.db_path)
        with session_scope() as session:
            row = session.execute(
                text("SELECT board_id, source, snapshot_date FROM board_member_version LIMIT 1")
            ).one()
        assert row[0].startswith("sw:")
        assert row[1] == "sw_member_snapshot"
        assert row[2] == "2026-11-25"
