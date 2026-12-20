"""Image intent classification, prompt expansion, and resilient multi-provider image generation/editing."""

import asyncio
import io
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Dict, List, Literal, Optional, Tuple
from urllib.parse import quote

import httpx
from PIL import Image

from app.config import get_settings
from app.services.llm_service import LLMConfigurationError
from app.utils.logger import logger

IntentType = Literal["IMAGE", "EDIT", "CHAT"]

COOLDOWN_SECONDS = 600  # 10 minutes for quota/billing/404/auth errors
TRANSIENT_COOLDOWN_SECONDS = 60  # 1 minute for transient 5xx/timeout/network errors

_IMAGE_VERBS = (
    r"generate|create|make|draw|design|show\s+me|paint|imagine|sketch|render|illustrate|produce|craft|"
    r"generar|crear|dibujar|hacer|créer|dessiner|générer|erstellen|generieren|बनाओ|बनाइए"
)
_IMAGE_NOUNS = (
    r"images?|pictures?|pics?|photos?|photographs?|logos?|posters?|wallpapers?|illustrations?|"
    r"art|artwork|drawings?|icons?|avatars?|banners?|portraits?|sketches?|"
    r"imagen|imágenes|foto|dibujo|bild|तस्वीर|चित्र|画像"
)

_VERB_AND_NOUN_RE = re.compile(
    rf"\b(?:{_IMAGE_VERBS})\b.*\b(?:{_IMAGE_NOUNS})\b|\b(?:{_IMAGE_NOUNS})\b.*\b(?:{_IMAGE_VERBS})\b",
    re.IGNORECASE,
)
_IMAGE_OF_RE = re.compile(
    r"^\s*(?:please\s+)?(?:an?\s+)?(?:image|picture|pic|photo|illustration|drawing|painting|portrait|logo|poster|wallpaper|sketch)\s+of\b",
    re.IGNORECASE,
)
_NOUN_IMAGE_PHRASE_RE = re.compile(
    r"^\s*[a-z0-9][a-z0-9\s,'-]{1,50}\b(?:image|picture|pic|photo|logo|poster|wallpaper|illustration|drawing)\s*[!.]*\s*$",
    re.IGNORECASE,
)

_INFO_OR_CODE_GUARD_RE = re.compile(
    r"^\s*(?:what\s+(?:is|are|does)|who\s+(?:is|are)|why\s+(?:is|are|does|do)|when\s+|where\s+|"
    r"how\s+(?:do|does|did|can|could|would|to|many|much)|"
    r"can\s+you\s+explain|explain|define|compare|difference\s+between|tell\s+me\s+about|"
    r"write\s+(?:a\s+)?(?:python|js|javascript|code|script|function|html|css))\b",
    re.IGNORECASE,
)
_CODE_TECH_TERMS_RE = re.compile(
    r"\b(?:python|javascript|typescript|html|css|sql|react|fastapi|pillow|opencv|pil|numpy|"
    r"resize|compress|compression|sensor|resolution|format|mime|base64|pixel|algorithm|api|tutorial)\b",
    re.IGNORECASE,
)

_EDIT_INTENT_RE = re.compile(
    r"\b(?:edit|change|modify|transform|convert|turn\s+(?:this|it)|make\s+(?:the|it|this)|"
    r"remove|erase|delete|replace|swap|add\s+(?:a|an|the|some)|put\s+(?:a|an|the)|"
    r"recolor|colorize|brighten|darken|blur|sharpen|crop|upscale|restore|fix\s+the|"
    r"background\s+(?:blue|red|green|black|white|transparent|sunset|beach|city|blur))\b",
    re.IGNORECASE,
)
_UNDERSTAND_INTENT_RE = re.compile(
    r"^\s*(?:what|describe|explain|identify|read|transcribe|summarize|list|count|find|is\s+there|are\s+there|tell\s+me)\b",
    re.IGNORECASE,
)


class ImageGenerationError(Exception):
    """User-facing error raised when image generation or editing fails."""

    def __init__(self, message: str, error_code: str = "IMAGE_ERROR") -> None:
        super().__init__(message)
        self.error_code = error_code


