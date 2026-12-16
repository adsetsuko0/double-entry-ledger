from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://ledger:ledger@localhost:5432/ledger"
    db_pool_size: int = 10
    db_max_overflow: int = 10

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = True
    metrics_enabled: bool = True
    metrics_token: str | None = None

    rate_limit_enabled: bool = False
    rate_limit_per_second: float = 50.0
    rate_limit_burst: int = 100


settings = Settings()
