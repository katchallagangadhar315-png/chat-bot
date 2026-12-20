"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Paths relative to backend/ and project root
BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_DIR / ".env"
PROJECT_ROOT = BACKEND_DIR.parent
DEFAULT_FRONTEND_DIR = PROJECT_ROOT / "frontend"
DEFAULT_UPLOADS_DIR = PROJECT_ROOT / "uploads"
PLACEHOLDER_GEMINI_KEY = "your_gemini_api_key_here"
PLACEHOLDER_HF_TOKEN = "your_huggingface_token_here"


class Settings(BaseSettings):
    """Typed application settings parsed from .env and environment variables."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # App metadata
    APP_NAME: str = "Chat-Gpt API"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False

    # LLM & Image Providers
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-001"
    IMAGE_MODEL: str = "gemini-2.5-flash-image"
    HF_API_TOKEN: str = ""
    HF_IMAGE_MODEL: str = "black-forest-labs/FLUX.1-schnell"
    IMAGE_PROVIDER_ORDER: str = "gemini,huggingface,pollinations"

    # Auth & Security
    SECRET_KEY: str = "dev-insecure-secret-key-change-in-production-32bytes"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440

    # Database
    DATABASE_URL: str = f"sqlite:///{(BACKEND_DIR / 'chatbot.db').as_posix()}"

    # CORS
    ALLOWED_ORIGINS: str = "https://chat-bot-frontend-pearl.vercel.app,http://localhost:8000,http://127.0.0.1:8000"

    # Bot identity & scope
    BOT_NAME: str = "Chat-Gpt"
    BOT_PURPOSE: str = "Versatile general-purpose AI assistant for everyday questions, coding, writing, learning, and knowledge-base support"
    BOT_TARGET_USERS: str = "Registered users and guests"
    BOT_PERSONALITY: str = "clear, friendly, and natural"
    BOT_SCOPE: str = "coding, general knowledge, lifestyle, wellness, creative writing, brainstorming, math, productivity, and uploaded documents"

    # Rate limits & context window
    RATE_LIMIT_PER_MINUTE: int = 30
    IMAGE_RATE_LIMIT_PER_HOUR: int = 10
    GUEST_MESSAGE_LIMIT: int = 5
    ALLOW_GUEST_IMAGE_GENERATION: bool = False
    MAX_UPLOAD_MB: int = 10
    MAX_IMAGE_MB: int = 10
    CONTEXT_RECENT_MESSAGES: int = 10
    SUMMARY_TRIGGER_MESSAGES: int = 16

    # Paths
    FRONTEND_DIR: Path = DEFAULT_FRONTEND_DIR
    UPLOADS_DIR: Path = DEFAULT_UPLOADS_DIR

    # Optional seed admin
    ADMIN_EMAIL: str = ""
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = ""

    @field_validator("GEMINI_API_KEY", "HF_API_TOKEN", mode="before")
    @classmethod
    def clean_gemini_api_key(cls, value: Optional[str]) -> str:
        """Strip surrounding whitespace and quotes from API keys/tokens."""
        if value is None:
            return ""
        cleaned = str(value).strip()
        while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
            cleaned = cleaned[1:-1].strip()
        return cleaned

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def clean_database_url(cls, value: Optional[str]) -> str:
        """Normalize DATABASE_URL and fall back to local SQLite if blank."""
        default_sqlite = f"sqlite:///{(BACKEND_DIR / 'chatbot.db').as_posix()}"
        if value is None:
            return default_sqlite
        cleaned = str(value).strip().strip('"').strip("'").strip()
        return cleaned or default_sqlite

    @field_validator("ALLOWED_ORIGINS", mode="before")
    @classmethod
    def normalize_origins(cls, value: str) -> str:
        """Normalize whitespace and trailing slashes around comma-separated origins."""
        return ",".join(origin.strip().rstrip("/") for origin in str(value).split(",") if origin.strip().rstrip("/"))

    @property
    def is_hf_configured(self) -> bool:
        """Return True when HF_API_TOKEN is non-empty and not the placeholder value."""
        token = self.clean_gemini_api_key(self.HF_API_TOKEN)
        return bool(token and token != PLACEHOLDER_HF_TOKEN)

    @property
    def image_provider_list(self) -> List[str]:
        """Return ordered list of configured image provider names."""
        providers = [p.strip().lower() for p in str(self.IMAGE_PROVIDER_ORDER).split(",") if p.strip()]
        return providers or ["gemini", "huggingface", "pollinations"]

    @property
    def is_gemini_configured(self) -> bool:
        """Return True when GEMINI_API_KEY is non-empty and not the placeholder value."""
        key = self.clean_gemini_api_key(self.GEMINI_API_KEY)
        return bool(key and key != PLACEHOLDER_GEMINI_KEY)

    @property
    def cors_origins(self) -> List[str]:
        """Return parsed list of allowed CORS origins."""
        if not self.ALLOWED_ORIGINS:
            return []
        return [origin.strip().rstrip("/") for origin in self.ALLOWED_ORIGINS.split(",") if origin.strip().rstrip("/")]


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
