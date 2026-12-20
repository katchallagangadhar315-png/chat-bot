"""Unit and integration tests for image understanding, generation, editing, intent routing, and security."""

import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.database import Base, ensure_schema_compatible, get_db
from app.main import app
from app.routers import chat_router, image_router
from app.services.image_service import GeneratedImageResult, ImageGenerationError, image_service
from app.utils.rate_limiter import image_rate_limiter, rate_limiter


def _make_png_bytes(color=(255, 0, 0), size=(32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def img_test_env(monkeypatch):
    rate_limiter.reset()
    image_rate_limiter.reset()
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        db_path = tmp_path / "test_images.db"
        uploads_dir = tmp_path / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)

        settings = get_settings()
        monkeypatch.setattr(settings, "UPLOADS_DIR", uploads_dir)
        monkeypatch.setattr(settings, "MAX_IMAGE_MB", 1)
        monkeypatch.setattr(settings, "IMAGE_RATE_LIMIT_PER_HOUR", 5)
        monkeypatch.setattr(settings, "ALLOW_GUEST_IMAGE_GENERATION", False)

        engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
        TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        Base.metadata.create_all(bind=engine)
        ensure_schema_compatible(engine)

        def override_get_db():
            db = TestingSession()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        monkeypatch.setattr(chat_router, "SessionLocal", TestingSession)

        with TestClient(app) as tc:
            yield tc, uploads_dir

        app.dependency_overrides.clear()
        engine.dispose()


def _auth_headers(tc: TestClient, email="imguser@example.com", username="ImgUser") -> dict:
    resp = tc.post(
        "/api/auth/register",
        json={"email": email, "username": username, "password": "Password123!"},
    )
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_intent_detection_rules():
    assert image_service.classify_intent_fast("generate cat image") == "IMAGE"
    assert image_service.classify_intent_fast("draw a logo for a coffee shop") == "IMAGE"
    assert image_service.classify_intent_fast("generate an image of a sunset over mountains") == "IMAGE"
    assert image_service.classify_intent_fast("cat image") == "IMAGE"
    assert image_service.classify_intent_fast("image of a futuristic city") == "IMAGE"
    assert image_service.classify_intent_fast("make a poster for jazz night") == "IMAGE"

    # Informational & coding questions must remain CHAT
    assert image_service.classify_intent_fast("what is an image sensor?") == "CHAT"
    assert image_service.classify_intent_fast("how do I resize an image in Python?") == "CHAT"
    assert image_service.classify_intent_fast("explain JPEG image compression") == "CHAT"

    # With attached images
    assert image_service.classify_intent_fast("make the background blue", has_attached_images=True) == "EDIT"
    assert image_service.classify_intent_fast("remove the text", has_attached_images=True) == "EDIT"
    assert image_service.classify_intent_fast("what is in this image?", has_attached_images=True) == "CHAT"
    assert image_service.classify_intent_fast("", has_attached_images=True) == "CHAT"


def test_image_upload_validation_and_understanding_stream(img_test_env):
    tc, _ = img_test_env
    headers = _auth_headers(tc)

    # Wrong file type rejected
    bad_type = tc.post(
        "/api/chat/stream",
        data={"message": "describe this"},
        files=[("files", ("notes.txt", b"not an image", "text/plain"))],
        headers=headers,
    )
    assert bad_type.status_code == 400

    # Spoofed .png containing text rejected
    spoofed = tc.post(
        "/api/chat/stream",
        data={"message": "describe this"},
        files=[("files", ("fake.png", b"plain text pretending to be png", "image/png"))],
        headers=headers,
    )
    assert spoofed.status_code == 400

    # Oversized file (>1 MB in test_env) rejected
    oversized = tc.post(
        "/api/chat/stream",
        data={"message": "describe this"},
        files=[("files", ("big.png", b"\x89PNG\r\n\x1a\n" + (b"0" * (1024 * 1024 + 50)), "image/png"))],
        headers=headers,
    )
    assert oversized.status_code == 413

    # Valid PNG with empty message -> defaults prompt and streams multimodal answer
    png_bytes = _make_png_bytes()

    async def fake_stream(messages, rag_chunks, summary=None, image_parts_by_msg_id=None):
        assert image_parts_by_msg_id
        yield "It is a solid red square."

    async def fake_title(_text):
        return "Red Square Description"

    with patch.object(chat_router.llm_service, "stream_reply", side_effect=fake_stream), patch.object(
        chat_router.llm_service, "generate_title", side_effect=fake_title
    ):
        resp = tc.post(
            "/api/chat/stream",
            data={"message": "", "use_rag": "false"},
            files=[("files", ("red.png", png_bytes, "image/png"))],
            headers=headers,
        )
        assert resp.status_code == 200
        events = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]
        meta_evt = next(e for e in events if e["type"] == "meta")
        assert meta_evt["intent"] == "CHAT"
        assert len(meta_evt["attachments"]) == 1
        img_url = meta_evt["attachments"][0]["url"]
        conv_id = meta_evt["conversation_id"]

    # Image is served to owner, forbidden to another user
    assert tc.get(img_url, headers=headers).status_code == 200
    other_headers = _auth_headers(tc, email="other@example.com", username="Other")
    assert tc.get(img_url, headers=other_headers).status_code == 403

    # Default prompt persisted on conversation
    detail = tc.get(f"/api/conversations/{conv_id}", headers=headers).json()
    assert detail["messages"][0]["content"] == "Describe this image and mention anything important."
    assert len(detail["messages"][0]["attachments"]) == 1