class _ProviderFailure(Exception):
    """Internal provider failure carrying cooldown eligibility and plain-language reason."""

    def __init__(
        self,
        reason: str,
        error_code: str = "PROVIDER_ERROR",
        should_cooldown: bool = True,
        cooldown_seconds: int = COOLDOWN_SECONDS,
        fatal_safety: bool = False,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.error_code = error_code
        self.should_cooldown = should_cooldown
        self.cooldown_seconds = cooldown_seconds
        self.fatal_safety = fatal_safety


@dataclass
class GeneratedImageResult:
    """Result returned by image generation or editing."""

    image_bytes: bytes
    mime_type: str
    caption: str
    expanded_prompt: str
    provider: str = ""
    provider_label: str = ""


class ImageProvider(ABC):
    """Base interface for pluggable image generation/editing providers."""

    name: str
    display_name: str
    supports_edit: bool = False

    @abstractmethod
    async def generate_image(
        self,
        prompt: str,
        input_image: Optional[List[Tuple[bytes, str]]] = None,
    ) -> Tuple[bytes, str]:
        """Generate or edit an image and return (image_bytes, mime_type)."""


class GeminiImageProvider(ImageProvider):
    """Gemini / Imagen provider using the google-genai SDK (supports generation & editing)."""

    name = "gemini"
    display_name = "Gemini"
    supports_edit = True

    def _call_sync(
        self,
        api_key: str,
        model_name: str,
        prompt: str,
        input_image: Optional[List[Tuple[bytes, str]]] = None,
    ) -> Tuple[bytes, str]:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)

        if model_name.lower().startswith("imagen") and not input_image:
            resp = client.models.generate_images(
                model=model_name,
                prompt=prompt,
                config=types.GenerateImagesConfig(number_of_images=1, output_mime_type="image/png"),
            )
            generated = getattr(resp, "generated_images", None) or []
            if not generated or not getattr(generated[0], "image", None) or not generated[0].image.image_bytes:
                raise _ProviderFailure(
                    "Gemini Imagen returned no image (possibly filtered by safety checks).",
                    error_code="NO_IMAGE_RETURNED",
                    should_cooldown=False,
                )
            return generated[0].image.image_bytes, "image/png"

        if input_image:
            contents: object = [types.Part.from_bytes(data=data, mime_type=mime) for data, mime in input_image]
            contents.append(prompt)  # type: ignore[union-attr]
        else:
            contents = prompt

        resp = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]),
        )

        prompt_feedback = getattr(resp, "prompt_feedback", None)
        if prompt_feedback and getattr(prompt_feedback, "block_reason", None):
            raise _ProviderFailure(
                "The image request was blocked by Gemini's safety policy.",
                error_code="SAFETY_BLOCK",
                should_cooldown=False,
                fatal_safety=True,
            )

        candidates = getattr(resp, "candidates", None) or []
        if not candidates:
            raise _ProviderFailure("Gemini returned no image candidate.", error_code="NO_IMAGE_RETURNED", should_cooldown=False)

        finish_reason = str(getattr(candidates[0], "finish_reason", "") or "").upper()
        if any(flag in finish_reason for flag in ("SAFETY", "PROHIBITED", "BLOCKLIST", "SPII")):
            raise _ProviderFailure(
                "The generated image was blocked by Gemini's safety policy.",
                error_code="SAFETY_BLOCK",
                should_cooldown=False,
                fatal_safety=True,
            )

        parts = getattr(getattr(candidates[0], "content", None), "parts", None) or []
        for part in parts:
            inline_data = getattr(part, "inline_data", None)
            if inline_data and getattr(inline_data, "data", None):
                return inline_data.data, getattr(inline_data, "mime_type", None) or "image/png"

        raise _ProviderFailure(
            "Gemini returned text without an image.",
            error_code="NO_IMAGE_RETURNED",
            should_cooldown=False,
        )

    async def generate_image(
        self,
        prompt: str,
        input_image: Optional[List[Tuple[bytes, str]]] = None,
    ) -> Tuple[bytes, str]:
        settings = get_settings()
        if not settings.is_gemini_configured:
            raise _ProviderFailure(
                "Gemini API key is not configured.",
                error_code="UNCONFIGURED",
                should_cooldown=False,
            )

        api_key = settings.clean_gemini_api_key(settings.GEMINI_API_KEY)
        model_name = settings.IMAGE_MODEL

        try:
            return await asyncio.to_thread(self._call_sync, api_key, model_name, prompt, input_image)
        except _ProviderFailure:
            raise
        except Exception as exc:
            lower = str(exc).lower()
            if any(tok in lower for tok in ("safety", "prohibited", "policy", "blocked", "rai")):
                raise _ProviderFailure(
                    "The image request was blocked by Gemini's safety policy.",
                    error_code="SAFETY_BLOCK",
                    should_cooldown=False,
                    fatal_safety=True,
                ) from exc
            if any(tok in lower for tok in ("429", "resource_exhausted", "quota", "billing", "rate limit")):
                is_free_tier_zero = "limit: 0" in lower or "free_tier" in lower
                reason = (
                    f"Gemini Free Tier has 0 image quota for {model_name} (429 RESOURCE_EXHAUSTED — enable billing in Google AI Studio)."
                    if is_free_tier_zero
                    else f"Gemini quota/billing limit reached for {model_name} (429 RESOURCE_EXHAUSTED)."
                )
                raise _ProviderFailure(
                    reason,
                    error_code="QUOTA_OR_BILLING",
                    should_cooldown=True,
                    cooldown_seconds=COOLDOWN_SECONDS,
                ) from exc
            if any(tok in lower for tok in ("404", "not_found", "403", "permission_denied", "not supported")):
                raise _ProviderFailure(
                    f"Gemini model '{model_name}' is unavailable for this API key (404/403).",
                    error_code="MODEL_UNAVAILABLE",
                    should_cooldown=True,
                    cooldown_seconds=COOLDOWN_SECONDS,
                ) from exc
            if any(tok in lower for tok in ("timeout", "timed out", "deadline")):
                raise _ProviderFailure(
                    "Gemini image request timed out.",
                    error_code="TIMEOUT",
                    should_cooldown=True,
                    cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
                ) from exc
            raise _ProviderFailure(
                f"Gemini image request failed ({type(exc).__name__}).",
                error_code="PROVIDER_ERROR",
                should_cooldown=True,
                cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
            ) from exc


