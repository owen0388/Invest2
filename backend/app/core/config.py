"""集中配置管理。

所有外部依赖（Token、目录、限流参数）只在此处读取，禁止在业务代码中散落
``os.getenv``。配置来源优先级：环境变量 > ``.env`` > 代码默认值。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/core/config.py -> backend/app/core -> backend/app -> backend -> D:/Invest2
PROJECT_ROOT: Path = Path(__file__).resolve().parents[3]
ENV_FILE: Path = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Invest 2.0"
    phase: str = "P0"
    log_level: str = "INFO"

    # ---- 数据湖 ----
    data_dir: Path = PROJECT_ROOT / "data"
    meta_db_path: Path | None = None

    # ---- Tushare ----
    tushare_token: str = ""
    tushare_api_url: str = "https://api.tushare.pro"
    tushare_rate_limit_per_min: int = Field(default=150, ge=1)
    tushare_timeout: float = 30.0
    tushare_max_retries: int = 3

    # ---- 东方财富新闻（温和采集）----
    news_request_interval: float = 4.0  # 兼容 P0 指令中的 NEWS_REQUEST_INTERVAL，作为区间中点
    news_min_interval: float = 3.0
    news_max_interval: float = 5.0
    news_daily_request_limit: int = Field(default=10, ge=1)
    news_max_pages: int = 2
    news_page_size: int = 30
    news_timeout: float = 15.0
    news_breaker_base_backoff: float = 60.0
    news_breaker_max_backoff: float = 3600.0
    news_breaker_failure_threshold: int = 1  # 403/429 视为不可恢复，立即开路
    news_list_api: str = "https://np-listapi.eastmoney.com/comm/web/getNewsByColumns"
    news_fallback_api: str = "https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_{page_size}_{page}_.html"

    # ---- HTTP ----
    http_trust_env: bool = False
    http_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )

    # ---------------------------------------------------------------- validators
    @field_validator("tushare_token", mode="before")
    @classmethod
    def _clean_token(cls, value: object) -> str:
        if value is None:
            return ""
        token = str(value).strip().strip('"').strip("'")
        # 兼容 "tushare:xxxx" 形式的密钥文件内容
        if token.lower().startswith("tushare:"):
            token = token.split(":", 1)[1].strip()
        return token

    @model_validator(mode="after")
    def _derive_interval_range(self) -> "Settings":
        """若只配置了 NEWS_REQUEST_INTERVAL，则派生出 ±1s 的随机区间。"""
        if self.news_request_interval and (self.news_min_interval, self.news_max_interval) == (3.0, 5.0):
            if abs(self.news_request_interval - 4.0) > 1e-9:
                object.__setattr__(self, "news_min_interval", max(0.0, self.news_request_interval - 1.0))
                object.__setattr__(self, "news_max_interval", self.news_request_interval + 1.0)
        if self.news_max_interval < self.news_min_interval:
            object.__setattr__(self, "news_max_interval", self.news_min_interval)
        return self

    @field_validator("data_dir", mode="after")
    @classmethod
    def _abs_data_dir(cls, value: Path) -> Path:
        value = value.expanduser()
        if not value.is_absolute():
            value = (PROJECT_ROOT / value).resolve()
        return value

    # ------------------------------------------------------------------ derived
    @property
    def db_path(self) -> Path:
        if self.meta_db_path:
            return self.meta_db_path.expanduser().resolve()
        return self.data_dir / "meta.db"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def normalized_dir(self) -> Path:
        return self.data_dir / "normalized"

    @property
    def research_dir(self) -> Path:
        return self.data_dir / "research"

    @property
    def findings_dir(self) -> Path:
        """Layer 4：统计结论层（只读上游，禁止被上游覆盖）。"""
        return self.data_dir / "findings"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def tushare_sample_dir(self) -> Path:
        return self.raw_dir / "tushare_sample"

    @property
    def news_raw_dir(self) -> Path:
        return self.raw_dir / "news_sample"

    @property
    def tushare_audit_path(self) -> Path:
        return self.raw_dir / "tushare_audit_result.json"

    @property
    def news_audit_path(self) -> Path:
        return self.raw_dir / "news_audit_result.json"

    @property
    def circuit_state_path(self) -> Path:
        return self.raw_dir / "circuit_state.json"

    @property
    def news_counter_path(self) -> Path:
        return self.raw_dir / "news_request_counter.json"

    @property
    def has_tushare_token(self) -> bool:
        return bool(self.tushare_token) and len(self.tushare_token) >= 20

    def ensure_dirs(self) -> None:
        for path in (
            self.raw_dir,
            self.normalized_dir,
            self.research_dir,
            self.findings_dir,
            self.logs_dir,
            self.tushare_sample_dir,
            self.news_raw_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
