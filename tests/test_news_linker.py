"""新闻实体链接（词典命中）测试。"""

from __future__ import annotations

from app.providers.news_linker import NewsLinker

DICT = {
    "浦发银行": [{"instrument_id": "stock:SSE:600000", "instrument_type": "stock", "symbol": "600000", "name": "浦发银行"}],
    "贵州茅台": [{"instrument_id": "stock:SSE:600519", "instrument_type": "stock", "symbol": "600519", "name": "贵州茅台"}],
    "银行": [{"instrument_id": "sw:SW:801780", "instrument_type": "sw", "symbol": "801780", "name": "银行"}],
    "光模块": [{"instrument_id": "theme:USR:optical_module", "instrument_type": "theme", "symbol": "OPTICAL_MODULE", "name": "光模块"}],
}


class TestNewsLinker:
    def test_match_stock_by_name(self):
        linker = NewsLinker(DICT)
        result = linker.link("贵州茅台发布三季报，营收同比增长")
        assert "贵州茅台" in result["stocks"]
        assert "stock:SSE:600519" in result["instrument_ids"]

    def test_match_stock_by_code(self):
        linker = NewsLinker(DICT)
        result = linker.link("600519 三季度净利超预期", None)
        assert "贵州茅台" in result["stocks"]

    def test_short_names_excluded(self):
        linker = NewsLinker(DICT)
        result = linker.link("银行板块午后走强")
        assert result["stocks"] == [], "两字泛词不得命中个股"

    def test_sector_and_theme_buckets(self):
        linker = NewsLinker(DICT)
        result = linker.link("光模块需求旺盛，银行板块分化")
        assert "光模块" in result["themes"]
        assert "sw:SW:801780" not in result["instrument_ids"]

    def test_no_match_returns_empty(self):
        linker = NewsLinker(DICT)
        result = linker.link("今日天气晴好", "适合出游")
        assert result == {"stocks": [], "sectors": [], "themes": [], "instrument_ids": []}

    def test_deduplicates_same_instrument(self):
        linker = NewsLinker(DICT)
        result = linker.link("贵州茅台", "贵州茅台 600519 贵州茅台")
        assert result["stocks"].count("贵州茅台") == 1

    def test_dictionary_size_reported(self):
        linker = NewsLinker(DICT)
        assert linker.dictionary_size == 3, "两字名称被过滤后剩 3 条"
