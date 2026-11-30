# Paperless

Paperless — личное пространство для документов с поиском и чатом. Пользователь загружает файлы, задаёт вопросы в чате и получает ответы со ссылками на конкретные источники в документах. Нажатие на ссылку открывает документ на нужном месте с подсвеченной цитатой; если сведений в файлах нет, чат честно сообщает об этом.

## Возможности

- **Загрузка и разбор 7 форматов:** PDF, DOC, DOCX, TXT, XLS, XLSX, CSV (оригиналы не хранятся, сохраняются только очищенный Markdown и фрагменты с адресами).
- **Коллекции и поиск:** стартовая коллекция «Личное», пользовательские коллекции, нечёткий поиск по названию (`pg_trgm`) и полнотекстовый поиск по содержимому (`russian`, `english`, `simple`).
- **Просмотр документов:** оглавление, страницы PDF, листы Excel, подсветка цитат и переход между найденными фрагментами.
- **Чат со ссылками:** до 3 поисков за ответ, потоковая выдача (SSE), серверная проверка ссылок, полноэкранный режим и боковая панель на ПК.
- **Оформление и защита:** RU/EN, светлая, тёмная (OLED) и системная тема, адаптивная вёрстка (ПК и телефон), изоляция данных через RLS, CSRF, CSP и ограничения частоты запросов.

## Стек

- **Backend:** Python 3.14, FastAPI, Uvicorn, Pydantic v2, pydantic-settings
- **База данных:** PostgreSQL 17 (`pg_trgm`, RLS), SQLAlchemy 2.0 (async) + asyncpg, Alembic
- **Фронтенд:** Jinja2, обычный JavaScript без сборщика, CSS с переменными
- **Разбор и рендер:** pdfplumber, python-docx, antiword, openpyxl, xlrd, charset-normalizer, markdown-it-py, nh3
- **Внешние интеграции:** Supabase Auth (httpx + PyJWT), OpenRouter (httpx, SSE) — с локальными заменителями для разработки и тестов
- **Качество и тесты:** Ruff, mypy (strict), Pytest, pytest-asyncio, Playwright

## Лимиты

- **Файлы:** до 100 файлов на пользователя
- **Размер файла:** до 9 МБ (общий лимит тела HTTP-запроса — 10 МБ)
- **Объём текста:** до 2 000 000 символов на файл
- **Чат:** до 30 вопросов в день, до 14 сохранённых чатов (при создании 15-го самый старый удаляется)

## Локальный запуск на macOS

1. **Установите и запустите PostgreSQL 17:**
   ```bash
   brew install postgresql@17
   brew services start postgresql@17
   ```
2. **Создайте базы `paperless` и `paperless_test`, расширение `pg_trgm` и роль `paperless_app`:**
   ```bash
   createdb paperless
   createdb paperless_test
   psql -d paperless -c "CREATE EXTENSION IF NOT EXISTS pg_trgm;"
   psql -d paperless_test -c "CREATE EXTENSION IF NOT EXISTS pg_trgm;"
   psql -d postgres -c "CREATE ROLE paperless_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;"
   ```
3. **Создайте виртуальное окружение (Python 3.14) и установите зависимости:**
   ```bash
   python3.14 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements-dev.txt
   playwright install chromium
   ```
4. **Создайте `.env` из `.env.example`:**
   ```bash
   cp .env.example .env
   ```
   Для локального запуска без Supabase оставьте `AUTH_PROVIDER=fake` и `FAKE_AUTH_STORE_PATH=tmp/fake_auth.json`. Для работы чата укажите `OPENROUTER_API_KEY` или переключите `LLM_PROVIDER=fake` и `FAKE_LLM_MODE=search`.
5. **Примените миграции:**
   ```bash
   alembic upgrade head
   ```
6. **Запустите сервер:**
   ```bash
   uvicorn app.main:app --reload
   ```
