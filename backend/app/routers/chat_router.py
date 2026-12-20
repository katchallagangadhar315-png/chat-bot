"""Chat streaming (SSE), conversations CRUD, message edit/delete, and TXT/PDF export."""

import io
import json
from typing import Any, AsyncGenerator, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse
from fpdf import FPDF
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import get_settings
from app.database import SessionLocal, get_db
from app.models import Conversation, Feedback, Message, StoredImage, User, utc_now
from app.routers.image_router import (
    ensure_guest_image_permission,
    generate_and_persist_image_reply,
    load_attachment_bytes_for_message,
    parse_multimodal_chat_request,
    persist_user_attachments,
)
from app.schemas import (
    ChatStreamRequest,
    CitationOut,
    ConversationCreate,
    ConversationDetailOut,
    ConversationOut,
    ConversationUpdate,
    ImageAttachmentOut,
    MessageOut,
    MessageUpdate,
)
from app.services.image_service import ImageGenerationError, image_service
from app.services.llm_service import LLMConfigurationError, LLMError, llm_service
from app.services.moderation import moderate_image_prompt, moderate_input
from app.services.rag_service import rag_service
from app.utils.logger import log_audit_event, logger
from app.utils.rate_limiter import enforce_image_rate_limit, enforce_rate_limit, get_client_ip

router = APIRouter(prefix="/api", tags=["Chat & Conversations"])


def _sse_event(event_type: str, data: Dict[str, Any]) -> str:
    """Format a Server-Sent Event frame."""
    payload = {"type": event_type, **data}
    return f"data: {json.dumps(payload)}\n\n"


def _serialize_message(
    msg: Message,
    feedback_map: Optional[Dict[int, int]] = None,
    provider_map: Optional[Dict[str, str]] = None,
) -> MessageOut:
    citations: List[CitationOut] = []
    if msg.citations_json:
        try:
            raw = json.loads(msg.citations_json)
            citations = [CitationOut(**item) for item in raw]
        except Exception:
            citations = []
    attachments: List[ImageAttachmentOut] = []
    if msg.attachments_json:
        try:
            raw_att = json.loads(msg.attachments_json)
            attachments = [ImageAttachmentOut(**item) for item in raw_att]
        except Exception:
            attachments = []
    return MessageOut(
        id=msg.id,
        conversation_id=msg.conversation_id,
        role=msg.role,
        content=msg.content,
        citations=citations,
        attachments=attachments,
        image_url=msg.image_url,
        image_prompt=msg.image_prompt,
        image_provider=(provider_map or {}).get(msg.image_url) if msg.image_url else None,
        message_type=msg.message_type or "text",
        is_flagged=msg.is_flagged,
        feedback_rating=feedback_map.get(msg.id) if feedback_map else None,
        created_at=msg.created_at,
    )


def _get_owned_conversation(conversation_id: int, user: User, db: Session) -> Conversation:
    conv = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id, Conversation.user_id == user.id)
        .first()
    )
    if not conv:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    return conv


