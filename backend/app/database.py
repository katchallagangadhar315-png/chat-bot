"""SQLAlchemy database engine, session factory, and declarative base."""

from typing import Generator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base class for all ORM models."""


def normalize_database_url(raw_url: str) -> str:
    """Normalize Render/Neon postgres:// and postgresql:// URLs to use psycopg v3, keeping sqlite untouched."""
    url = (raw_url or "").strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def _build_engine():
    settings = get_settings()
    db_url = normalize_database_url(settings.DATABASE_URL)
    engine_kwargs = {"pool_pre_ping": True}
    if db_url.startswith("sqlite"):
        engine_kwargs["connect_args"] = {"check_same_thread": False}
    else:
        engine_kwargs["pool_recycle"] = 300
    return create_engine(db_url, **engine_kwargs)


engine = _build_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def ensure_schema_compatible(target_engine=None) -> None:
    """Safely add new nullable columns to existing tables without data loss."""
    eng = target_engine or engine
    inspector = inspect(eng)

    if inspector.has_table("messages"):
        existing_cols = {col["name"] for col in inspector.get_columns("messages")}
        migrations = {
            "attachments_json": "TEXT",
            "image_url": "VARCHAR(500)",
            "image_prompt": "TEXT",
            "message_type": "VARCHAR(30) DEFAULT 'text'",
        }
        missing = [(col, col_type) for col, col_type in migrations.items() if col not in existing_cols]
        if missing:
            with eng.begin() as conn:
                for col, col_type in missing:
                    conn.execute(text(f"ALTER TABLE messages ADD COLUMN {col} {col_type}"))

    if inspector.has_table("images"):
        img_cols = {col["name"] for col in inspector.get_columns("images")}
        if "provider" not in img_cols:
            with eng.begin() as conn:
                conn.execute(text("ALTER TABLE images ADD COLUMN provider VARCHAR(50)"))


def get_db() -> Generator[Session, None, None]:
    """Yield a database session and ensure closure after the request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
