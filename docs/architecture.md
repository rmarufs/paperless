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