@router.get("/conversations", response_model=List[ConversationOut])
def list_conversations(
    q: Optional[str] = Query(default=None, max_length=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> List[ConversationOut]:
    """List conversations for the current user, pinned first, optionally filtered by title."""
    query = db.query(Conversation).filter(Conversation.user_id == current_user.id)
    if q and q.strip():
        query = query.filter(Conversation.title.ilike(f"%{q.strip()}%"))
    conversations = query.order_by(desc(Conversation.is_pinned), desc(Conversation.updated_at)).all()
    return [
        ConversationOut(
            id=c.id,
            title=c.title,
            is_pinned=c.is_pinned,
            created_at=c.created_at,
            updated_at=c.updated_at,
            message_count=len(c.messages),
        )
        for c in conversations
    ]


@router.post("/conversations", response_model=ConversationOut, status_code=status.HTTP_201_CREATED)
def create_conversation(
    payload: ConversationCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationOut:
    """Create a new empty conversation."""
    conv = Conversation(user_id=current_user.id, title=(payload.title or "New Chat").strip())
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return ConversationOut(
        id=conv.id,
        title=conv.title,
        is_pinned=conv.is_pinned,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        message_count=0,
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailOut)
def get_conversation(
    conversation_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationDetailOut:
    """Retrieve a conversation with its messages, citations, and user feedback states."""
    conv = _get_owned_conversation(conversation_id, current_user, db)
    msg_ids = [m.id for m in conv.messages]
    feedback_map: Dict[int, int] = {}
    if msg_ids:
        feedbacks = (
            db.query(Feedback)
            .filter(Feedback.user_id == current_user.id, Feedback.message_id.in_(msg_ids))
            .all()
        )
        feedback_map = {fb.message_id: fb.rating for fb in feedbacks}

    provider_map: Dict[str, str] = {}
    img_ids = []
    for m in conv.messages:
        if m.image_url and m.image_url.startswith("/api/images/"):
            tail = m.image_url.rsplit("/", 1)[-1]
            if tail.isdigit():
                img_ids.append(int(tail))
    if img_ids:
        stored_imgs = db.query(StoredImage).filter(StoredImage.id.in_(img_ids)).all()
        provider_map = {f"/api/images/{img.id}": img.provider for img in stored_imgs if img.provider}

    return ConversationDetailOut(
        id=conv.id,
        title=conv.title,
        is_pinned=conv.is_pinned,
        summary=conv.summary,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        message_count=len(conv.messages),
        messages=[_serialize_message(m, feedback_map, provider_map) for m in conv.messages],
    )


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
def update_conversation(
    conversation_id: int,
    payload: ConversationUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationOut:
    """Rename or pin/unpin a conversation."""
    conv = _get_owned_conversation(conversation_id, current_user, db)
    if payload.title is not None:
        conv.title = payload.title.strip()
    if payload.is_pinned is not None:
        conv.is_pinned = payload.is_pinned
    conv.updated_at = utc_now()
    db.commit()
    db.refresh(conv)
    return ConversationOut(
        id=conv.id,
        title=conv.title,
        is_pinned=conv.is_pinned,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        message_count=len(conv.messages),
    )


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(
    conversation_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Delete a conversation and all of its messages."""
    conv = _get_owned_conversation(conversation_id, current_user, db)
    db.delete(conv)
    db.commit()


@router.patch("/messages/{message_id}", response_model=MessageOut)
def edit_message(
    message_id: int,
    payload: MessageUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageOut:
    """Edit the last user message in a conversation."""
    msg = (
        db.query(Message)
        .join(Conversation)
        .filter(Message.id == message_id, Conversation.user_id == current_user.id)
        .first()
    )
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")
    if msg.role != "user":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only user messages can be edited.")

    mod = moderate_input(payload.content)
    if not mod.allowed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=mod.reason)

    msg.content = mod.sanitized_text
    msg.conversation.updated_at = utc_now()
    db.commit()
    db.refresh(msg)
    return _serialize_message(msg)


@router.delete("/messages/{message_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_message(
    message_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Delete a specific message from an owned conversation."""
    msg = (
        db.query(Message)
        .join(Conversation)
        .filter(Message.id == message_id, Conversation.user_id == current_user.id)
        .first()
    )
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")
    db.delete(msg)
    db.commit()


@router.get("/conversations/{conversation_id}/export")
def export_conversation(
    conversation_id: int,
    format: str = Query(default="txt", pattern="^(txt|pdf)$"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Export a conversation as plain TXT or formatted PDF."""
    conv = _get_owned_conversation(conversation_id, current_user, db)
    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in conv.title)[:40] or "chat"

    if format == "txt":
        lines = [
            f"Conversation: {conv.title}",
            f"Exported: {utc_now().isoformat()}",
            "=" * 60,
            "",
        ]
        for msg in conv.messages:
            sender = "You" if msg.role == "user" else "Assistant"
            lines.append(f"[{sender}] ({msg.created_at.strftime('%Y-%m-%d %H:%M UTC')}):")
            lines.append(msg.content)
            lines.append("")
        content_bytes = "\n".join(lines).encode("utf-8")
        return Response(
            content=content_bytes,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.txt"'},
        )

    # PDF export via fpdf2 (latin-1 safe replacement for arbitrary unicode)
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    title_text = conv.title.encode("latin-1", "replace").decode("latin-1")
    pdf.multi_cell(0, 8, title_text)
    pdf.ln(3)

    for msg in conv.messages:
        sender = "You" if msg.role == "user" else "Assistant"
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(0, 6, f"{sender} - {msg.created_at.strftime('%Y-%m-%d %H:%M UTC')}", ln=True)
        pdf.set_font("Helvetica", "", 10)
        body = msg.content.encode("latin-1", "replace").decode("latin-1")
        pdf.multi_cell(0, 5.5, body)
        pdf.ln(3)

    buffer = io.BytesIO()
    pdf.output(buffer)
    return Response(
        content=buffer.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.pdf"'},
    )


@router.post("/chat/stream")
async def chat_stream(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Stream an AI response over Server-Sent Events (SSE) with multimodal, image generation, RAG, and memory."""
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

    payload, validated_images = await parse_multimodal_chat_request(request)

    mod = moderate_input(payload.message)
    if not mod.allowed:
        if mod.flagged:
            # Persist flagged attempt on conversation if available, plus audit log
            log_audit_event(
                db,
                "MESSAGE_FLAGGED",
                level="WARNING",
                user_id=current_user.id,
                ip_address=ip_address,
                details=f"{mod.reason} | text={mod.sanitized_text[:200]}",
            )
            if payload.conversation_id:
                conv = (
                    db.query(Conversation)
                    .filter(Conversation.id == payload.conversation_id, Conversation.user_id == current_user.id)
                    .first()
                )
                if conv:
                    flagged_msg = Message(
                        conversation_id=conv.id,
                        role="user",
                        content=mod.sanitized_text,
                        is_flagged=True,
                        flag_reason=mod.reason,
                    )
                    db.add(flagged_msg)
                    db.commit()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=mod.reason)

    # 1. Run image intent detection FIRST (before any text LLM or RAG call) for new messages
    intent: str = "CHAT"
    if not payload.regenerate:
        intent = await image_service.classify_intent(
            mod.sanitized_text,
            has_attached_images=bool(validated_images),
        )
        if intent in ("IMAGE", "EDIT"):
            img_mod = moderate_image_prompt(mod.sanitized_text)
            if not img_mod.allowed:
                if img_mod.flagged:
                    log_audit_event(
                        db,
                        "IMAGE_PROMPT_FLAGGED",
                        level="WARNING",
                        user_id=current_user.id,
                        ip_address=ip_address,
                        details=f"{img_mod.reason} | text={img_mod.sanitized_text[:200]}",
                    )
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=img_mod.reason)
            ensure_guest_image_permission(current_user)
            enforce_image_rate_limit(request, user_id=current_user.id)

    # Resolve or create conversation
    is_new_conversation = False
    if payload.conversation_id is not None:
        conv = _get_owned_conversation(payload.conversation_id, current_user, db)
    else:
        conv = Conversation(user_id=current_user.id, title="New Chat")
        db.add(conv)
        db.commit()
        db.refresh(conv)
        is_new_conversation = True

    attachments_meta: List[Dict[str, Any]] = []
    attached_parts: List[tuple[bytes, str]] = []

    if payload.regenerate:
        # Remove the trailing assistant message when regenerating
        last_msg = (
            db.query(Message)
            .filter(Message.conversation_id == conv.id)
            .order_by(desc(Message.id))
            .first()
        )
        previous_assistant_type = last_msg.message_type if last_msg and last_msg.role == "assistant" else None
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
        attached_parts = load_attachment_bytes_for_message(db, user_msg)
        if user_msg.attachments_json:
            try:
                attachments_meta = json.loads(user_msg.attachments_json)
            except Exception:
                attachments_meta = []

        if previous_assistant_type in ("image_generation", "image_edit"):
            intent = "EDIT" if (previous_assistant_type == "image_edit" or attached_parts) else "IMAGE"
        else:
            intent = await image_service.classify_intent(
                user_msg.content,
                has_attached_images=bool(attached_parts),
            )
        if intent in ("IMAGE", "EDIT"):
            img_mod = moderate_image_prompt(user_msg.content)
            if not img_mod.allowed:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=img_mod.reason)
            ensure_guest_image_permission(current_user)
            enforce_image_rate_limit(request, user_id=current_user.id)
    else:
        if validated_images:
            attachments_meta, attached_parts = persist_user_attachments(
                db=db,
                user_id=current_user.id,
                conversation_id=conv.id,
                validated_images=validated_images,
            )
        user_msg_type = (
            "image_edit"
            if intent == "EDIT"
            else "image_generation"
            if intent == "IMAGE"
            else "image_understanding"
            if attached_parts
            else "text"
        )
        user_msg = Message(
            conversation_id=conv.id,
            role="user",
            content=mod.sanitized_text,
            attachments_json=json.dumps(attachments_meta) if attachments_meta else None,
            message_type=user_msg_type,
        )
        db.add(user_msg)
        conv.updated_at = utc_now()
        if current_user.role == "guest":
            current_user.guest_message_count += 1
        db.commit()
        db.refresh(user_msg)

    # Retrieve RAG chunks only for CHAT intent
    rag_chunks: List[Dict[str, Any]] = []
    if intent == "CHAT" and payload.use_rag:
        rag_chunks = rag_service.search(query=user_msg.content, user_id=current_user.id, top_k=4)

    citations_payload = [
        {
            "document_id": c["document_id"],
            "filename": c["filename"],
            "snippet": c["snippet"],
            "score": c["score"],
        }
        for c in rag_chunks
    ]

    conv_id = conv.id
    user_id = current_user.id
    user_msg_id = user_msg.id
    user_text = user_msg.content
    guest_remaining = (
        max(0, settings.GUEST_MESSAGE_LIMIT - current_user.guest_message_count)
        if current_user.role == "guest"
        else None
    )

    async def event_generator() -> AsyncGenerator[str, None]:
        gen_db = SessionLocal()
        accumulated: List[str] = []
        try:
            gen_conv = gen_db.query(Conversation).filter(Conversation.id == conv_id).first()
            if not gen_conv:
                yield _sse_event("error", {"message": "Conversation no longer exists."})
                return

            all_messages = (
                gen_db.query(Message)
                .filter(Message.conversation_id == conv_id, Message.is_flagged.is_(False))
                .order_by(Message.id)
                .all()
            )

            # Update rolling summary if conversation is long
            summary = await llm_service.summarize_older_messages(gen_conv, all_messages)
            gen_db.commit()

            # Auto-title on the first user message
            new_title: Optional[str] = None
            if is_new_conversation or gen_conv.title == "New Chat":
                new_title = await llm_service.generate_title(user_text)
                gen_conv.title = new_title
                gen_db.commit()

            yield _sse_event(
                "meta",
                {
                    "conversation_id": conv_id,
                    "user_message_id": user_msg_id,
                    "title": new_title or gen_conv.title,
                    "citations": citations_payload,
                    "attachments": attachments_meta,
                    "intent": intent,
                    "guest_remaining": guest_remaining,
                },
            )

            # Image generation / editing branch (skips text LLM refusal path entirely)
            if intent in ("IMAGE", "EDIT"):
                yield _sse_event("status", {"message": "Creating image..."})
                assistant_msg, _stored = await generate_and_persist_image_reply(
                    db=gen_db,
                    user_id=user_id,
                    conv=gen_conv,
                    prompt=user_text,
                    source_images=attached_parts or None,
                    ip_address=ip_address,
                )
                yield _sse_event(
                    "image_result",
                    {
                        "conversation_id": conv_id,
                        "message_id": assistant_msg.id,
                        "caption": assistant_msg.content,
                        "image_url": assistant_msg.image_url,
                        "image_urls": [assistant_msg.image_url] if assistant_msg.image_url else [],
                        "image_prompt": assistant_msg.image_prompt,
                        "image_provider": _stored.provider,
                        "message_type": assistant_msg.message_type,
                    },
                )
                yield _sse_event(
                    "done",
                    {
                        "conversation_id": conv_id,
                        "message_id": assistant_msg.id,
                        "citations": [],
                        "image_url": assistant_msg.image_url,
                        "image_prompt": assistant_msg.image_prompt,
                        "image_provider": _stored.provider,
                        "message_type": assistant_msg.message_type,
                    },
                )
                return

            stream_kwargs: Dict[str, Any] = {
                "messages": all_messages,
                "rag_chunks": rag_chunks,
                "summary": summary,
            }
            if attached_parts:
                stream_kwargs["image_parts_by_msg_id"] = {user_msg_id: attached_parts}
            async for token in llm_service.stream_reply(**stream_kwargs):
                if await request.is_disconnected():
                    logger.info("Client disconnected during SSE stream for conversation %s", conv_id)
                    break
                accumulated.append(token)
                yield _sse_event("token", {"text": token})

            full_reply = "".join(accumulated).strip()
            if full_reply:
                assistant_msg = Message(
                    conversation_id=conv_id,
                    role="assistant",
                    content=full_reply,
                    citations_json=json.dumps(citations_payload) if citations_payload else None,
                    message_type="image_understanding" if attached_parts else "text",
                )
                gen_db.add(assistant_msg)
                gen_conv.updated_at = utc_now()
                gen_db.commit()
                gen_db.refresh(assistant_msg)
                yield _sse_event(
                    "done",
                    {
                        "conversation_id": conv_id,
                        "message_id": assistant_msg.id,
                        "citations": citations_payload,
                        "message_type": assistant_msg.message_type,
                    },
                )
            else:
                yield _sse_event("done", {"conversation_id": conv_id, "message_id": None, "citations": []})

        except LLMConfigurationError as exc:
            yield _sse_event("error", {"message": str(exc), "code": "MISSING_API_KEY"})
        except ImageGenerationError as exc:
            yield _sse_event("error", {"message": str(exc), "code": exc.error_code})
        except LLMError as exc:
            yield _sse_event("error", {"message": str(exc), "code": "LLM_ERROR"})
        except Exception:
            logger.exception("Unexpected streaming error for user %s", user_id)
            yield _sse_event(
                "error",
                {"message": "An unexpected error occurred while streaming the response.", "code": "INTERNAL_ERROR"},
            )
        finally:
            gen_db.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
