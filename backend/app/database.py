"""SQLAlchemy database engine, session factory, and declarative base."""

import re
from typing import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import BACKEND_DIR, get_settings
from app.utils.logger import logger


class Base(DeclarativeBase):
    """Base class for all ORM models."""


def normalize_database_url(raw_url: str) -> str:
    """Normalize Render/Neon DATABASE_URL values and reject malformed strings with safe logging."""
    cleaned = (raw_url or "").strip().strip('"').strip("'").strip()
    if not cleaned:
        return f"sqlite:///{(BACKEND_DIR / 'chatbot.db').as_posix()}"

    # Handle accidental copy-paste of a full `psql ...` command
    if cleaned.lower().startswith("psql ") or "psql " in cleaned.lower():
        match = re.search(r"(postgres(?:ql)?(?:\+psycopg2)?://[^\s'\"]+)", cleaned, re.IGNORECASE)
        if match:
            cleaned = match.group(1).strip().strip('"').strip("'")

    if cleaned.startswith("postgres://"):
        cleaned = "postgresql+psycopg2://" + cleaned[len("postgres://") :]
    elif cleaned.startswith("postgresql://"):
        cleaned = "postgresql+psycopg2://" + cleaned[len("postgresql://") :]

    preview = cleaned[:15] + ("..." if len(cleaned) > 15 else "")
    if not cleaned.startswith(("postgresql+psycopg2://", "sqlite://")):
        msg = (
            f"Invalid DATABASE_URL (starts with '{preview}'). "
            "Paste Render's Internal Database URL starting with 'postgresql://' or 'postgres://' "
            "(not a 'dpg-...' Service ID or PSQL command)."
        )
        logger.error(msg)
        raise ValueError(msg)

    try:
        make_url(cleaned)
    except ArgumentError as exc:
        msg = (
            f"Invalid DATABASE_URL format (starts with '{preview}'). "
            "Paste Render's Internal Database URL starting with 'postgresql://' or 'postgres://'."
        )
        logger.error(msg)
        raise ValueError(msg) from exc

    return cleaned


def get_engine_kwargs(db_url: str) -> dict:
    """Build SQLAlchemy create_engine kwargs for SQLite or isolated PostgreSQL schema."""
    kwargs: dict = {"pool_pre_ping": True}
    if db_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["connect_args"] = {"options": "-csearch_path=chatbot"}
        kwargs["pool_recycle"] = 300
    return kwargs


def _build_engine():
    settings = get_settings()
    db_url = normalize_database_url(settings.DATABASE_URL)
    eng = create_engine(db_url, **get_engine_kwargs(db_url))
    if not db_url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _set_chatbot_search_path(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("SET search_path TO chatbot")
            finally:
                cursor.close()
    return eng


engine = _build_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def ensure_postgres_schema(target_engine=None) -> None:
    """Create the dedicated 'chatbot' PostgreSQL schema if it does not exist yet."""
    eng = target_engine or engine
    if eng.dialect.name == "sqlite":
        return
    with eng.connect() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS chatbot"))
        conn.execute(text("SET search_path TO chatbot"))
        conn.commit()
    eng.dialect.default_schema_name = "chatbot"


def ensure_schema_compatible(target_engine=None) -> None:
    """Safely add new nullable columns to existing tables without data loss."""
    eng = target_engine or engine
    inspector = inspect(eng)
    schema = "chatbot" if eng.dialect.name != "sqlite" else None
    prefix = f"{schema}." if schema else ""

    if inspector.has_table("messages", schema=schema):
        existing_cols = {col["name"] for col in inspector.get_columns("messages", schema=schema)}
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
                    conn.execute(text(f"ALTER TABLE {prefix}messages ADD COLUMN {col} {col_type}"))

    if inspector.has_table("images", schema=schema):
        img_cols = {col["name"] for col in inspector.get_columns("images", schema=schema)}
        if "provider" not in img_cols:
            with eng.begin() as conn:
                conn.execute(text(f"ALTER TABLE {prefix}images ADD COLUMN provider VARCHAR(50)"))


def get_db() -> Generator[Session, None, None]:
    """Yield a database session and ensure closure after the request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
