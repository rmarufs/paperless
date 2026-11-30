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
- `profiles`: id из Supabase Auth, имя, фамилия, профессия, email, язык, тема
- `collections`: user_id, name, is_default
- `files`: user_id, collection_id, title, format, size_bytes, status, error_message, last_opened_at
- `file_contents`: file_id, markdown, outline
- `chunks`: user_id, file_id, content, locator (jsonb), tsv
- `chats`, `messages`, `message_citations` (chunk_id обнуляется при удалении файла)

Лимиты 100 файлов и 14 чатов дублируются триггерами в базе.

## Изоляция данных
Приложение ходит в базу ролью `paperless_app` без обхода RLS. В начале каждой транзакции
`set_config('app.user_id', ...)`, политики пропускают только строки этого пользователя.

## Вход
Supabase Auth хранит пароли и шлёт письма. Наш сервер вызывает его API через httpx,
токены хранит в cookie HttpOnly, проверяет их PyJWT. Профиль и «Личное» создаются при первом входе.

## Поиск
- Для чата: `tsv` из словарей `russian`, `english`, `simple`, запрос `websearch_to_tsquery`, сортировка `ts_rank_cd`.
- По названию: pg_trgm.

## Чат
Агент с одним инструментом `search_documents`, до 3 вызовов, ответ потоком SSE,
ссылки только на фрагменты из результатов поиска.


## Защита
- **Ограничения частоты (`app/core/rate_limit.py`):** скользящее окно в памяти процесса (вход 5/мин на IP+email и 20/мин на IP, регистрация 3/мин на IP, сброс пароля 3/ч на email, загрузка файлов 30/мин на пользователя); `X-Forwarded-For` учитывается только при `TRUST_PROXY=true`.
- **Заголовки, cookie и ошибки (`app/core/security.py`):** строгий `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `Permissions-Policy`, `Strict-Transport-Security` в `production`; cookie `SameSite=Lax`, `HttpOnly` для токенов, `Secure` в `production`; отсечка тел > 10 МБ на `413`; своя страница `500` и JSON-ошибки `/api` без трассировки; `X-Request-ID` и безопасные логи.
- **Проверка настроек продакшена:** при `ENV=production` приложение не запускается без надёжного `SECRET_KEY` (≥ 32 символов, не из `.env.example`), без `OPENROUTER_API_KEY`, при `fake`-провайдерах, включённом `FAKE_LLM_MODE` или роли БД с `SUPERUSER`/`BYPASSRLS` (`pg_roles`), а `/docs`, `/redoc` и `/openapi.json` отключены.
