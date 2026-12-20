"""RAG service: document text extraction, chunking, embeddings, and FAISS vector search."""

import hashlib
import json
import math
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from docx import Document as DocxDocument
from pypdf import PdfReader

from app.config import get_settings
from app.utils.logger import logger

try:
    import faiss  # type: ignore

    HAS_FAISS = True
except ImportError:
    faiss = None
    HAS_FAISS = False


class RagService:
    """Simple, persistent FAISS-backed retrieval service with numpy fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._chunks: List[Dict[str, Any]] = []
        self._index: Any = None
        self._dim: Optional[int] = None
        self._loaded = False

    def _store_dir(self) -> Path:
        settings = get_settings()
        path = settings.UPLOADS_DIR / "vector_store"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _chunks_path(self) -> Path:
        return self._store_dir() / "chunks.json"

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        chunks_file = self._chunks_path()
        if chunks_file.exists():
            try:
                data = json.loads(chunks_file.read_text(encoding="utf-8"))
                self._chunks = data.get("chunks", [])
                self._dim = data.get("dim")
            except Exception:
                logger.exception("Failed to load vector store metadata; resetting empty store.")
                self._chunks = []
                self._dim = None
        self._rebuild_index()
        self._loaded = True

    def _save(self) -> None:
        payload = {"dim": self._dim, "chunks": self._chunks}
        self._chunks_path().write_text(json.dumps(payload), encoding="utf-8")

    def _rebuild_index(self) -> None:
        if not self._chunks:
            self._index = None
            return
        vectors = np.array([c["embedding"] for c in self._chunks], dtype="float32")
        if vectors.ndim != 2 or vectors.shape[0] == 0:
            self._index = None
            return
        self._dim = int(vectors.shape[1])
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        normalized = vectors / norms

        if HAS_FAISS:
            index = faiss.IndexFlatIP(self._dim)
            index.add(normalized)
            self._index = index
        else:
            self._index = normalized

    @staticmethod
    def extract_text(file_path: Path, file_type: str) -> str:
        """Extract plain text from .txt, .pdf, or .docx files."""
        ext = file_type.lower().lstrip(".")
        if ext == "txt":
            return file_path.read_text(encoding="utf-8", errors="replace")
        if ext == "pdf":
            reader = PdfReader(str(file_path))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n\n".join(pages).strip()
        if ext == "docx":
            doc = DocxDocument(str(file_path))
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            return "\n\n".join(paragraphs).strip()
        raise ValueError(f"Unsupported file type: {file_type}")

    @staticmethod
    def chunk_text(text: str, chunk_size: int = 600, overlap: int = 100) -> List[str]:
        """Split text into overlapping chunks preserving word boundaries where possible."""
        normalized = re.sub(r"\s+", " ", text).strip()
        if not normalized:
            return []
        if len(normalized) <= chunk_size:
            return [normalized]

        chunks: List[str] = []
        start = 0
        text_len = len(normalized)
        while start < text_len:
            end = min(start + chunk_size, text_len)
            if end < text_len:
                split_at = normalized.rfind(" ", start + chunk_size // 2, end)
                if split_at != -1:
                    end = split_at
            chunk = normalized[start:end].strip()
            if chunk:
                chunks.append(chunk)
            if end >= text_len:
                break
            start = max(end - overlap, start + 1)
        return chunks

    @staticmethod
    def _fallback_embedding(text: str, dim: int = 256) -> List[float]:
        """Deterministic hashed token/trigram embedding used when no API key is configured."""
        vec = [0.0] * dim
        tokens = re.findall(r"\w+", text.lower())
        features = list(tokens)
        for token in tokens:
            if len(token) >= 3:
                features.extend(token[i : i + 3] for i in range(len(token) - 2))
        if not features:
            return vec
        for feat in features:
            digest = hashlib.sha256(feat.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "little") % dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def _embed_texts(self, texts: List[str]) -> List[List[float]]:
        """Generate embeddings via Gemini API if configured, else deterministic local fallback."""
        settings = get_settings()
        api_key = settings.clean_gemini_api_key(settings.GEMINI_API_KEY)
        has_real_key = settings.is_gemini_configured

        if has_real_key:
            try:
                from google import genai

                client = genai.Client(api_key=api_key)
                response = client.models.embed_content(
                    model=settings.GEMINI_EMBEDDING_MODEL,
                    contents=texts,
                )
                embeddings = [list(e.values) for e in response.embeddings]
                if embeddings and (self._dim is None or len(embeddings[0]) == self._dim):
                    return embeddings
                if embeddings:
                    # Dimension changed (e.g., switched from fallback to Gemini): match existing or re-embed
                    logger.info("Embedding dimension updated to %s", len(embeddings[0]))
                    return embeddings
            except Exception as exc:
                logger.warning("Gemini embedding failed, using local fallback: %s", exc)

        target_dim = self._dim or 256
        return [self._fallback_embedding(t, dim=target_dim) for t in texts]

    def index_document(
        self,
        document_id: int,
        user_id: int,
        filename: str,
        text: str,
        is_global: bool = False,
    ) -> int:
        """Chunk, embed, and store a document in the vector index. Returns chunk count."""
        chunks = self.chunk_text(text)
        if not chunks:
            return 0

        with self._lock:
            self._ensure_loaded()
            embeddings = self._embed_texts(chunks)
            emb_dim = len(embeddings[0])

            # If existing chunks have a different embedding dimension, re-align safely
            if self._chunks and self._dim and self._dim != emb_dim:
                existing_texts = [c["text"] for c in self._chunks]
                re_embedded = self._embed_texts(existing_texts)
                for c, emb in zip(self._chunks, re_embedded):
                    c["embedding"] = emb
                self._dim = len(re_embedded[0])

            self._dim = emb_dim
            for idx, (chunk_text, emb) in enumerate(zip(chunks, embeddings)):
                self._chunks.append(
                    {
                        "document_id": document_id,
                        "user_id": user_id,
                        "is_global": is_global,
                        "filename": filename,
                        "chunk_index": idx,
                        "text": chunk_text,
                        "embedding": emb,
                    }
                )
            self._rebuild_index()
            self._save()
        return len(chunks)

    def remove_document(self, document_id: int) -> None:
        """Delete all chunks associated with a document and rebuild the index."""
        with self._lock:
            self._ensure_loaded()
            before = len(self._chunks)
            self._chunks = [c for c in self._chunks if c["document_id"] != document_id]
            if len(self._chunks) != before:
                if not self._chunks:
                    self._dim = None
                self._rebuild_index()
                self._save()

    def search(
        self,
        query: str,
        user_id: int,
        top_k: int = 4,
        min_score: float = 0.15,
    ) -> List[Dict[str, Any]]:
        """Retrieve top-k relevant document chunks accessible to the user."""
        with self._lock:
            self._ensure_loaded()
            if not self._chunks or self._index is None:
                return []

            query_emb = self._embed_texts([query])[0]
            q_vec = np.array([query_emb], dtype="float32")
            if self._dim and q_vec.shape[1] != self._dim:
                q_vec = np.array([self._fallback_embedding(query, dim=self._dim)], dtype="float32")
            q_norm = np.linalg.norm(q_vec, axis=1, keepdims=True)
            q_norm[q_norm == 0] = 1.0
            q_vec = q_vec / q_norm

            k = min(len(self._chunks), max(top_k * 4, 12))
            if HAS_FAISS:
                scores, indices = self._index.search(q_vec, k)
                pairs = list(zip(indices[0].tolist(), scores[0].tolist()))
            else:
                sims = (self._index @ q_vec.T).reshape(-1)
                top_indices = np.argsort(-sims)[:k].tolist()
                pairs = [(idx, float(sims[idx])) for idx in top_indices]

            query_terms = set(re.findall(r"\w{3,}", query.lower()))
            results: List[Dict[str, Any]] = []
            for idx, score in pairs:
                if idx < 0 or idx >= len(self._chunks):
                    continue
                chunk = self._chunks[idx]
                if chunk["user_id"] != user_id and not chunk.get("is_global", False):
                    continue

                # Light lexical overlap boost for exact keyword hits
                chunk_terms = set(re.findall(r"\w{3,}", chunk["text"].lower()))
                overlap_bonus = 0.0
                if query_terms and chunk_terms:
                    overlap_bonus = 0.2 * (len(query_terms & chunk_terms) / len(query_terms))
                combined_score = float(score) + overlap_bonus

                if combined_score < min_score:
                    continue

                snippet = chunk["text"][:240] + ("..." if len(chunk["text"]) > 240 else "")
                results.append(
                    {
                        "document_id": chunk["document_id"],
                        "filename": chunk["filename"],
                        "snippet": snippet,
                        "full_text": chunk["text"],
                        "score": round(combined_score, 4),
                    }
                )
                if len(results) >= top_k:
                    break

            return results


rag_service = RagService()
