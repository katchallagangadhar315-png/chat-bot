"""Unit tests for authentication, JWT validation, guest sessions, and health endpoints."""

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth import hash_password
from app.database import Base, get_db
from app.main import app
from app.models import User
from app.utils.rate_limiter import rate_limiter


@pytest.fixture()
def client():
    """Provide an isolated TestClient backed by a fresh temporary SQLite database."""
    rate_limiter.reset()
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_auth.db"
        engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
        TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        Base.metadata.create_all(bind=engine)

        def override_get_db():
            db = TestingSession()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as tc:
            yield tc, TestingSession
        app.dependency_overrides.clear()
        engine.dispose()


def test_health_and_docs(client):
    tc, _ = client
    health = tc.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert isinstance(body["gemini_configured"], bool)

    docs = tc.get("/docs")
    assert docs.status_code == 200


def test_cors_preflight_vercel_origin(client):
    tc, _ = client
    origin = "https://chat-bot-frontend-pearl.vercel.app"
    for path in ("/api/config/public", "/api/auth/register"):
        opt = tc.options(
            path,
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST" if "register" in path else "GET",
                "Access-Control-Request-Headers": "Authorization, Content-Type",
            },
        )
        assert opt.status_code == 200
        assert opt.headers.get("access-control-allow-origin") == origin
        assert opt.headers.get("access-control-allow-credentials") == "true"


def test_500_exception_response_includes_cors_headers():
    import asyncio
    from starlette.requests import Request
    from app.main import global_exception_handler

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/auth/register",
        "headers": [(b"origin", b"https://chat-bot-frontend-pearl.vercel.app")],
    }
    req = Request(scope)
    resp = asyncio.run(global_exception_handler(req, RuntimeError("boom")))
    assert resp.status_code == 500
    assert resp.headers.get("access-control-allow-origin") == "https://chat-bot-frontend-pearl.vercel.app"
    assert resp.headers.get("access-control-allow-credentials") == "true"


def test_gemini_settings_cleaning_and_env_path(monkeypatch):
    from app.config import ENV_FILE, Settings

    assert ENV_FILE.is_absolute()
    assert ENV_FILE.name == ".env"
    assert ENV_FILE.parent.name == "backend"

    s_quoted = Settings(GEMINI_API_KEY='  "test-key-123"  ')
    assert s_quoted.GEMINI_API_KEY == "test-key-123"
    assert s_quoted.is_gemini_configured is True

    s_placeholder = Settings(GEMINI_API_KEY="  'your_gemini_api_key_here' ")
    assert s_placeholder.is_gemini_configured is False

    s_empty = Settings(GEMINI_API_KEY="   ")
    assert s_empty.GEMINI_API_KEY == ""
    assert s_empty.is_gemini_configured is False


def test_database_url_normalization():
    from app.config import Settings
    from app.database import normalize_database_url

    assert normalize_database_url("postgres://user:pass@host:5432/db") == "postgresql+psycopg2://user:pass@host:5432/db"
    assert (
        normalize_database_url('  "postgres://user:pass@host:5432/db"  ')
        == "postgresql+psycopg2://user:pass@host:5432/db"
    )
    assert normalize_database_url("psql 'postgresql://user:pass@host/db?sslmode=require'") == (
        "postgresql+psycopg2://user:pass@host/db?sslmode=require"
    )
    assert normalize_database_url("postgresql://user:pass@host/db?sslmode=require") == (
        "postgresql+psycopg2://user:pass@host/db?sslmode=require"
    )
    assert normalize_database_url("postgresql+psycopg2://user:pass@host/db") == (
        "postgresql+psycopg2://user:pass@host/db"
    )
    assert normalize_database_url("sqlite:///./chatbot.db") == "sqlite:///./chatbot.db"
    assert normalize_database_url("   ").startswith("sqlite:///")

    with pytest.raises(ValueError) as exc_info:
        normalize_database_url("dpg-secret123456789-a")
    assert "Internal Database URL" in str(exc_info.value)
    assert "secret123456789" not in str(exc_info.value)

    s_blank = Settings(DATABASE_URL="   ")
    assert s_blank.DATABASE_URL.startswith("sqlite:///")


def test_postgres_schema_isolation_kwargs():
    from app.database import get_engine_kwargs

    pg_kwargs = get_engine_kwargs("postgresql+psycopg2://user:pass@host:5432/apphub_db")
    assert pg_kwargs["connect_args"] == {"options": "-csearch_path=chatbot"}
    assert pg_kwargs["pool_recycle"] == 300
    assert "check_same_thread" not in pg_kwargs["connect_args"]

    sqlite_kwargs = get_engine_kwargs("sqlite:///./chatbot.db")
    assert sqlite_kwargs["connect_args"] == {"check_same_thread": False}


def test_register_login_and_me(client):
    tc, _ = client
    reg = tc.post(
        "/api/auth/register",
        json={"email": "alice@example.com", "username": "Alice", "password": "Password123!"},
    )
    assert reg.status_code == 201
    data = reg.json()
    assert "access_token" in data
    assert data["user"]["email"] == "alice@example.com"
    assert data["user"]["role"] == "user"

    # Duplicate email fails with 409
    dup = tc.post(
        "/api/auth/register",
        json={"email": "alice@example.com", "username": "Alice2", "password": "Password123!"},
    )
    assert dup.status_code == 409

    # Login succeeds
    login = tc.post("/api/auth/login", json={"email": "alice@example.com", "password": "Password123!"})
    assert login.status_code == 200
    token = login.json()["access_token"]

    # /me returns authenticated profile
    me = tc.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["username"] == "Alice"

    # Wrong password returns 401
    bad_login = tc.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong"})
    assert bad_login.status_code == 401


def test_guest_session_and_unauthenticated_me(client):
    tc, _ = client
    assert tc.get("/api/auth/me").status_code == 401

    guest = tc.post("/api/auth/guest")
    assert guest.status_code == 201
    body = guest.json()
    assert body["user"]["role"] == "guest"
    assert body["user"]["guest_message_limit"] is not None


def test_disabled_user_blocked(client):
    tc, TestingSession = client
    db = TestingSession()
    user = User(
        email="blocked@example.com",
        username="Blocked",
        hashed_password=hash_password("Password123!"),
        role="user",
        is_active=False,
    )
    db.add(user)
    db.commit()
    db.close()

    login = tc.post("/api/auth/login", json={"email": "blocked@example.com", "password": "Password123!"})
    assert login.status_code == 403
