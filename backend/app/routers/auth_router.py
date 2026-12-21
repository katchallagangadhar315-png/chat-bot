"""Authentication endpoints: register, login, guest session, and current user."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import create_access_token, get_current_user, hash_password, verify_password
from app.config import get_settings
from app.database import get_db
from app.models import User
from app.schemas import TokenResponse, UserLogin, UserOut, UserRegister
from app.utils.logger import log_audit_event
from app.utils.rate_limiter import enforce_rate_limit, get_client_ip

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


def _to_user_out(user: User) -> UserOut:
    settings = get_settings()
    return UserOut(
        id=user.id,
        email=user.email,
        username=user.username,
        role=user.role,
        is_active=user.is_active,
        guest_message_count=user.guest_message_count,
        guest_message_limit=settings.GUEST_MESSAGE_LIMIT if user.role == "guest" else None,
        created_at=user.created_at,
    )


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: UserRegister, request: Request, db: Session = Depends(get_db)) -> TokenResponse:
    """Register a new standard user account and issue a JWT."""
    enforce_rate_limit(request)
    email = payload.email.lower().strip()
    username = payload.username.strip()

    existing = db.query(User).filter(User.email == email).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    user = User(
        email=email,
        username=username,
        hashed_password=hash_password(payload.password),
        role="user",
        is_active=True,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from exc
    db.refresh(user)

    log_audit_event(db, "USER_REGISTERED", user_id=user.id, ip_address=get_client_ip(request), details=email)
    token = create_access_token(user_id=user.id, role=user.role)
    return TokenResponse(access_token=token, user=_to_user_out(user))


@router.post("/login", response_model=TokenResponse)
def login(payload: UserLogin, request: Request, db: Session = Depends(get_db)) -> TokenResponse:
    """Authenticate an existing user by email and password."""
    enforce_rate_limit(request)
    email = payload.email.lower().strip()
    user = db.query(User).filter(User.email == email).first()

    if not user or not verify_password(payload.password, user.hashed_password):
        log_audit_event(
            db,
            "LOGIN_FAILED",
            level="WARNING",
            ip_address=get_client_ip(request),
            details=f"Failed login for {email}",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account has been disabled. Please contact an administrator.",
        )

    log_audit_event(db, "USER_LOGIN", user_id=user.id, ip_address=get_client_ip(request))
    token = create_access_token(user_id=user.id, role=user.role)
    return TokenResponse(access_token=token, user=_to_user_out(user))


@router.post("/guest", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def guest_session(request: Request, db: Session = Depends(get_db)) -> TokenResponse:
    """Create a temporary guest session with a limited message allowance."""
    enforce_rate_limit(request)
    guest_slug = uuid.uuid4().hex[:10]
    user = User(
        email=f"guest_{guest_slug}@guest.local",
        username=f"Guest-{guest_slug[:5]}",
        hashed_password=hash_password(uuid.uuid4().hex),
        role="guest",
        is_active=True,
        guest_message_count=0,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from exc
    db.refresh(user)

    log_audit_event(db, "GUEST_SESSION_CREATED", user_id=user.id, ip_address=get_client_ip(request))
    token = create_access_token(user_id=user.id, role=user.role)
    return TokenResponse(access_token=token, user=_to_user_out(user))


@router.get("/me", response_model=UserOut)
def get_me(current_user: User = Depends(get_current_user)) -> UserOut:
    """Return the authenticated user's profile."""
    return _to_user_out(current_user)