def test_image_generation_edit_moderation_guest_and_errors(img_test_env, monkeypatch):
    tc, uploads_dir = img_test_env
    headers = _auth_headers(tc)
    png_bytes = _make_png_bytes((0, 120, 255))

    # Blocked prompt refused politely
    blocked = tc.post(
        "/api/chat/stream",
        json={"message": "generate a deepfake photo of a celebrity"},
        headers=headers,
    )
    assert blocked.status_code == 400

    # Guest blocked when ALLOW_GUEST_IMAGE_GENERATION is False
    guest_tok = tc.post("/api/auth/guest").json()["access_token"]
    g_headers = {"Authorization": f"Bearer {guest_tok}"}
    guest_blocked = tc.post(
        "/api/chat/stream",
        json={"message": "generate cat image"},
        headers=g_headers,
    )
    assert guest_blocked.status_code == 403

    # Image generation in /api/chat/stream routes BEFORE text LLM and saves PNG
    async def fake_gen(prompt, source_images=None, expand_prompt=True):
        return GeneratedImageResult(
            image_bytes=png_bytes,
            mime_type="image/png",
            caption="A cozy cat sitting by a sunny window.",
            expanded_prompt="Detailed photo of a cozy cat sitting by a sunny window.",
        )

    async def fake_title(_text):
        return "Cat Portrait"

    with patch.object(image_router.image_service, "generate_image", side_effect=fake_gen), patch.object(
        image_router.llm_service, "generate_title", side_effect=fake_title
    ), patch.object(chat_router.llm_service, "stream_reply") as mock_text_stream:
        resp = tc.post(
            "/api/chat/stream",
            json={"message": "generate cat image"},
            headers=headers,
        )
        assert resp.status_code == 200
        mock_text_stream.assert_not_called()
        events = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]
        types = [e["type"] for e in events]
        assert "status" in types
        assert "image_result" in types
        img_evt = next(e for e in events if e["type"] == "image_result")
        conv_id = img_evt["conversation_id"]
        gen_url = img_evt["image_url"]

    # Generated image persisted in DB, disk (uploads/generated/...), and downloadable
    assert tc.get(gen_url, headers=headers).status_code == 200
    generated_files = list((uploads_dir / "generated").rglob("*.png"))
    assert len(generated_files) == 1

    conv_detail = tc.get(f"/api/conversations/{conv_id}", headers=headers).json()
    assistant_msg = conv_detail["messages"][1]
    assert assistant_msg["image_url"] == gen_url
    assert assistant_msg["message_type"] == "image_generation"

    # Image edit via /api/chat/image
    with patch.object(image_router.image_service, "generate_image", side_effect=fake_gen), patch.object(
        image_router.llm_service, "generate_title", side_effect=fake_title
    ):
        edit_resp = tc.post(
            "/api/chat/image",
            data={"message": "make the background blue"},
            files=[("files", ("cat.png", png_bytes, "image/png"))],
            headers=headers,
        )
        assert edit_resp.status_code == 200
        edit_body = edit_resp.json()
        assert edit_body["message_type"] == "image_edit"
        assert edit_body["image_url"].startswith("/api/images/")

    # Real error reason surfaced when API rejects image model (e.g. quota/billing)
    with patch.object(
        image_router.image_service,
        "generate_image",
        side_effect=ImageGenerationError(
            "Image generation quota or billing is not enabled (429 RESOURCE_EXHAUSTED).",
            error_code="QUOTA_OR_BILLING",
        ),
    ), patch.object(image_router.llm_service, "generate_title", side_effect=fake_title):
        err_resp = tc.post(
            "/api/chat/stream",
            json={"message": "draw a logo for a coffee shop"},
            headers=headers,
        )
        assert err_resp.status_code == 200
        assert "QUOTA_OR_BILLING" in err_resp.text
        assert "429 RESOURCE_EXHAUSTED" in err_resp.text


