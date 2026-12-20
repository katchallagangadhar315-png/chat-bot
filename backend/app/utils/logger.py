"""Structured logging configuration and audit log helper."""

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session


class JsonFormatter(logging.Formatter):
    """Format log records as single-line JSON for production observability."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if hasattr(record, "extra_data") and isinstance(record.extra_data, dict):
            payload.update(record.extra_data)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(debug: bool = False) -> logging.Logger:
    """Configure root and application loggers with structured output."""
    level = logging.DEBUG if debug else logging.INFO
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    app_logger = logging.getLogger("chatbot")
    app_logger.setLevel(level)
    app_logger.handlers.clear()
    app_logger.addHandler(handler)
    app_logger.propagate = False
    return app_logger


logger = configure_logging()


def log_audit_event(
    db: Optional[Session],
    event: str,
    level: str = "INFO",
    user_id: Optional[int] = None,
    ip_address: Optional[str] = None,
    details: Optional[str] = None,
) -> None:
    """Emit structured log and persist audit record when a DB session is provided."""
    logger.log(
        getattr(logging, level.upper(), logging.INFO),
        event,
        extra={"extra_data": {"user_id": user_id, "ip": ip_address, "details": details}},
    )
    if db is not None:
        from app.models import AuditLog

        try:
            entry = AuditLog(
                level=level.upper(),
                event=event,
                user_id=user_id,
                ip_address=ip_address,
                details=details[:2000] if details else None,
            )
            db.add(entry)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Failed to persist audit log entry")