7. **Откройте в браузере `http://localhost:8000`** (именно `localhost:8000`, а не `127.0.0.1:8000`, чтобы совпадали cookie и заголовок `Origin` из `APP_BASE_URL`). При `AUTH_PROVIDER=fake` ссылки подтверждения почты и сброса пароля выводятся прямо в терминал, где запущен `uvicorn`.

## Запуск проверок и тестов

```bash
ruff check .
ruff format --check .
mypy app
pytest
```

Тесты используют отдельную базу `paperless_test` и локальные заменители внешних сервисов (без доступа в интернет).

## Переменные окружения

| Переменная | Назначение | Пример / по умолчанию |
| --- | --- | --- |
| `ENV` | Окружение: `development`, `test`, `production` | `development` |
| `DATABASE_URL` | Подключение приложения к PostgreSQL (роль `paperless_app` без `BYPASSRLS`) | `postgresql+asyncpg://paperless_app@localhost:5432/paperless` |
| `TEST_DATABASE_URL` | Подключение к тестовой базе под ролью `paperless_app` | `postgresql+asyncpg://paperless_app@localhost:5432/paperless_test` |
| `MIGRATION_DATABASE_URL` | Подключение владельца БД для миграций Alembic | `postgresql+asyncpg://localhost:5432/paperless` |
| `TEST_MIGRATION_DATABASE_URL` | Подключение владельца тестовой БД для миграций в тестах | `postgresql+asyncpg://localhost:5432/paperless_test` |
| `AUTH_PROVIDER` | Провайдер входа: `supabase` или `fake` (`fake` запрещён в `production`) | `fake` |
| `FAKE_AUTH_STORE_PATH` | Файл хранения локальных пользователей для `AUTH_PROVIDER=fake` | `tmp/fake_auth.json` |
| `LLM_PROVIDER` | Провайдер чата: `openrouter` или `fake` (`fake` запрещён в `production`) | `openrouter` |
| `FAKE_LLM_MODE` | Режим заменителя LLM (`scripted` / `search`); в `production` должен быть пустым | *(пусто)* |
| `SUPABASE_URL` | URL проекта Supabase | `https://your-project-ref.supabase.co` |
| `SUPABASE_ANON_KEY` | Публичный anon-ключ Supabase (никогда не `service_role`) | `your-public-anon-key` |
| `OPENROUTER_API_KEY` | API-ключ OpenRouter (обязателен в `production`) | *(пусто)* |
| `OPENROUTER_BASE_URL` | Базовый URL API OpenRouter | `https://openrouter.ai/api/v1` |
| `LLM_MODELS` | Список моделей OpenRouter через запятую (в порядке приоритета) | `google/gemma-4-31b-it:free,...` |
| `LLM_TIMEOUT_SECONDS` | Таймаут запроса к LLM в секундах | `60` |
| `CHAT_DAILY_LIMIT` | Суточный лимит вопросов в чате на пользователя | `30` |
| `MAX_FILE_SIZE_BYTES` | Максимальный размер одного файла в байтах | `9437184` (9 МБ) |
| `MAX_REQUEST_BODY_BYTES` | Максимальный размер тела HTTP-запроса в байтах | `10485760` (10 МБ) |
| `TRUST_PROXY` | Доверять `X-Forwarded-For` для определения IP (`true` за прокси Render) | `false` |
| `APP_BASE_URL` | Базовый URL приложения для ссылок в письмах и проверки `Origin` | `http://localhost:8000` |
| `SECRET_KEY` | Секрет подписи CSRF-токенов (в `production` обязателен, ≥ 32 символов) | *(пусто)* |

## Известные ограничения

- **Нет OCR:** PDF-сканы и изображения без текстового слоя отклоняются при загрузке; встроенные картинки в документах заменяются пометкой «Изображение».
- **Старый формат `.doc` на macOS:** для разбора `.doc` используется утилита `antiword`; без её установки локально на macOS `.doc`-файлы не читаются (в Linux/CI ставится через `apt install antiword`).
- **Бесплатные модели:** при использовании бесплатных моделей OpenRouter возможны задержки или временная перегрузка — приложение автоматически переключается на следующую модель из `LLM_MODELS`.
