from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SIGNUM_", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
