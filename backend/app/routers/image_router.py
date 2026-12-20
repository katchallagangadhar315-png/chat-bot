"""Image generation, editing, and authenticated image serving endpoints."""

import json
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import get_settings
from app.database import get_db
from app.models import Conversation, Message, StoredImage, User, utc_now
from app.schemas import ChatImageResponse, ChatStreamRequest, ImageAttachmentOut
from app.services.image_service import ImageGenerationError, image_service
from app.services.llm_service import LLMConfigurationError, llm_service
from app.services.moderation import moderate_image_prompt, moderate_input
from app.utils.image_utils import (
    MAX_IMAGES_PER_MESSAGE,
    ValidatedImage,
    read_and_validate_upload_images,
    resolve_stored_image_path,
    save_generated_image,
    save_user_image,
)
from app.utils.logger import log_audit_event, logger
from app.utils.rate_limiter import enforce_image_rate_limit, enforce_rate_limit, get_client_ip

router = APIRouter(prefix="/api", tags=["Images"])

DEFAULT_IMAGE_ONLY_PROMPT = "Describe this image and mention anything important."


def parse_bool_flag(raw: Any, default: bool = False) -> bool:
    """Parse boolean values from JSON or multipart form fields."""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


async def parse_multimodal_chat_request(
    request: Request,
) -> Tuple[ChatStreamRequest, List[ValidatedImage]]:
    """Parse either JSON ChatStreamRequest or multipart/form-data with optional image files."""
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        form = await request.form()
        raw_files = [
            item
            for key, item in form.multi_items()
            if key in ("files", "images", "file") and hasattr(item, "read") and getattr(item, "filename", None) is not None
        ]
        # Filter out empty file inputs without filename/content
        upload_files = [f for f in raw_files if getattr(f, "filename", "")]
        if len(upload_files) > MAX_IMAGES_PER_MESSAGE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"You can attach at most {MAX_IMAGES_PER_MESSAGE} images per message.",
            )
        validated_images = await read_and_validate_upload_images(upload_files) if upload_files else []

        raw_message = str(form.get("message") or "").strip()
        if not raw_message and validated_images:
            raw_message = DEFAULT_IMAGE_ONLY_PROMPT

        raw_conv_id = form.get("conversation_id")
        conv_id: Optional[int] = None
        if raw_conv_id is not None and str(raw_conv_id).strip() not in ("", "null", "None"):
            try:
                conv_id = int(str(raw_conv_id).strip())
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid conversation_id.") from exc

        try:
            payload = ChatStreamRequest(
                conversation_id=conv_id,
                message=raw_message,
                use_rag=parse_bool_flag(form.get("use_rag"), default=True),
                regenerate=parse_bool_flag(form.get("regenerate"), default=False),
            )
        except ValidationError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.errors()) from exc
        return payload, validated_images

    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON request body.") from exc

    try:
        payload = ChatStreamRequest.model_validate(body)
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.errors()) from exc
    return payload, []


def persist_user_attachments(
    db: Session,
    user_id: int,
    conversation_id: int,
    validated_images: List[ValidatedImage],
) -> Tuple[List[Dict[str, Any]], List[Tuple[bytes, str]]]:
    """Save user-attached images to disk and DB, returning metadata dicts and raw byte tuples."""
    attachments: List[Dict[str, Any]] = []
    raw_parts: List[Tuple[bytes, str]] = []

    for img in validated_images:
        rel_path, file_size = save_user_image(img, user_id=user_id)
        record = StoredImage(
            user_id=user_id,
            conversation_id=conversation_id,
            filename=img.filename,
            relative_path=rel_path,
            mime_type=img.mime_type,
            file_size=file_size,
            kind="upload",
        )
        db.add(record)
        db.flush()
        attachments.append(
            {
                "image_id": record.id,
                "url": f"/api/images/{record.id}",
                "filename": record.filename,
                "mime_type": record.mime_type,
                "file_size": record.file_size,
            }
        )
        raw_parts.append((img.data, img.mime_type))

    return attachments, raw_parts


