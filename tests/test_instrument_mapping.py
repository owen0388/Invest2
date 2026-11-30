"""instrument_id 生成/解析 与四表映射的单元测试。"""

from __future__ import annotations

import pytest

from app.core.instrument_id import (
    build_instrument_id,
    infer_exchange_from_symbol,
    instrument_id_from_tushare,
    parse_instrument_id,
    parse_ts_code,
    theme_instrument_id,
    validate_instrument_id,
)
from app.db.repositories import InstrumentRepository
from app.schemas.instrument import (
    HistoryEventRecord,
    InstrumentAliasRecord,
    InstrumentRecord,
    ProviderMappingRecord,
)


class TestInstrumentIdBuilding:
    def test_stock_id_from_ts_code(self):
        assert instrument_id_from_tushare("600000.SH", "stock") == "stock:SSE:600000"

    def test_szse_and_bse(self):
        assert instrument_id_from_tushare("000001.SZ", "stock") == "stock:SZSE:000001"
        assert instrument_id_from_tushare("430047.BJ", "stock") == "stock:BSE:430047"

    def test_etf_and_index(self):
        assert instrument_id_from_tushare("510300.SH", "etf") == "etf:SSE:510300"
        assert instrument_id_from_tushare("000300.SH", "index") == "index:SSE:000300"

    def test_sw_and_future(self):
        assert instrument_id_from_tushare("801010.SI", "sw") == "sw:SW:801010"
        assert instrument_id_from_tushare("CU2412.SHF", "future") == "future:SHFE:CU2412"

    def test_theme_slug(self):
        assert theme_instrument_id("AI 算力 / 液冷") == "theme:USR:AI"

    def test_roundtrip_parse(self):
        iid = build_instrument_id("stock", "sse", "600000")
        assert parse_instrument_id(iid) == ("stock", "SSE", "600000")

    @pytest.mark.parametrize("bad", ["stock:SSE", "bond:SSE:110022", "stock:sse:600000", "", "stock:SSE:  "])
    def test_invalid_ids_rejected(self, bad):
        assert validate_instrument_id(bad) is False

    def test_unknown_suffix_kept_but_flagged(self):
        symbol, exchange = parse_ts_code("123456.XX")
        assert symbol == "123456"
        assert exchange == "XX"

    def test_empty_ts_code_raises(self):
        with pytest.raises(ValueError):
            parse_ts_code("")

    @pytest.mark.parametrize(
        "symbol,expected",
        [("600000", "SSE"), ("688981", "SSE"), ("000001", "SZSE"), ("300750", "SZSE"), ("430047", "BSE")],
    )
    def test_infer_exchange(self, symbol, expected):
        assert infer_exchange_from_symbol(symbol) == expected


class TestInstrumentRepository:
    def test_from_tushare_row_and_resolve(self, session):
        repo = InstrumentRepository(session)
        row = {"ts_code": "600519.SH", "symbol": "600519", "name": "贵州茅台", "list_date": "20010827"}
        record = InstrumentRecord.from_tushare(
            row, instrument_type="stock", provider="tushare", source="test.stock_basic"
        )
        assert record.instrument_id == "stock:SSE:600519"
        assert record.valid_from == "2001-08-27"

        repo.upsert(record)
        repo.add_alias(
            InstrumentAliasRecord(
                instrument_id=record.instrument_id, alias="贵州茅台", alias_type="name", source="test"
            )
        )
        repo.add_mapping(
            ProviderMappingRecord(
                instrument_id=record.instrument_id,
                provider="tushare",
                provider_code="600519.SH",
                is_primary=True,
                source="test",
            )
        )
        repo.add_history_event(
            HistoryEventRecord(
                instrument_id=record.instrument_id,
                event_type="rename",
                effective_date="2015-01-01",
                old_value="贵州茅台酒",
                new_value="贵州茅台",
                source="test",
            )
        )
        session.flush()

        assert repo.resolve("tushare", "600519.SH") == "stock:SSE:600519"
        assert repo.get("stock:SSE:600519").name == "贵州茅台"
        assert repo.count() == 1

        # 幂等：重复写入不新增行
        repo.upsert(record)
        repo.add_alias(
            InstrumentAliasRecord(
                instrument_id=record.instrument_id, alias="贵州茅台", alias_type="name", source="test"
            )
        )
        session.flush()
        assert repo.count() == 1

    def test_upsert_updates_status_and_keeps_identity(self, session):
        repo = InstrumentRepository(session)
        base = dict(
            instrument_id="stock:SSE:600001",
            instrument_type="stock",
            exchange="SSE",
            symbol="600001",
            provider="tushare",
            provider_code="600001.SH",
            source="test",
        )
        repo.upsert(InstrumentRecord(**base, name="某退市股", status="active"))
        repo.upsert(InstrumentRecord(**base, name="某退市股(新)", status="delisted", valid_to="2020-06-30"))
        session.flush()
        obj = repo.get("stock:SSE:600001")
        assert obj.status == "delisted"
        assert obj.valid_to == "2020-06-30"
        assert obj.name == "某退市股(新)"

    def test_name_dictionary_filters_short_names(self, session):
        repo = InstrumentRepository(session)
        for iid, name in (("stock:SSE:600000", "浦发银行"), ("sw:SW:801010", "银行"), ("stock:SZSE:000001", "平安银行")):
            repo.upsert(
                InstrumentRecord(
                    instrument_id=iid,
                    instrument_type=iid.split(":")[0],
                    exchange="SSE",
                    symbol=iid.rsplit(":", 1)[-1],
                    name=name,
                    provider="tushare",
                    provider_code=f"{iid.rsplit(':', 1)[-1]}.SH",
                    source="test",
                )
            )
        session.flush()
        dictionary = repo.name_dictionary(min_length=3)
        assert "浦发银行" in dictionary
        assert "银行" not in dictionary

    def test_unknown_time_is_not_filled_with_today(self, session):
        repo = InstrumentRepository(session)
        repo.upsert(
            InstrumentRecord(
                instrument_id="etf:SSE:510300",
                instrument_type="etf",
                exchange="SSE",
                symbol="510300",
                name="沪深300ETF",
                provider="tushare",
                provider_code="510300.SH",
                source="test",
                valid_from="",
            )
        )
        session.flush()
        assert repo.get("etf:SSE:510300").valid_from == "unknown"
