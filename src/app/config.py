from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings, loaded from environment variables or a .env file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "suspended-messages"
    debug: bool = False

    # Example: postgresql+psycopg://user:password@localhost:5432/appdb
    database_url: str = "postgresql+psycopg://app:app@localhost:5432/app"


@lru_cache
def get_settings() -> Settings:
    return Settings()