def load_attachment_bytes_for_message(db: Session, message: Message) -> List[Tuple[bytes, str]]:
    """Load stored image bytes referenced in Message.attachments_json."""
    if not message.attachments_json:
        return []
    try:
        items = json.loads(message.attachments_json)
    except Exception:
        return []

    image_ids = [item.get("image_id") for item in items if isinstance(item, dict) and item.get("image_id")]
    if not image_ids:
        return []

    records = db.query(StoredImage).filter(StoredImage.id.in_(image_ids)).all()
    by_id = {rec.id: rec for rec in records}
    loaded: List[Tuple[bytes, str]] = []
    for img_id in image_ids:
        rec = by_id.get(img_id)
        if not rec:
            continue
        try:
            path = resolve_stored_image_path(rec.relative_path)
            if path.exists():
                loaded.append((path.read_bytes(), rec.mime_type))
        except Exception:
            continue
    return loaded


def ensure_guest_image_permission(user: User) -> None:
    """Enforce guest image generation policy configured via ALLOW_GUEST_IMAGE_GENERATION."""
    settings = get_settings()
    if user.role == "guest" and not settings.ALLOW_GUEST_IMAGE_GENERATION:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Image generation is disabled for guest sessions. Please log in or register to generate images.",
        )


async def generate_and_persist_image_reply(
    db: Session,
    user_id: int,
    conv: Conversation,
    prompt: str,
    source_images: Optional[List[Tuple[bytes, str]]] = None,
    ip_address: Optional[str] = None,
) -> Tuple[Message, StoredImage]:
    """Run image_service.generate_image, store PNG + DB records, and return (assistant_msg, stored_img)."""
    is_edit = bool(source_images)
    result = await image_service.generate_image(prompt=prompt, source_images=source_images, expand_prompt=not is_edit)

    rel_path, filename, file_size = save_generated_image(
        raw_bytes=result.image_bytes,
        user_id=user_id,
        mime_type=result.mime_type,
    )
    stored = StoredImage(
        user_id=user_id,
        conversation_id=conv.id,
        filename=filename,
        relative_path=rel_path,
        mime_type="image/png",
        file_size=file_size,
        kind="edited" if is_edit else "generated",
        provider=result.provider_label or result.provider or None,
        prompt=result.expanded_prompt,
    )
    db.add(stored)
    db.flush()

    image_url = f"/api/images/{stored.id}"
    msg_type = "image_edit" if is_edit else "image_generation"
    assistant_msg = Message(
        conversation_id=conv.id,
        role="assistant",
        content=result.caption,
        image_url=image_url,
        image_prompt=result.expanded_prompt,
        message_type=msg_type,
    )
    db.add(assistant_msg)
    conv.updated_at = utc_now()
    db.commit()
    db.refresh(assistant_msg)
    db.refresh(stored)

    log_audit_event(
        db,
        "IMAGE_EDITED" if is_edit else "IMAGE_GENERATED",
        user_id=user_id,
        ip_address=ip_address,
        details=f"image_id={stored.id}, provider={stored.provider or 'unknown'}, prompt={prompt[:200]}",
    )
    return assistant_msg, stored


