"""Admin-only endpoints for usage statistics, user management, audit logs, and flagged messages."""

from datetime import datetime, timedelta, timezone
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from app.auth import require_admin
from app.database import get_db
from app.models import AuditLog, Conversation, Document, Feedback, Message, User
from app.schemas import (
    AdminLogsResponse,
    AdminStatsOut,
    AdminUserOut,
    AdminUserToggle,
    AuditLogOut,
    DailyStatOut,
    FlaggedMessageOut,
)
from app.utils.logger import log_audit_event

router = APIRouter(prefix="/api/admin", tags=["Admin"])


@router.get("/stats", response_model=AdminStatsOut)
def get_admin_stats(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminStatsOut:
    """Return aggregate system metrics, feedback totals, and 14-day daily usage."""
    total_users = db.query(func.count(User.id)).scalar() or 0
    active_users = db.query(func.count(User.id)).filter(User.is_active.is_(True)).scalar() or 0
    total_conversations = db.query(func.count(Conversation.id)).scalar() or 0
    total_messages = db.query(func.count(Message.id)).scalar() or 0
    total_documents = db.query(func.count(Document.id)).scalar() or 0
    feedback_positive = db.query(func.count(Feedback.id)).filter(Feedback.rating == 1).scalar() or 0
    feedback_negative = db.query(func.count(Feedback.id)).filter(Feedback.rating == -1).scalar() or 0
    flagged_messages = db.query(func.count(Message.id)).filter(Message.is_flagged.is_(True)).scalar() or 0

    today = datetime.now(timezone.utc).date()
    start_date = today - timedelta(days=13)
    date_keys = [(start_date + timedelta(days=i)).isoformat() for i in range(14)]
    daily_map: Dict[str, Dict[str, int]] = {d: {"messages": 0, "conversations": 0} for d in date_keys}

    start_dt = datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc)
    recent_msgs = db.query(Message.created_at).filter(Message.created_at >= start_dt).all()
    for (created_at,) in recent_msgs:
        key = created_at.date().isoformat()
        if key in daily_map:
            daily_map[key]["messages"] += 1

    recent_convs = db.query(Conversation.created_at).filter(Conversation.created_at >= start_dt).all()
    for (created_at,) in recent_convs:
        key = created_at.date().isoformat()
        if key in daily_map:
            daily_map[key]["conversations"] += 1

    daily_usage = [
        DailyStatOut(date=d, messages=daily_map[d]["messages"], conversations=daily_map[d]["conversations"])
        for d in date_keys
    ]

    return AdminStatsOut(
        total_users=total_users,
        active_users=active_users,
        total_conversations=total_conversations,
        total_messages=total_messages,
        total_documents=total_documents,
        feedback_positive=feedback_positive,
        feedback_negative=feedback_negative,
        flagged_messages=flagged_messages,
        daily_usage=daily_usage,
    )


@router.get("/users", response_model=List[AdminUserOut])
def list_users(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> List[AdminUserOut]:
    """List all user accounts with conversation and message counts."""
    users = db.query(User).order_by(desc(User.created_at)).all()
    results: List[AdminUserOut] = []
    for u in users:
        conv_count = len(u.conversations)
        msg_count = (
            db.query(func.count(Message.id))
            .join(Conversation)
            .filter(Conversation.user_id == u.id)
            .scalar()
            or 0
        )
        results.append(
            AdminUserOut(
                id=u.id,
                email=u.email,
                username=u.username,
                role=u.role,
                is_active=u.is_active,
                guest_message_count=u.guest_message_count,
                conversation_count=conv_count,
                message_count=msg_count,
                created_at=u.created_at,
            )
        )
    return results


@router.patch("/users/{user_id}", response_model=AdminUserOut)
def toggle_user_status(
    user_id: int,
    payload: AdminUserToggle,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminUserOut:
    """Enable or disable a user account."""
    if user_id == admin.id and not payload.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot disable your own administrator account.",
        )

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    user.is_active = payload.is_active
    db.commit()
    db.refresh(user)

    log_audit_event(
        db,
        "ADMIN_USER_STATUS_CHANGED",
        user_id=admin.id,
        details=f"Target user {user.id} ({user.email}) is_active={user.is_active}",
    )

    msg_count = (
        db.query(func.count(Message.id))
        .join(Conversation)
        .filter(Conversation.user_id == user.id)
        .scalar()
        or 0
    )
    return AdminUserOut(
        id=user.id,
        email=user.email,
        username=user.username,
        role=user.role,
        is_active=user.is_active,
        guest_message_count=user.guest_message_count,
        conversation_count=len(user.conversations),
        message_count=msg_count,
        created_at=user.created_at,
    )


@router.get("/logs", response_model=AdminLogsResponse)
def get_admin_logs(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AdminLogsResponse:
    """Return recent audit logs and flagged messages for moderation review."""
    logs = db.query(AuditLog).order_by(desc(AuditLog.created_at)).limit(100).all()
    flagged_rows = (
        db.query(Message, Conversation, User)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .join(User, Conversation.user_id == User.id)
        .filter(Message.is_flagged.is_(True))
        .order_by(desc(Message.created_at))
        .limit(50)
        .all()
    )
    flagged = [
        FlaggedMessageOut(
            id=msg.id,
            conversation_id=conv.id,
            user_id=user.id,
            username=user.username,
            content=msg.content,
            flag_reason=msg.flag_reason,
            created_at=msg.created_at,
        )
        for msg, conv, user in flagged_rows
    ]
    return AdminLogsResponse(
        logs=[AuditLogOut.model_validate(entry) for entry in logs],
        flagged_messages=flagged,
    )