def test_backward_compatible_sqlite_migration():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "legacy.db"
        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE messages ("
                    "id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL, "
                    "role VARCHAR(20) NOT NULL, content TEXT NOT NULL)"
                )
            )
            conn.execute(
                text("INSERT INTO messages (id, conversation_id, role, content) VALUES (1, 1, 'user', 'legacy msg')")
            )

        ensure_schema_compatible(engine)
        with engine.connect() as conn:
            cols = {row[1] for row in conn.execute(text("PRAGMA table_info(messages)")).fetchall()}
            assert {"attachments_json", "image_url", "image_prompt", "message_type"}.issubset(cols)
            row = conn.execute(text("SELECT content FROM messages WHERE id = 1")).fetchone()
            assert row[0] == "legacy msg"
        engine.dispose()


@pytest.mark.anyio
async def test_provider_fallback_cooldown_and_edit_guard(monkeypatch):
    from app.services.image_service import _ProviderFailure

    image_service.reset_cooldowns()
    settings = get_settings()
    monkeypatch.setattr(settings, "IMAGE_PROVIDER_ORDER", "gemini,huggingface,pollinations")

    png_bytes = _make_png_bytes((40, 200, 90))
    gemini_calls = 0

    async def gemini_429(prompt, input_image=None):
        nonlocal gemini_calls
        gemini_calls += 1
        raise _ProviderFailure(
            "Gemini quota/billing limit reached (429 RESOURCE_EXHAUSTED).",
            error_code="QUOTA_OR_BILLING",
            should_cooldown=True,
        )

    async def hf_unconfigured(prompt, input_image=None):
        raise _ProviderFailure("HF_API_TOKEN is not configured.", error_code="UNCONFIGURED", should_cooldown=False)

    async def pollinations_ok(prompt, input_image=None):
        return png_bytes, "image/png"

    monkeypatch.setattr(image_service._providers["gemini"], "generate_image", gemini_429)
    monkeypatch.setattr(image_service._providers["huggingface"], "generate_image", hf_unconfigured)
    monkeypatch.setattr(image_service._providers["pollinations"], "generate_image", pollinations_ok)

    # First generation: Gemini fails (429 -> enters cooldown), HF unconfigured, Pollinations succeeds
    res1 = await image_service.generate_image("cat sitting on a sofa", expand_prompt=False)
    assert res1.provider == "pollinations"
    assert res1.image_bytes == png_bytes
    assert gemini_calls == 1

    # Second generation: Gemini skipped due to 10-min cooldown (gemini_calls stays 1!)
    res2 = await image_service.generate_image("another cat", expand_prompt=False)
    assert res2.provider == "pollinations"
    assert gemini_calls == 1

    # Edit request: must NOT fall back to Pollinations/HF; returns clear edit-unavailable error
    with pytest.raises(ImageGenerationError) as exc_info:
        await image_service.generate_image("make background blue", source_images=[(png_bytes, "image/png")], expand_prompt=False)
    assert exc_info.value.error_code == "EDIT_UNAVAILABLE"
    assert "editing" in str(exc_info.value).lower()

    image_service.reset_cooldowns()


