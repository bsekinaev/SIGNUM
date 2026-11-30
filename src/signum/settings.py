from pathlib import Path
from typing import Literal, Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SIGNUM_", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    enable_local_ingest: bool = False
    database_path: Path | None = None

    @model_validator(mode="after")
    def validate_ingest(self) -> Self:
        if self.enable_local_ingest and (
            self.environment == "production" or self.database_path is None
        ):
            raise ValueError("local ingest requires development/test and an explicit database")
        return self
