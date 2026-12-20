"""Image validation, resizing, MIME verification, and disk storage utilities."""

import io
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple

from fastapi import HTTPException, UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import get_settings

MAX_IMAGES_PER_MESSAGE = 4
MAX_IMAGE_DIMENSION = 2048

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_IMAGE_MIME_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
PIL_FORMAT_TO_MIME = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
    "GIF": ("image/gif", ".gif"),
}


@dataclass
class ValidatedImage:
    """Validated image payload ready for storage and Gemini multimodal calls."""

    data: bytes
    filename: str
    mime_type: str
    extension: str
    file_size: int


def validate_image_bytes(
    raw_bytes: bytes,
    filename: str = "image.png",
    declared_mime: str = "",
    max_mb: int | None = None,
) -> ValidatedImage:
    """Validate image bytes using size limits, extension, and Pillow format inspection."""
    settings = get_settings()
    limit_mb = max_mb if max_mb is not None else settings.MAX_IMAGE_MB
    max_bytes = limit_mb * 1024 * 1024

    safe_name = Path(filename or "image.png").name
    ext = Path(safe_name).suffix.lower()

    if ext and ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported image type '{ext}'. Allowed formats: PNG, JPG, WEBP, GIF.",
        )

    if declared_mime and declared_mime.lower() not in ALLOWED_IMAGE_MIME_TYPES:
        # Allow empty/octet-stream only if actual Pillow magic-bytes pass below
        if declared_mime.lower() != "application/octet-stream":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported image MIME type '{declared_mime}'. Allowed formats: PNG, JPG, WEBP, GIF.",
            )

    if not raw_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded image is empty.")

    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Image '{safe_name}' exceeds the {limit_mb} MB limit.",
        )

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img_format = (img.format or "").upper()
            if img_format not in PIL_FORMAT_TO_MIME:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Unsupported image format. Only PNG, JPG, WEBP, and GIF are allowed.",
                )
            mime_type, canonical_ext = PIL_FORMAT_TO_MIME[img_format]

            # Resize large static images to keep Gemini payload fast while preserving aspect ratio
            is_animated = getattr(img, "is_animated", False)
            width, height = img.size
            if not is_animated and max(width, height) > MAX_IMAGE_DIMENSION:
                resized = ImageOps.exif_transpose(img)
                resized.thumbnail((MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION), Image.Resampling.LANCZOS)
                out_buf = io.BytesIO()
                save_kwargs = {}
                if img_format == "JPEG":
                    if resized.mode in ("RGBA", "P"):
                        resized = resized.convert("RGB")
                    save_kwargs["quality"] = 90
                resized.save(out_buf, format=img_format, **save_kwargs)
                raw_bytes = out_buf.getvalue()
    except HTTPException:
        raise
    except (UnidentifiedImageError, Exception) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid or corrupted image file '{safe_name}'.",
        ) from exc

    return ValidatedImage(
        data=raw_bytes,
        filename=safe_name,
        mime_type=mime_type,
        extension=canonical_ext,
        file_size=len(raw_bytes),
    )


async def read_and_validate_upload_images(files: list[UploadFile]) -> list[ValidatedImage]:
    """Read up to MAX_IMAGES_PER_MESSAGE UploadFile items and validate each."""
    if len(files) > MAX_IMAGES_PER_MESSAGE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"You can attach at most {MAX_IMAGES_PER_MESSAGE} images per message.",
        )

    validated: list[ValidatedImage] = []
    for upload in files:
        raw_bytes = await upload.read()
        validated.append(
            validate_image_bytes(
                raw_bytes=raw_bytes,
                filename=upload.filename or "upload.png",
                declared_mime=upload.content_type or "",
            )
        )
    return validated


def save_user_image(validated: ValidatedImage, user_id: int) -> Tuple[str, int]:
    """Persist a validated user-uploaded image under uploads/images/<user_id>/."""
    settings = get_settings()
    rel_path = Path("images") / str(user_id) / f"{uuid.uuid4().hex}{validated.extension}"
    dest = settings.UPLOADS_DIR / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(validated.data)
    return rel_path.as_posix(), validated.file_size


def save_generated_image(raw_bytes: bytes, user_id: int, mime_type: str = "image/png") -> Tuple[str, str, int]:
    """Normalize generated/edited bytes to PNG and store under uploads/generated/<user_id>/<uuid>.png."""
    settings = get_settings()
    png_bytes = raw_bytes
    if mime_type.lower() != "image/png":
        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                out = io.BytesIO()
                img.save(out, format="PNG")
                png_bytes = out.getvalue()
        except Exception:
            png_bytes = raw_bytes

    filename = f"{uuid.uuid4().hex}.png"
    rel_path = Path("generated") / str(user_id) / filename
    dest = settings.UPLOADS_DIR / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(png_bytes)
    return rel_path.as_posix(), filename, len(png_bytes)


def resolve_stored_image_path(relative_path: str) -> Path:
    """Resolve a stored image path safely inside UPLOADS_DIR."""
    settings = get_settings()
    base = settings.UPLOADS_DIR.resolve()
    candidate = (base / relative_path).resolve()
    if not str(candidate).startswith(str(base)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid image path.")
    return candidate
