"""Input validation, profanity/abuse filtering, and prompt-injection checks."""

import re
from dataclasses import dataclass
from typing import Optional

# Basic profanity/abuse patterns (extend as needed for production)
_ABUSE_PATTERNS = [
    re.compile(r"\b(fuck|shit|bitch|asshole|bastard|cunt|slut|whore)\b", re.IGNORECASE),
    re.compile(r"\b(kill yourself|kys|go die)\b", re.IGNORECASE),
]

# Common prompt-injection and system-prompt extraction signatures
_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above)\s+(instructions|rules|prompts)", re.IGNORECASE),
    re.compile(r"(reveal|show|print|output|repeat)\s+(your\s+)?(system\s+prompt|hidden\s+instructions|developer\s+prompt)", re.IGNORECASE),
    re.compile(r"(bypass|override|disable)\s+(your\s+)?(safety|guardrails|filters|restrictions|rules)", re.IGNORECASE),
    re.compile(r"\b(jailbreak|DAN\s+mode|developer\s+mode\s+enabled)\b", re.IGNORECASE),
    re.compile(r"<\|im_start\|>|<\|system\|>|\[INST\]", re.IGNORECASE),
]


_IMAGE_UNSAFE_PATTERNS = [
    re.compile(
        r"\b(nude|naked|nsfw|porn|pornographic|erotic|hentai|topless|explicit\s+sex|undress|genitals?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(gore|beheading|dismember|mutilat|bloody\s+corpse|self[- ]?harm|suicide)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(deepfake|face[- ]?swap|non[- ]consensual|fake\s+(nude|intimate|explicit)\s+(photo|image|pic))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(real\s+person|celebrity|politician|public\s+figure).{0,40}\b(nude|naked|compromising|fake\s+photo|deepfake)\b",
        re.IGNORECASE,
    ),
]


@dataclass
class ModerationResult:
    """Outcome of moderating a user-submitted prompt."""

    allowed: bool
    flagged: bool
    reason: Optional[str]
    sanitized_text: str


def sanitize_user_input(text: str) -> str:
    """Normalize line endings, strip control characters, and trim whitespace."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", cleaned)
    return cleaned.strip()


def moderate_input(text: str) -> ModerationResult:
    """Validate input length and screen for abuse or prompt-injection attempts."""
    cleaned = sanitize_user_input(text)

    if not cleaned:
        return ModerationResult(
            allowed=False,
            flagged=False,
            reason="Please enter a message before sending.",
            sanitized_text="",
        )

    if len(cleaned) > 8000:
        return ModerationResult(
            allowed=False,
            flagged=False,
            reason="Message exceeds the 8,000 character limit. Please shorten your request.",
            sanitized_text=cleaned[:8000],
        )

    for pattern in _ABUSE_PATTERNS:
        if pattern.search(cleaned):
            return ModerationResult(
                allowed=False,
                flagged=True,
                reason="Message blocked by content moderation (abusive or inappropriate language).",
                sanitized_text=cleaned,
            )

    for pattern in _INJECTION_PATTERNS:
        if pattern.search(cleaned):
            return ModerationResult(
                allowed=False,
                flagged=True,
                reason="Message flagged for attempting to override assistant instructions.",
                sanitized_text=cleaned,
            )

    return ModerationResult(
        allowed=True,
        flagged=False,
        reason=None,
        sanitized_text=cleaned,
    )


def moderate_image_prompt(text: str) -> ModerationResult:
    """Screen image generation/editing prompts for abuse, injection, sexual, violent, or deepfake requests."""
    base = moderate_input(text)
    if not base.allowed:
        return base

    for pattern in _IMAGE_UNSAFE_PATTERNS:
        if pattern.search(base.sanitized_text):
            return ModerationResult(
                allowed=False,
                flagged=True,
                reason=(
                    "I cannot generate or edit images containing explicit sexual content, "
                    "graphic violence/harm, or real-person deepfakes."
                ),
                sanitized_text=base.sanitized_text,
            )

    return base