@pytest.mark.anyio
async def test_hf_and_pollinations_503_retry_and_config_scoped_cooldown(monkeypatch):
    import httpx
    from app.config import Settings
    from app.services.image_service import HuggingFaceImageProvider, PollinationsProvider

    # Verify HF_API_TOKEN cleaning & placeholder check
    s_placeholder = Settings(HF_API_TOKEN="your_huggingface_token_here")
    assert s_placeholder.is_hf_configured is False
    s_real = Settings(HF_API_TOKEN='  "hf_test_token_123"  ')
    assert s_real.HF_API_TOKEN == "hf_test_token_123"
    assert s_real.is_hf_configured is True

    png_bytes = _make_png_bytes((20, 120, 220))
    settings = get_settings()
    monkeypatch.setattr(settings, "HF_API_TOKEN", "hf_test_token_123")

    # Mock asyncio.sleep so retries run instantaneously
    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.services.image_service.asyncio.sleep", fast_sleep)

    # HuggingFace: 503 cold-start on attempt 1 -> succeeds on attempt 2
    hf_calls = 0

    class FakeHFClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            nonlocal hf_calls
            hf_calls += 1
            if hf_calls == 1:
                return httpx.Response(503, json={"error": "Model loading", "estimated_time": 1.0})
            return httpx.Response(200, headers={"content-type": "image/png"}, content=png_bytes)

    monkeypatch.setattr("app.services.image_service.httpx.AsyncClient", FakeHFClient)
    hf_provider = HuggingFaceImageProvider()
    out_bytes, out_mime = await hf_provider.generate_image("a red fox")
    assert hf_calls == 2
    assert out_bytes == png_bytes
    assert out_mime == "image/png"

    # Pollinations: 503 on attempt 1 -> succeeds on attempt 2; and when both fail with 503 -> clear message
    poll_calls = 0

    class FakePollinationsRetryOK:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            nonlocal poll_calls
            poll_calls += 1
            if poll_calls == 1:
                return httpx.Response(503)
            return httpx.Response(200, headers={"content-type": "image/png"}, content=png_bytes)

    monkeypatch.setattr("app.services.image_service.httpx.AsyncClient", FakePollinationsRetryOK)
    poll_provider = PollinationsProvider()
    p_bytes, p_mime = await poll_provider.generate_image("a blue bird")
    assert poll_calls == 2
    assert p_bytes == png_bytes
    assert p_mime == "image/png"

    class FakePollinations503:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url):
            return httpx.Response(503)

    monkeypatch.setattr("app.services.image_service.httpx.AsyncClient", FakePollinations503)
    from app.services.image_service import _ProviderFailure

    with pytest.raises(_ProviderFailure) as p_err:
        await poll_provider.generate_image("a green tree")
    assert "503" in p_err.value.reason
    assert "after retry" in p_err.value.reason
    assert p_err.value.cooldown_seconds == 60

    # Changing IMAGE_MODEL changes cooldown key so Gemini immediately recovers on config change
    image_service.reset_cooldowns()
    monkeypatch.setattr(settings, "IMAGE_MODEL", "gemini-2.5-flash-image")
    image_service._set_cooldown("gemini", "old failure")
    assert image_service._is_in_cooldown("gemini") == "old failure"
    monkeypatch.setattr(settings, "IMAGE_MODEL", "gemini-3.1-flash-image")
    assert image_service._is_in_cooldown("gemini") is None
    image_service.reset_cooldowns()
