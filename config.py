from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# .env obok tego pliku – działa niezależnie od katalogu, z którego uruchomiono uvicorn
ENV_FILE = Path(__file__).resolve().parent / ".env"


class Settings(BaseSettings):
    # Wspólny klucz z Django (DOC_CONVERTER_API_KEY) – w obie strony: zlecenie i callback
    api_key: str = Field(alias="CONVERTER_API_KEY")
    # Pusta wartość = szukaj w PATH (Linux: soffice), potem w domyślnych miejscach Windows
    soffice_path: str = Field("", alias="SOFFICE_PATH")
    max_parallel: int = Field(2, alias="CONVERTER_MAX_PARALLEL")
    timeout_seconds: int = Field(180, alias="CONVERTER_TIMEOUT")
    max_upload_mb: int = Field(50, alias="CONVERTER_MAX_UPLOAD_MB")
    callback_retries: int = Field(3, alias="CONVERTER_CALLBACK_RETRIES")
    # Czcionka TTF z polskimi znakami do stopki zatwierdzeń (pogrubiona obok jako *-Bold.ttf; pusta = DejaVu/Liberation/Arial)
    footer_font: str = Field("", alias="FOOTER_FONT")

    model_config = SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")


settings = Settings()