@router.get("/images/{image_id}")
def get_stored_image(
    image_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Serve an uploaded or generated image after verifying user ownership."""
    record = db.query(StoredImage).filter(StoredImage.id == image_id).first()
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found.")
    if record.user_id != current_user.id and current_user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not permitted to access this image.")

    file_path = resolve_stored_image_path(record.relative_path)
    if not file_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image file is missing on disk.")

    return FileResponse(
        path=file_path,
        media_type=record.mime_type,
        filename=record.filename,
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.post("/chat/image", response_model=ChatImageResponse)
async def chat_image(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ChatImageResponse:
    """Generate or edit an image from a prompt (and optional attached images) and persist it in chat."""
    enforce_rate_limit(request, user_id=current_user.id)
    settings = get_settings()
    ip_address = get_client_ip(request)

    if current_user.role == "guest" and current_user.guest_message_count >= settings.GUEST_MESSAGE_LIMIT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Guest limit of {settings.GUEST_MESSAGE_LIMIT} messages reached. "
                "Please register or log in to continue chatting."
            ),
        )
    ensure_guest_image_permission(current_user)
    enforce_image_rate_limit(request, user_id=current_user.id)

    payload, validated_images = await parse_multimodal_chat_request(request)
    mod = moderate_image_prompt(payload.message)
    if not mod.allowed:
        if mod.flagged:
            log_audit_event(
                db,
                "IMAGE_PROMPT_FLAGGED",
                level="WARNING",
                user_id=current_user.id,
                ip_address=ip_address,
                details=f"{mod.reason} | text={mod.sanitized_text[:200]}",
            )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=mod.reason)

    is_new_conversation = False
    if payload.conversation_id is not None:
        conv = (
            db.query(Conversation)
            .filter(Conversation.id == payload.conversation_id, Conversation.user_id == current_user.id)
            .first()
        )
        if not conv:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    else:
        conv = Conversation(user_id=current_user.id, title="New Chat")
        db.add(conv)
        db.commit()
        db.refresh(conv)
        is_new_conversation = True

    attachments_meta: List[Dict[str, Any]] = []
    source_parts: List[Tuple[bytes, str]] = []

    if payload.regenerate:
        last_msg = (
            db.query(Message)
            .filter(Message.conversation_id == conv.id)
            .order_by(desc(Message.id))
            .first()
        )
        if last_msg and last_msg.role == "assistant":
            db.delete(last_msg)
            db.commit()
        user_msg = (
            db.query(Message)
            .filter(Message.conversation_id == conv.id, Message.role == "user")
            .order_by(desc(Message.id))
            .first()
        )
        if not user_msg:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No user message to regenerate.")
        source_parts = load_attachment_bytes_for_message(db, user_msg)
        if user_msg.attachments_json:
            try:
                attachments_meta = json.loads(user_msg.attachments_json)
            except Exception:
                attachments_meta = []
    else:
        if validated_images:
            attachments_meta, source_parts = persist_user_attachments(
                db=db,
                user_id=current_user.id,
                conversation_id=conv.id,
                validated_images=validated_images,
            )
        user_msg = Message(
            conversation_id=conv.id,
            role="user",
            content=mod.sanitized_text,
            attachments_json=json.dumps(attachments_meta) if attachments_meta else None,
            message_type="image_edit" if source_parts else "image_generation",
        )
        db.add(user_msg)
        conv.updated_at = utc_now()
        if current_user.role == "guest":
            current_user.guest_message_count += 1
        db.commit()
        db.refresh(user_msg)

    if is_new_conversation or conv.title == "New Chat":
        conv.title = await llm_service.generate_title(user_msg.content)
        db.commit()

    try:
        assistant_msg, _stored = await generate_and_persist_image_reply(
            db=db,
            user_id=current_user.id,
            conv=conv,
            prompt=user_msg.content,
            source_images=source_parts or None,
            ip_address=ip_address,
        )
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except ImageGenerationError as exc:
        logger.warning("Image endpoint error for user %s (%s): %s", current_user.id, exc.error_code, exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    guest_remaining = (
        max(0, settings.GUEST_MESSAGE_LIMIT - current_user.guest_message_count)
        if current_user.role == "guest"
        else None
    )

    return ChatImageResponse(
        conversation_id=conv.id,
        user_message_id=user_msg.id,
        assistant_message_id=assistant_msg.id,
        title=conv.title,
        caption=assistant_msg.content,
        image_url=assistant_msg.image_url or "",
        image_urls=[assistant_msg.image_url] if assistant_msg.image_url else [],
        image_prompt=assistant_msg.image_prompt or user_msg.content,
        image_provider=_stored.provider,
        message_type=assistant_msg.message_type or "image_generation",
        attachments=[ImageAttachmentOut(**a) for a in attachments_meta],
        guest_remaining=guest_remaining,
    )
