from pathlib import Path
from typing import Literal, Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SIGNUM_", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    enable_local_ingest: bool = False
    database_path: Path | None = None
    telegram_secret_file: Path | None = None
    email_secret_file: Path | None = None

    @model_validator(mode="after")
    def validate_ingest(self) -> Self:
        if self.enable_local_ingest and (
            self.environment == "production" or self.database_path is None
        ):
            raise ValueError("local ingest requires development/test and an explicit database")
        if (
            self.telegram_secret_file is not None or self.email_secret_file is not None
        ) and not self.enable_local_ingest:
            raise ValueError("delivery requires explicit local ingestion")
        return self