class HuggingFaceImageProvider(ImageProvider):
    """FLUX.1-schnell via Hugging Face serverless Inference Router API (text-to-image)."""

    name = "huggingface"
    display_name = "Hugging Face (FLUX.1-schnell)"
    supports_edit = False

    @staticmethod
    def _extract_error_detail(resp: httpx.Response) -> str:
        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("error"):
                return str(body["error"])[:200]
        except Exception:
            pass
        return ""

    async def generate_image(
        self,
        prompt: str,
        input_image: Optional[List[Tuple[bytes, str]]] = None,
    ) -> Tuple[bytes, str]:
        if input_image:
            raise _ProviderFailure(
                "Hugging Face text-to-image provider does not support image editing.",
                error_code="EDIT_NOT_SUPPORTED",
                should_cooldown=False,
            )

        settings = get_settings()
        if not settings.is_hf_configured:
            raise _ProviderFailure(
                "HF_API_TOKEN is not configured in backend/.env.",
                error_code="UNCONFIGURED",
                should_cooldown=False,
            )

        token = settings.clean_gemini_api_key(settings.HF_API_TOKEN)
        model_id = settings.HF_IMAGE_MODEL or "black-forest-labs/FLUX.1-schnell"
        url = f"https://router.huggingface.co/hf-inference/models/{model_id}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "image/png",
            "Content-Type": "application/json",
        }
        payload = {
            "inputs": prompt,
            "parameters": {"num_inference_steps": 4},
        }

        resp: Optional[httpx.Response] = None
        max_attempts = 2
        for attempt in range(1, max_attempts + 1):
            try:
                async with httpx.AsyncClient(timeout=45.0) as client:
                    resp = await client.post(url, headers=headers, json=payload)
            except httpx.TimeoutException as exc:
                if attempt < max_attempts:
                    await asyncio.sleep(2.0)
                    continue
                raise _ProviderFailure(
                    "Hugging Face image request timed out after retry.",
                    error_code="TIMEOUT",
                    should_cooldown=True,
                    cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
                ) from exc
            except httpx.HTTPError as exc:
                if attempt < max_attempts:
                    await asyncio.sleep(2.0)
                    continue
                raise _ProviderFailure(
                    f"Network error contacting Hugging Face ({type(exc).__name__}).",
                    error_code="NETWORK_ERROR",
                    should_cooldown=True,
                    cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
                ) from exc

            if resp.status_code in (502, 503, 504) and attempt < max_attempts:
                wait_sec = 2.5
                try:
                    est = float((resp.json() or {}).get("estimated_time", 2.5))
                    wait_sec = max(1.0, min(est, 5.0))
                except Exception:
                    pass
                logger.info("Hugging Face returned HTTP %s; retrying in %.1fs...", resp.status_code, wait_sec)
                await asyncio.sleep(wait_sec)
                continue
            break

        assert resp is not None
        detail = self._extract_error_detail(resp)
        if resp.status_code in (402, 429):
            raise _ProviderFailure(
                f"Hugging Face rate limit or credits exceeded (HTTP {resp.status_code}).",
                error_code="QUOTA_OR_BILLING",
                should_cooldown=True,
                cooldown_seconds=COOLDOWN_SECONDS,
            )
        if resp.status_code in (401, 403):
            raise _ProviderFailure(
                "Hugging Face rejected HF_API_TOKEN (401/403). Ensure the token has 'Make calls to Inference Providers' permission.",
                error_code="AUTH_FAILED",
                should_cooldown=True,
                cooldown_seconds=COOLDOWN_SECONDS,
            )
        if resp.status_code == 404:
            raise _ProviderFailure(
                f"Hugging Face model '{model_id}' was not found (404).",
                error_code="MODEL_UNAVAILABLE",
                should_cooldown=True,
                cooldown_seconds=COOLDOWN_SECONDS,
            )
        if resp.status_code in (500, 502, 503, 504):
            suffix = f": {detail}" if detail else ""
            raise _ProviderFailure(
                f"Hugging Face inference is temporarily unavailable (HTTP {resp.status_code}){suffix}.",
                error_code="SERVICE_UNAVAILABLE",
                should_cooldown=True,
                cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
            )
        if resp.status_code >= 400:
            suffix = f" ({detail})" if detail else ""
            raise _ProviderFailure(
                f"Hugging Face returned HTTP {resp.status_code}{suffix}.",
                error_code="PROVIDER_ERROR",
                should_cooldown=True,
                cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
            )

        ctype = (resp.headers.get("content-type") or "").lower()
        if not ctype.startswith("image/") or not resp.content:
            raise _ProviderFailure(
                "Hugging Face returned a non-image response.",
                error_code="NO_IMAGE_RETURNED",
                should_cooldown=True,
                cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
            )
        return resp.content, ctype.split(";")[0].strip()


