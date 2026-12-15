# Paperless

[![CI](https://github.com/rmarufs/paperless/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/rmarufs/paperless/actions/workflows/ci.yml)

A personal document workspace with search and chat. Upload files, ask questions, and get answers with citations. Clicking a citation opens the document at the exact spot with the quote highlighted. If the answer isn't in your files, the chat says so.

## Features

- **7 formats:** PDF, DOC, DOCX, TXT, XLS, XLSX, CSV. Originals aren't stored, only cleaned Markdown and addressable chunks.
- **Collections & search:** fuzzy title search (`pg_trgm`) and full-text search (Russian, English, simple).
- **Viewer:** table of contents, PDF pages, Excel sheets, precise multi-span quote highlighting with "Fragment i of N" navigation.
- **Cited chat:** concise answers grounded strictly in your files, up to 6 tool steps per answer (`list_files`, `search_documents`, `get_file_structure`, `query_table`), relevance threshold filtering, live Markdown SSE streaming, server-side citation checks, and one source card per file.
- **UI & security:** RU/EN, light/dark (OLED)/system themes, responsive layout, RLS data isolation, CSRF, CSP, rate limiting, and optional guest mode (behind `GUEST_MODE_ENABLED`, off by default).

## Stack

Python 3.14 · FastAPI · PostgreSQL 17 (`pg_trgm`, RLS) · SQLAlchemy 2.0 async + Alembic · Jinja2 + vanilla JS (no bundler) · Supabase Auth · OpenRouter · Ruff, mypy (strict), Pytest, Playwright

## Limits

- 100 files per user, 9 MB per file, 2M characters per file
- 30 chat questions/day, 14 saved chats (oldest is dropped when a 15th is created)

## Quick start (macOS)

```bash
brew install postgresql@17 && brew services start postgresql@17

createdb paperless && createdb paperless_test
psql -d paperless -c "CREATE EXTENSION IF NOT EXISTS pg_trgm;"
psql -d paperless_test -c "CREATE EXTENSION IF NOT EXISTS pg_trgm;"
psql -d postgres -c "CREATE ROLE paperless_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;"

python3.14 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
playwright install chromium

cp .env.example .env
alembic upgrade head
uvicorn app.main:app --reload
```

Open **http://localhost:8000** (not `127.0.0.1`, so cookies and `Origin` match `APP_BASE_URL`).

No external services needed for local dev: keep `AUTH_PROVIDER=fake` (email confirmation and password reset links print to the terminal) and set `LLM_PROVIDER=fake` with `FAKE_LLM_MODE=search`, or add an `OPENROUTER_API_KEY`.

## Checks & tests

```bash
ruff check . && ruff format --check . && mypy app && pytest
```

Tests use the `paperless_test` database and local fakes, so no internet access is needed.

## Key environment variables

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` / `MIGRATION_DATABASE_URL` | App connection (`paperless_app`, no `BYPASSRLS`) / owner connection for migrations |
| `AUTH_PROVIDER` | `supabase` or `fake` (`fake` is blocked in production) |
| `LLM_PROVIDER` | `openrouter` or `fake` (`fake` is blocked in production) |
| `OPENROUTER_API_KEY` | Required in production |
| `LLM_MODELS` | Comma-separated OpenRouter models in priority order |
| `SUPABASE_URL` / `SUPABASE_ANON_KEY` | Supabase project (anon key only, never `service_role`) |
| `APP_BASE_URL` | Base URL for email links and `Origin` checks |
| `SECRET_KEY` | CSRF signing secret, at least 32 characters (required in production) |
| `TRUST_PROXY` | Trust `X-Forwarded-For` (set `true` behind Render) |
| `GUEST_MODE_ENABLED` | Enable anonymous guest mode (`false` by default; see `GUEST_*` and `GUEST_IP_HASH_SALT` in `.env.example`) |

See `.env.example` for the full list, including the test DB URLs, guest limits, size limits and timeouts.

## Deployment

Deployed on Render (Docker, `frankfurt` / EU Central region) with Supabase (PostgreSQL + Auth) and Gmail SMTP. Guest mode (`GUEST_MODE_ENABLED`) is kept disabled in production until stages 11.4–11.6 are complete. See `docs/deploy.md` for the full setup and deployment guide.

## Known limitations

- **No OCR:** scanned PDFs without a text layer are rejected, and embedded images become an "Image" placeholder.
- **Free models** may be slow or overloaded; the app falls back to the next model in `LLM_MODELS`.