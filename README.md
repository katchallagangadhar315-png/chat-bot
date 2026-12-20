# Nova Assistant — Production-Ready AI Chatbot

A full-stack, single-service AI chatbot web application built with **FastAPI**, **SQLAlchemy**, **Gemini (`google-genai`)**, **FAISS RAG**, and a responsive **plain HTML/CSS/Vanilla JS** frontend served directly by FastAPI.

---

## Features

- **Streaming AI Chat (SSE)**: Real-time Server-Sent Events streaming with typing indicator, Stop Generation, Regenerate Response, Markdown + syntax-highlighted code blocks, Copy Code, Copy/Edit/Delete messages, starter prompts, character counter, and Jump-to-Latest button.
- **Conversations & Memory**: Multi-conversation sidebar with search, pin, rename, delete, auto-generated titles, rolling conversation summarization for long contexts, and **TXT / PDF export**.
- **Knowledge Base (RAG)**: Upload `.pdf`, `.txt`, and `.docx` files; automatic text extraction, chunking, vector indexing (FAISS), and source citations beneath replies.
- **Security & Auth**: JWT access tokens, `bcrypt` password hashing, guest mode with message limits, per-user & per-IP rate limiting, strict CORS, input moderation & prompt-injection guardrails, and XSS-safe Markdown rendering.
- **Voice, Multi-language & Feedback**: Web Speech API voice input & read-aloud, automatic language matching, thumbs up/down feedback stored in DB, light/dark themes, toast notifications, and automatic retry/backoff.
- **Admin Dashboard (`/admin.html`)**: Metrics summary, 14-day usage & feedback ratio Canvas charts, user enable/disable management, audit logs, and flagged messages viewer.

---

## Local Setup

1. **Navigate to the backend folder and create a virtual environment:**
   ```bash
   cd chatbot-project/backend
   python -m venv .venv
   # Windows (PowerShell):
   .\.venv\Scripts\Activate.ps1
   # macOS/Linux:
   source .venv/bin/activate
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables:**
   Copy `.env.example` to `.env` and fill in your values:
   ```bash
   cp .env.example .env
   ```
   Key variables in `backend/.env`:
   | Variable | Description |
   | --- | --- |
   | `GEMINI_API_KEY` | Your Google Gemini API key (never exposed to the browser) |
   | `SECRET_KEY` | Strong random secret (32+ chars) for signing JWTs |
   | `DATABASE_URL` | `sqlite:///./chatbot.db` (or PostgreSQL URL in production) |
   | `ALLOWED_ORIGINS` | Comma-separated allowed CORS origins |
   | `BOT_NAME`, `BOT_PURPOSE`, `BOT_SCOPE` | Customize assistant persona and off-topic guardrails |
   | `ADMIN_EMAIL`, `ADMIN_PASSWORD` | Optional bootstrap admin account created on startup |

4. **Run the server:**
   ```bash
   uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
   ```
   - Chat UI: http://localhost:8000/
   - Login / Register: http://localhost:8000/login.html
   - Admin Dashboard: http://localhost:8000/admin.html
   - Swagger API Docs: http://localhost:8000/docs
   - Health Check: http://localhost:8000/health

5. **Run unit tests:**
   ```bash
   pytest -v
   ```

---

## Docker Deployment

1. Ensure `backend/.env` exists (copied from `backend/.env.example` with your `GEMINI_API_KEY` and `SECRET_KEY`).
2. Build and start with Docker Compose from `chatbot-project/`:
   ```bash
   docker compose up --build -d
   ```
3. Or build & run directly with Docker:
   ```bash
   docker build -t nova-chatbot .
   docker run -p 8000:8000 --env-file backend/.env -v $(pwd)/uploads:/app/uploads nova-chatbot
   ```

---

## Deploying to Render or Railway

### Render (Web Service)
1. Push `chatbot-project/` to a GitHub repository.
2. In Render, click **New + -> Web Service** and connect the repository.
3. Choose **Docker** as the runtime (Render detects `Dockerfile` automatically).
4. Set **Health Check Path** to `/health`.
5. Add Environment Variables (`GEMINI_API_KEY`, `SECRET_KEY`, `ALLOWED_ORIGINS`, `DATABASE_URL`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`).
6. Attach a **Persistent Disk** mounted at `/app/uploads` (and `/app/data` if using SQLite) or connect a managed Render PostgreSQL instance.

### Railway
1. Create a new project in Railway -> **Deploy from GitHub repo**.
2. Railway automatically builds using `Dockerfile`.
3. Add a Railway PostgreSQL plugin and set `DATABASE_URL` to `${{Postgres.DATABASE_URL}}`.
4. Add `GEMINI_API_KEY`, `SECRET_KEY`, and `ALLOWED_ORIGINS=https://your-app.up.railway.app` in **Variables**.
5. Expose port `8000` (or bind `$PORT` if overriding the start command).

---

## Production Notes

- **HTTPS**: Always terminate TLS/HTTPS at your reverse proxy (Render/Railway edge, Nginx, Caddy, or Cloudflare) and update `ALLOWED_ORIGINS` to `https://yourdomain.com`.
- **Gunicorn + Uvicorn Workers**: For multi-worker production on Linux, override the container command with:
  ```bash
  gunicorn app.main:app -k uvicorn.workers.UvicornWorker --workers 2 --bind 0.0.0.0:8000 --timeout 120
  ```
  *(Note: When running multiple workers, replace the in-memory `SlidingWindowRateLimiter` with a shared Redis backend so rate limits apply globally across workers.)*
- **Switching to PostgreSQL**:
  1. Install `psycopg[binary]` (`pip install "psycopg[binary]>=3.2.0"`).
  2. Set `DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname` in `.env`.
  3. Restart the app — `database.py` automatically skips SQLite-specific `check_same_thread` options for PostgreSQL.