class PollinationsProvider(ImageProvider):
    """Best-effort keyless image generation via Pollinations.ai GET endpoint."""

    name = "pollinations"
    display_name = "Pollinations (Best-Effort)"
    supports_edit = False

    async def generate_image(
        self,
        prompt: str,
        input_image: Optional[List[Tuple[bytes, str]]] = None,
    ) -> Tuple[bytes, str]:
        if input_image:
            raise _ProviderFailure(
                "Pollinations provider does not support image editing.",
                error_code="EDIT_NOT_SUPPORTED",
                should_cooldown=False,
            )

        safe_prompt = quote((prompt or "").strip()[:600], safe="")
        url = f"https://image.pollinations.ai/prompt/{safe_prompt}?nologo=true&width=1024&height=1024"

        resp: Optional[httpx.Response] = None
        max_attempts = 2
        for attempt in range(1, max_attempts + 1):
            try:
                async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
                    resp = await client.get(url)
            except httpx.TimeoutException as exc:
                if attempt < max_attempts:
                    logger.info("Pollinations request timed out; retrying...")
                    await asyncio.sleep(2.0)
                    continue
                raise _ProviderFailure(
                    "Pollinations image request timed out after retry.",
                    error_code="TIMEOUT",
                    should_cooldown=True,
                    cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
                ) from exc
            except httpx.HTTPError as exc:
                if attempt < max_attempts:
                    logger.info("Pollinations network error; retrying...")
                    await asyncio.sleep(2.0)
                    continue
                raise _ProviderFailure(
                    f"Network error contacting Pollinations ({type(exc).__name__}).",
                    error_code="NETWORK_ERROR",
                    should_cooldown=True,
                    cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
                ) from exc

            if resp.status_code in (500, 502, 503, 504) and attempt < max_attempts:
                logger.info("Pollinations returned HTTP %s; retrying in 2.0s...", resp.status_code)
                await asyncio.sleep(2.0)
                continue
            break

        assert resp is not None
        if resp.status_code in (402, 429):
            raise _ProviderFailure(
                f"Pollinations free-tier limit reached (HTTP {resp.status_code}).",
                error_code="QUOTA_OR_BILLING",
                should_cooldown=True,
                cooldown_seconds=COOLDOWN_SECONDS,
            )
        if resp.status_code == 404:
            raise _ProviderFailure(
                "Pollinations endpoint returned 404.",
                error_code="MODEL_UNAVAILABLE",
                should_cooldown=True,
                cooldown_seconds=COOLDOWN_SECONDS,
            )
        if resp.status_code in (500, 502, 503, 504):
            raise _ProviderFailure(
                f"Pollinations service is temporarily unavailable (HTTP {resp.status_code}) after retry.",
                error_code="SERVICE_UNAVAILABLE",
                should_cooldown=True,
                cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
            )
        if resp.status_code >= 400:
            raise _ProviderFailure(
                f"Pollinations returned HTTP {resp.status_code}.",
                error_code="PROVIDER_ERROR",
                should_cooldown=True,
                cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
            )

        ctype = (resp.headers.get("content-type") or "").lower().split(";")[0].strip()
        if not ctype.startswith("image/") or not resp.content:
            raise _ProviderFailure(
                "Pollinations returned an invalid or non-image response.",
                error_code="NO_IMAGE_RETURNED",
                should_cooldown=True,
                cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
            )

        try:
            with Image.open(io.BytesIO(resp.content)) as img:
                img.verify()
        except Exception as exc:
            raise _ProviderFailure(
                "Pollinations returned unreadable image bytes.",
                error_code="NO_IMAGE_RETURNED",
                should_cooldown=True,
                cooldown_seconds=TRANSIENT_COOLDOWN_SECONDS,
            ) from exc

        return resp.content, ctype


