# Архитектура

Одно приложение FastAPI отдаёт страницы Jinja и отвечает на запросы JavaScript.
Браузер общается только с нашим сервером, ключей внешних сервисов на страницах нет.

## Окружения
| | Разработка | Тесты и CI | Продакшен |
| --- | --- | --- | --- |
| База | PostgreSQL на компьютере | База `paperless_test` | Postgres в Supabase |
| Вход | Supabase `paperless-dev` | Заменитель без сети | Supabase `paperless` |
| Модель чата | OpenRouter | Заменитель со сценарием | OpenRouter |

Выбор задают `AUTH_PROVIDER` и `LLM_PROVIDER`. При `ENV=production` заменители запрещены.

## Слои
Маршруты (`web/` страницы, `api/` JSON и поток) → сервисы (логика) → репозитории (SQL) → база.
Внешние сервисы только через `integrations/auth` и `integrations/llm`.

## Таблицы (схема `app`)
- `profiles`: id из Supabase Auth, имя, фамилия, профессия, email, язык, тема, is_guest, last_seen_at
- `collections`: user_id, name, is_default
- `files`: user_id, collection_id, title, format, size_bytes, status, error_message, last_opened_at
- `file_contents`: file_id, markdown, outline, structure (jsonb: листы, столбцы, число строк, примеры и частые значения, оглавление)
- `chunks`: user_id, file_id, content, normalized_content (generated + GIN pg_trgm), locator (jsonb), tsv (generated + GIN)
- `chats`, `messages`, `message_citations` (chunk_id обнуляется при удалении файла)
- `guest_signups`: ip_hash (хэш IP с солью `GUEST_IP_HASH_SALT`), created_at — для лимита создания гостей по IP.
  Без `user_id` и без RLS: строка пишется до появления пользователя, данных пользователя в ней нет.
  Роли `paperless_app` выданы только SELECT, INSERT, DELETE.
- `guest_daily_usage`: usage_date (UTC), questions_count — общий суточный счётчик вопросов всех гостей для потолка `GUEST_DAILY_QUESTIONS_LIMIT`.
  Без `user_id` и без RLS: хранит только число за дату, без данных пользователей.

Лимиты 100 файлов и 14 чатов дублируются триггерами в базе.

## Изоляция данных
Приложение ходит в базу ролью `paperless_app` без обхода RLS. В начале каждой транзакции
`set_config('app.user_id', ...)`, политики пропускают только строки этого пользователя.

## Вход
Supabase Auth хранит пароли и шлёт письма. Наш сервер вызывает его API через httpx,
токены хранит в cookie HttpOnly, проверяет их PyJWT. Профиль и «Личное» создаются при первом входе.

## Разбор таблиц и переобработка
- При загрузке XLSX/XLS/CSV (`app/services/ingestion/tables/`: `types.py`, `xlsx_merges.py`, `detect.py`, `normalize.py`, `markdown.py`, реэкспорт в `__init__.py`) раскрываются объединённые ячейки, отделяются верхние баннеры, 2–3-строчные шапки склеиваются в «Родитель / Столбец», а транспонированные таблицы приводятся к строкам-записям.
- В `file_contents.markdown` сохраняется нормализованная таблица для просмотра и подсветки; в `chunks.content` таблицы режутся группами по 20–50 строк с шапкой, где каждая строка хранится как самодостаточная запись (`Строка N | Лист: …; Столбец: значение …`).
- Для ранее загруженных файлов без оригиналов предусмотрена переобработка из сохранённого Markdown (`python -m app.services.reprocess`) с перепривязкой сохранённых ссылок чата.

## Просмотр документов
- Пакет `app/services/viewer/` разбит по задачам: `types.py` (константы, ошибки, датаклассы), `highlights.py` (PUA-маркеры подсветки и корректировка смещений), `parts.py` (разбиение длинных документов на части по страницам/разделам/строкам), `rendering.py` (очистка HTML через `nh3` и рендер Markdown), `service.py` (`ViewerService`), реэкспорт публичных имён в `__init__.py`.

