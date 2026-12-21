"""FastAPI application entrypoint: lifespan, CORS, exception handling, routers, and static frontend."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.auth import hash_password
from app.config import ENV_FILE, get_settings
from app.database import Base, SessionLocal, engine, ensure_postgres_schema, ensure_schema_compatible
from app.models import User
from app.routers import admin_router, auth_router, chat_router, feedback_router, image_router, upload_router
from app.utils.logger import configure_logging, logger


def _seed_admin_if_configured() -> None:
    """Optionally bootstrap an admin account from environment variables."""
    settings = get_settings()
    if not settings.ADMIN_EMAIL or not settings.ADMIN_PASSWORD:
        return
    db = SessionLocal()
    try:
        email = settings.ADMIN_EMAIL.lower().strip()
        existing = db.query(User).filter(User.email == email).first()
        if not existing:
            admin_user = User(
                email=email,
                username=settings.ADMIN_USERNAME or "admin",
                hashed_password=hash_password(settings.ADMIN_PASSWORD),
                role="admin",
                is_active=True,
            )
            db.add(admin_user)
            db.commit()
            logger.info("Seeded bootstrap admin account: %s", email)
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize database tables, upload directories, and optional seed admin on startup."""
    settings = get_settings()
    configure_logging(debug=settings.DEBUG)
    settings.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    (settings.UPLOADS_DIR / "generated").mkdir(parents=True, exist_ok=True)
    (settings.UPLOADS_DIR / "images").mkdir(parents=True, exist_ok=True)
    ensure_postgres_schema(engine)
    Base.metadata.create_all(bind=engine)
    ensure_schema_compatible(engine)
    _seed_admin_if_configured()
    if settings.is_gemini_configured:
        logger.info("GEMINI_API_KEY is configured (model=%s).", settings.GEMINI_MODEL)
    else:
        logger.warning(
            "GEMINI_API_KEY is missing or empty. Set GEMINI_API_KEY in %s to enable AI responses.",
            ENV_FILE,
        )
    logger.info("Application startup complete (%s)", settings.BOT_NAME)
    yield
    logger.info("Application shutdown")


settings = get_settings()

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=f"{settings.BOT_NAME} — {settings.BOT_PURPOSE}",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# Allow configured origins plus required Vercel frontend and local dev origins
REQUIRED_CORS_ORIGINS = [
    "https://chat-bot-frontend-pearl.vercel.app",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]
cors_allow_origins = [
    origin
    for origin in dict.fromkeys([*REQUIRED_CORS_ORIGINS, *settings.cors_origins])
    if origin and origin != "*"
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_allow_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch unhandled errors, log full details, and return a sanitized response with CORS headers."""
    logger.exception("Unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    headers = {}
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if origin and origin in cors_allow_origins:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
        headers["Vary"] = "Origin"
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "An unexpected server error occurred. Please try again shortly."},
        headers=headers,
    )


@app.get("/health", tags=["Health"])
def health_check() -> dict:
    """Liveness and configuration health endpoint."""
    current_settings = get_settings()
    return {
        "status": "ok",
        "bot_name": current_settings.BOT_NAME,
        "version": current_settings.APP_VERSION,
        "gemini_configured": current_settings.is_gemini_configured,
    }


@app.get("/api/config/public", tags=["Health"])
def public_bot_config() -> dict:
    """Expose non-sensitive bot branding and scope metadata for the frontend UI."""
    current_settings = get_settings()
    return {
        "bot_name": current_settings.BOT_NAME,
        "bot_purpose": current_settings.BOT_PURPOSE,
        "bot_scope": current_settings.BOT_SCOPE,
        "guest_message_limit": current_settings.GUEST_MESSAGE_LIMIT,
        "max_upload_mb": current_settings.MAX_UPLOAD_MB,
        "max_image_mb": current_settings.MAX_IMAGE_MB,
        "allow_guest_image_generation": current_settings.ALLOW_GUEST_IMAGE_GENERATION,
    }


# Register API routers before static mount
app.include_router(auth_router.router)
app.include_router(chat_router.router)
app.include_router(image_router.router)
app.include_router(upload_router.router)
app.include_router(feedback_router.router)
app.include_router(admin_router.router)

# Serve plain HTML/CSS/JS frontend as static files
if settings.FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(settings.FRONTEND_DIR), html=True), name="frontend")