class ImageService:
    """Handles intent routing, prompt expansion, provider fallback, and cooldowns."""

    def __init__(self) -> None:
        self._providers: Dict[str, ImageProvider] = {
            "gemini": GeminiImageProvider(),
            "huggingface": HuggingFaceImageProvider(),
            "pollinations": PollinationsProvider(),
        }
        # Maps provider cooldown key -> (cooldown_until_monotonic, plain_reason)
        self._cooldowns: Dict[str, Tuple[float, str]] = {}

    def reset_cooldowns(self) -> None:
        """Clear in-memory provider cooldowns (useful in unit tests)."""
        self._cooldowns.clear()

    @staticmethod
    def _provider_cooldown_key(provider_name: str) -> str:
        """Scope cooldown to provider + active model/credential fingerprint so config updates recover immediately."""
        settings = get_settings()
        if provider_name == "gemini":
            key = settings.clean_gemini_api_key(settings.GEMINI_API_KEY)
            return f"gemini:{settings.IMAGE_MODEL}:{len(key)}:{key[-4:] if len(key) >= 4 else ''}"
        if provider_name == "huggingface":
            tok = settings.clean_gemini_api_key(settings.HF_API_TOKEN)
            return f"huggingface:{settings.HF_IMAGE_MODEL}:{len(tok)}:{tok[-4:] if len(tok) >= 4 else ''}"
        return provider_name

    def _is_in_cooldown(self, provider_name: str) -> Optional[str]:
        cd_key = self._provider_cooldown_key(provider_name)
        entry = self._cooldowns.get(cd_key)
        if not entry:
            return None
        expires_at, reason = entry
        if time.monotonic() < expires_at:
            return reason
        self._cooldowns.pop(cd_key, None)
        return None

    def _set_cooldown(self, provider_name: str, reason: str, duration_seconds: int = COOLDOWN_SECONDS) -> None:
        cd_key = self._provider_cooldown_key(provider_name)
        self._cooldowns[cd_key] = (time.monotonic() + max(1, duration_seconds), reason)

    @staticmethod
    def _get_gemini_api_key() -> str:
        settings = get_settings()
        if not settings.is_gemini_configured:
            raise LLMConfigurationError(
                "GEMINI_API_KEY is not configured. Add your Gemini API key in backend/.env to enable AI responses."
            )
        return settings.clean_gemini_api_key(settings.GEMINI_API_KEY)

    @staticmethod
    def classify_intent_fast(message: str, has_attached_images: bool = False) -> Optional[IntentType]:
        """Apply fast keyword/regex intent classification; returns None when ambiguous."""
        text = (message or "").strip()
        if not text:
            return "CHAT"

        if has_attached_images:
            if _EDIT_INTENT_RE.search(text) and not _CODE_TECH_TERMS_RE.search(text):
                return "EDIT"
            if _UNDERSTAND_INTENT_RE.search(text) or "?" in text:
                return "CHAT"
            return None

        if _INFO_OR_CODE_GUARD_RE.search(text):
            return "CHAT"
        if _CODE_TECH_TERMS_RE.search(text) and "?" in text:
            return "CHAT"

        if _VERB_AND_NOUN_RE.search(text):
            return "IMAGE"
        if _IMAGE_OF_RE.search(text):
            return "IMAGE"
        if _NOUN_IMAGE_PHRASE_RE.search(text) and "?" not in text and not _CODE_TECH_TERMS_RE.search(text):
            return "IMAGE"

        if "?" in text and not re.search(rf"\b(?:{_IMAGE_VERBS})\b", text, re.IGNORECASE):
            return "CHAT"

        if re.search(rf"\b(?:{_IMAGE_NOUNS}|{_IMAGE_VERBS})\b", text, re.IGNORECASE):
            return None

        return "CHAT"

    async def classify_intent(self, message: str, has_attached_images: bool = False) -> IntentType:
        """Determine whether a user message is IMAGE, EDIT, or CHAT before any text LLM call."""
        fast = self.classify_intent_fast(message, has_attached_images=has_attached_images)
        if fast is not None:
            return fast

        try:
            api_key = self._get_gemini_api_key()
            settings = get_settings()
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            if has_attached_images:
                prompt = (
                    "The user attached an image and wrote this message:\n"
                    f'"{message[:400]}"\n\n'
                    "Reply with ONLY one word: EDIT (if asking to modify/edit/recolor/remove/add something in the image) "
                    "or CHAT (if asking to describe, analyze, read, or ask questions about the image)."
                )
                allowed = {"EDIT", "CHAT"}
            else:
                prompt = (
                    "Classify this user message. Reply with ONLY one word: IMAGE or CHAT.\n"
                    "- IMAGE: user wants a new image, picture, photo, logo, poster, art, or illustration created.\n"
                    "- CHAT: user is asking a factual, coding, or general question (even if it mentions images).\n\n"
                    f'Message: "{message[:400]}"'
                )
                allowed = {"IMAGE", "CHAT"}

            resp = await asyncio.to_thread(
                client.models.generate_content,
                model=settings.GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=8),
            )
            label = (resp.text or "").strip().upper().split()[0] if (resp.text or "").strip() else "CHAT"
            if label in allowed:
                return label  # type: ignore[return-value]
        except Exception as exc:
            logger.warning("Intent LLM classification fallback defaulted to CHAT: %s", exc)
        return "CHAT"

    async def expand_image_prompt(self, user_prompt: str, is_edit: bool = False) -> str:
        """Expand short image prompts into rich visual descriptions while preserving user intent."""
        cleaned = (user_prompt or "").strip()
        if not cleaned:
            return "A high-quality detailed illustration."
        if is_edit:
            return cleaned

        stripped = re.sub(
            r"^(?:please\s+)?(?:generate|create|make|draw|design|paint|sketch|render|show\s+me)\s+(?:an?\s+)?",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        core = stripped or cleaned

        if len(core.split()) > 20:
            return core

        try:
            api_key = self._get_gemini_api_key()
            settings = get_settings()
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            instruction = (
                "Rewrite the following image request into one concise, vivid image-generation prompt "
                "(30-60 words) specifying subject details, visual style, lighting, colors, and composition. "
                "Keep the exact subject requested by the user. Output ONLY the prompt text, no quotes.\n\n"
                f"User request: {cleaned}"
            )
            resp = await asyncio.to_thread(
                client.models.generate_content,
                model=settings.GEMINI_MODEL,
                contents=instruction,
                config=types.GenerateContentConfig(temperature=0.5, max_output_tokens=160),
            )
            expanded = (resp.text or "").strip().strip('"').strip("'")
            if expanded and len(expanded) > 10:
                return expanded
        except Exception as exc:
            logger.warning("Image prompt expansion fallback used: %s", exc)
        return core

    async def generate_image(
        self,
        prompt: str,
        source_images: Optional[List[Tuple[bytes, str]]] = None,
        expand_prompt: bool = True,
    ) -> GeneratedImageResult:
        """Generate or edit an image using configured providers in IMAGE_PROVIDER_ORDER with 10-min cooldown."""
        settings = get_settings()
        is_edit = bool(source_images)
        final_prompt = await self.expand_image_prompt(prompt, is_edit=is_edit) if expand_prompt else prompt.strip()

        order = settings.image_provider_list
        logger.info("Image %s provider order: %s", "editing" if is_edit else "generation", order)

        failures: List[str] = []
        edit_capable_found = False

        for provider_name in order:
            provider = self._providers.get(provider_name)
            if not provider:
                logger.warning("Unknown image provider '%s' in IMAGE_PROVIDER_ORDER; skipping.", provider_name)
                failures.append(f"{provider_name}: unknown provider")
                continue

            if is_edit and not provider.supports_edit:
                logger.info("Skipping image provider '%s' for edit request (text-to-image only).", provider_name)
                continue

            if is_edit:
                edit_capable_found = True

            cooldown_reason = self._is_in_cooldown(provider_name)
            if cooldown_reason:
                logger.info("Skipping image provider '%s' (cooldown active: %s)", provider_name, cooldown_reason)
                failures.append(f"{provider.display_name}: temporarily paused after recent failure ({cooldown_reason})")
                continue

            try:
                logger.info("Attempting image %s with provider '%s'", "edit" if is_edit else "generation", provider_name)
                img_bytes, mime_type = await provider.generate_image(final_prompt, input_image=source_images)
                logger.info("Image %s succeeded with provider '%s'", "edit" if is_edit else "generation", provider_name)
                caption = (
                    f"Edited image based on: {prompt.strip()}"
                    if is_edit
                    else f"Generated image for: {prompt.strip()}"
                )
                return GeneratedImageResult(
                    image_bytes=img_bytes,
                    mime_type=mime_type,
                    caption=caption,
                    expanded_prompt=final_prompt,
                    provider=provider.name,
                    provider_label=provider.display_name,
                )
            except _ProviderFailure as exc:
                logger.warning(
                    "Image provider '%s' failed (%s): %s",
                    provider_name,
                    exc.error_code,
                    exc.reason,
                )
                if exc.fatal_safety:
                    raise ImageGenerationError(exc.reason, error_code="SAFETY_BLOCK") from exc
                if exc.should_cooldown:
                    self._set_cooldown(provider_name, exc.reason, duration_seconds=exc.cooldown_seconds)
                failures.append(f"{provider.display_name}: {exc.reason}")

        if is_edit:
            detail = "; ".join(failures) if failures else "No editing-capable provider is enabled in IMAGE_PROVIDER_ORDER."
            raise ImageGenerationError(
                "Image editing is not available right now because no editing-capable provider succeeded "
                f"({detail}). Text-to-image fallback providers do not support editing attached images.",
                error_code="EDIT_UNAVAILABLE",
            )

        summary = " | ".join(failures) if failures else "No image providers are configured."
        raise ImageGenerationError(
            f"All image generation providers failed: {summary}",
            error_code="ALL_PROVIDERS_FAILED",
        )


image_service = ImageService()
