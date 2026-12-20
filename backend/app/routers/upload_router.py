"""Knowledge-base document upload, listing, and deletion endpoints."""

import uuid
from pathlib import Path
from typing import List

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from sqlalchemy import desc, or_
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import get_settings
from app.database import get_db
from app.models import Document, User
from app.schemas import DocumentOut
from app.services.rag_service import rag_service
from app.utils.logger import log_audit_event
from app.utils.rate_limiter import enforce_rate_limit, get_client_ip

router = APIRouter(prefix="/api", tags=["Knowledge Base (RAG)"])

ALLOWED_EXTENSIONS = {".pdf", ".txt", ".docx"}


@router.post("/upload", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DocumentOut:
    """Upload and index a PDF, TXT, or DOCX document for RAG retrieval."""
    enforce_rate_limit(request, user_id=current_user.id)
    settings = get_settings()

    if not file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Filename is required.")

    original_name = Path(file.filename).name
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file type. Only PDF, TXT, and DOCX files are allowed.",
        )

    raw_bytes = await file.read()
    max_bytes = settings.MAX_UPLOAD_MB * 1024 * 1024
    if not raw_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds the {settings.MAX_UPLOAD_MB} MB size limit.",
        )

    settings.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    stored_name = f"{current_user.id}_{uuid.uuid4().hex[:12]}{ext}"
    dest_path = settings.UPLOADS_DIR / stored_name
    dest_path.write_bytes(raw_bytes)

    try:
        extracted_text = rag_service.extract_text(dest_path, ext)
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Could not read text from document: {exc}",
        ) from exc

    if not extracted_text.strip():
        dest_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No readable text content found in the uploaded file.",
        )

    doc = Document(
        user_id=current_user.id,
        filename=original_name,
        stored_filename=stored_name,
        file_type=ext.lstrip("."),
        file_size=len(raw_bytes),
        chunk_count=0,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)

    chunk_count = rag_service.index_document(
        document_id=doc.id,
        user_id=current_user.id,
        filename=doc.filename,
        text=extracted_text,
        is_global=(current_user.role == "admin"),
    )
    doc.chunk_count = chunk_count
    db.commit()
    db.refresh(doc)

    log_audit_event(
        db,
        "DOCUMENT_UPLOADED",
        user_id=current_user.id,
        ip_address=get_client_ip(request),
        details=f"{doc.filename} ({chunk_count} chunks)",
    )
    return DocumentOut.model_validate(doc)


@router.get("/documents", response_model=List[DocumentOut])
def list_documents(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> List[DocumentOut]:
    """List documents uploaded by the current user (plus shared admin documents)."""
    admin_ids = [u.id for u in db.query(User.id).filter(User.role == "admin").all()]
    query = db.query(Document).filter(
        or_(Document.user_id == current_user.id, Document.user_id.in_(admin_ids))
        if admin_ids
        else Document.user_id == current_user.id
    )
    docs = query.order_by(desc(Document.created_at)).all()
    return [DocumentOut.model_validate(d) for d in docs]


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(
    document_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Delete an uploaded document, its disk file, and its vector chunks."""
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    if doc.user_id != current_user.id and current_user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not permitted to delete this document.")

    settings = get_settings()
    file_path = settings.UPLOADS_DIR / doc.stored_filename
    file_path.unlink(missing_ok=True)
    rag_service.remove_document(doc.id)

    db.delete(doc)
    db.commit()
