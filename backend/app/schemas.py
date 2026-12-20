"""Pydantic v2 request and response schemas."""

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field


# ---------- Auth ----------
class UserRegister(BaseModel):
    email: EmailStr
    username: str = Field(min_length=2, max_length=50)
    password: str = Field(min_length=8, max_length=128)


class UserLogin(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    username: str
    role: str
    is_active: bool
    guest_message_count: int = 0
    guest_message_limit: Optional[int] = None
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


# ---------- Citations & Messages ----------
class CitationOut(BaseModel):
    document_id: int
    filename: str
    snippet: str
    score: Optional[float] = None


class ImageAttachmentOut(BaseModel):
    image_id: int
    url: str
    filename: str
    mime_type: str
    file_size: Optional[int] = None


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: int
    role: str
    content: str
    citations: List[CitationOut] = []
    attachments: List[ImageAttachmentOut] = []
    image_url: Optional[str] = None
    image_prompt: Optional[str] = None
    image_provider: Optional[str] = None
    message_type: str = "text"
    is_flagged: bool = False
    feedback_rating: Optional[int] = None
    created_at: datetime


class MessageUpdate(BaseModel):
    content: str = Field(min_length=1, max_length=8000)


# ---------- Conversations ----------
class ConversationCreate(BaseModel):
    title: Optional[str] = Field(default="New Chat", min_length=1, max_length=200)


class ConversationUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    is_pinned: Optional[bool] = None


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    is_pinned: bool
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class ConversationDetailOut(ConversationOut):
    summary: Optional[str] = None
    messages: List[MessageOut] = []


# ---------- Chat ----------
class ChatStreamRequest(BaseModel):
    conversation_id: Optional[int] = None
    message: str = Field(min_length=1, max_length=8000)
    use_rag: bool = True
    regenerate: bool = False


class ChatImageResponse(BaseModel):
    conversation_id: int
    user_message_id: int
    assistant_message_id: int
    title: str
    caption: str
    image_url: str
    image_urls: List[str] = []
    image_prompt: str
    image_provider: Optional[str] = None
    message_type: str = "image_generation"
    attachments: List[ImageAttachmentOut] = []
    guest_remaining: Optional[int] = None


# ---------- Documents ----------
class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    filename: str
    file_type: str
    file_size: int
    chunk_count: int
    created_at: datetime


# ---------- Feedback ----------
class FeedbackCreate(BaseModel):
    message_id: int
    rating: Literal[1, -1]
    comment: Optional[str] = Field(default=None, max_length=500)


class FeedbackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    message_id: int
    rating: int
    comment: Optional[str] = None
    created_at: datetime


# ---------- Admin ----------
class AdminUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    username: str
    role: str
    is_active: bool
    guest_message_count: int
    conversation_count: int = 0
    message_count: int = 0
    created_at: datetime


class AdminUserToggle(BaseModel):
    is_active: bool


class DailyStatOut(BaseModel):
    date: str
    messages: int
    conversations: int


class AdminStatsOut(BaseModel):
    total_users: int
    active_users: int
    total_conversations: int
    total_messages: int
    total_documents: int
    feedback_positive: int
    feedback_negative: int
    flagged_messages: int
    daily_usage: List[DailyStatOut]


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    level: str
    event: str
    user_id: Optional[int]
    ip_address: Optional[str]
    details: Optional[str]
    created_at: datetime


class FlaggedMessageOut(BaseModel):
    id: int
    conversation_id: int
    user_id: int
    username: str
    content: str
    flag_reason: Optional[str]
    created_at: datetime


class AdminLogsResponse(BaseModel):
    logs: List[AuditLogOut]
    flagged_messages: List[FlaggedMessageOut]