## Поиск
- Многоязычная нормализация (`app.normalize_search_text` с `unaccent`, нижним регистром, `ё → е` и таджикскими заменами `ӣ ӯ ҳ ҷ қ ғ → и у х ч к г`): `tsv` сочетает `russian`, `english` и `simple` по нормализованному тексту, а `normalized_content` индексируется `pg_trgm` (GIN).
- Гибридный поиск объединяет через Reciprocal Rank Fusion (RRF) полнотекстовый поиск, `pg_trgm` (`word_similarity` для опечаток, частей слов и падежей) и точное совпадение чисел, дат и номеров договоров, с автоослаблением (`OR`, мягкие триграммы, префиксы) при пустом ответе и подсчётом «найдено N, показано M».
- По названию файлов: нормализованный `ILIKE` + `pg_trgm`.
- Пакет `app/services/search/` разбит на `ranking.py` (нормализация запросов, метки цитат и RRF), `table_query.py` (фильтрация таблиц, сопоставление строк с чанками и сборка структуры) и `service.py` (`SearchService` и модульные обёртки), реэкспорт публичных имён в `__init__.py`.

## Чат
Агент с тремя инструментами — `search_documents`, `get_file_structure` (листы, столбцы, число строк, примеры и частые значения) и `query_table` (фильтрация и подсчёт строк по столбцам и значениям с привязкой к `chunk_id`) — до 6 шагов инструментов за ответ и минимумом 3 разных поисков до отказа; ответ потоком SSE, ссылки проверяет сервер.
- Пакет `app/services/chat/` разбит по задачам: `types.py` (константы, ошибки, датаклассы), `prompts.py` (схемы инструментов и промпты), `rendering.py` (проверка цитат и HTML ответа), `tools.py` (выполнение и форматирование инструментов), `sse.py` (SSE и отмена при разрыве), `service.py` (`ChatService`), реэкспорт публичных имён в `__init__.py`.

## Клиентский JavaScript
Обычный JavaScript без сборщика. Для крупных разделов используются нативные ES-модули (`<script type="module">`, совместимы с `script-src 'self'`):
- Главная: точка входа `app/static/js/home.js` и подмодули `app/static/js/home/` (`utils.js`, `chat_actions.js`, `render.js`, `upload.js`).
- Чат: точка входа `app/static/js/chat.js` и подмодули `app/static/js/chat/` (`utils.js`, `rename.js`, `render.js`, `stream.js`).
- Файлы: точка входа `app/static/js/files.js` и подмодули `app/static/js/files/` (`utils.js`, `menu.js`, `dialogs.js`, `collections.js`, `upload.js`).

## Защита
- **Ограничения частоты (`app/core/rate_limit.py`):** скользящее окно в памяти процесса (вход 5/мин на IP+email и 20/мин на IP, регистрация 3/мин на IP, сброс пароля 3/ч на email, загрузка файлов 30/мин на пользователя); `X-Forwarded-For` учитывается только при `TRUST_PROXY=true`.
- **Заголовки, cookie и ошибки (`app/core/security.py`):** строгий `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `Permissions-Policy`, `Strict-Transport-Security` в `production`; cookie `SameSite=Lax`, `HttpOnly` для токенов, `Secure` в `production`; отсечка тел > 10 МБ на `413`; своя страница `500` и JSON-ошибки `/api` без трассировки; `X-Request-ID` и безопасные логи.
- **Проверка настроек продакшена:** при `ENV=production` приложение не запускается без надёжного `SECRET_KEY` (≥ 32 символов, не из `.env.example`), без `OPENROUTER_API_KEY`, при `fake`-провайдерах, включённом `FAKE_LLM_MODE` или роли БД с `SUPERUSER`/`BYPASSRLS` (`pg_roles`), а `/docs`, `/redoc` и `/openapi.json` отключены.
