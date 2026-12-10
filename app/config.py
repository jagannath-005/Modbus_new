from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Modbus Register Ingestion Service"
    database_url: str = (
        "postgresql+psycopg://postgres:postgres@localhost:5432/modbus_registry"
    )
    upload_dir: Path = Path("./data/uploads")
    max_upload_mb: int = 50

    llm_fallback_enabled: bool = False
    llm_api_base: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"

    app_access_username: str = "admin"
    app_access_password: str = ""


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    settings = Settings()
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    return settings
