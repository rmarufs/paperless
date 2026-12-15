# Выпуск Paperless: Supabase + Render

Пошаговая инструкция ручной настройки Supabase, Gmail SMTP и Render (бесплатные тарифы).

## 1. Создание проекта Supabase и строки подключения

1. В панели Supabase нажмите **New project**, выберите регион **Central EU (Frankfurt)** (ближе к Render `frankfurt`) и сохраните пароль базы (`<DB_PASSWORD>`).
2. Откройте **Project Settings → API**:
   - `SUPABASE_URL` — значение **Project URL** (`https://<project_ref>.supabase.co`).
   - `SUPABASE_ANON_KEY` — публичный ключ **anon / public** (не используйте `service_role`).
3. Откройте **Connect → Connection String → Method: Session pooler** (порт **5432**):
   - Прямой адрес `db.<project_ref>.supabase.co` только IPv6 и с Render не работает.
   - **Транзакционный режим пулера (порт 6543) не используем**: приложению нужен режим **Session (порт 5432)** для корректной работы `asyncpg` и `set_config('app.user_id', ..., true)`.
4. Соберите две строки подключения (замените драйвер на `postgresql+asyncpg://` и добавьте `?ssl=require`):
   - **Владелец БД (`MIGRATION_DATABASE_URL`)** — только для миграций Alembic:
     ```text
     postgresql+asyncpg://postgres.<project_ref>:<DB_PASSWORD>@aws-0-eu-central-1.pooler.supabase.com:5432/postgres?ssl=require
     ```
   - **Роль приложения (`DATABASE_URL`)** — для работы приложения под RLS (пароль зададите на шаге 2):
     ```text
     postgresql+asyncpg://paperless_app.<project_ref>:<APP_PASSWORD>@aws-0-eu-central-1.pooler.supabase.com:5432/postgres?ssl=require
     ```
   - Если в пароле есть спецсимволы (`@`, `:`, `/`, `?`, `#`, `%`), закодируйте их в URL-формат (percent-encoding).

## 2. Первый запуск миграций и пароль роли `paperless_app`

1. В терминале на Mac из корня проекта примените миграции к базе Supabase:
   ```bash
   MIGRATION_DATABASE_URL="postgresql+asyncpg://postgres.<project_ref>:<DB_PASSWORD>@aws-0-eu-central-1.pooler.supabase.com:5432/postgres?ssl=require" \
     .venv/bin/alembic upgrade head
   ```
   Миграции сами создадут схему `app`, таблицы, RLS, роль `paperless_app` и настроят её `search_path` (`app, public, extensions`) для `pg_trgm` (создавать роль вручную до деплоя не нужно).
2. После первого прогона миграций откройте в панели Supabase **SQL Editor** и только задайте роли `paperless_app` пароль:
   ```sql
   ALTER ROLE paperless_app WITH PASSWORD '<ВСТАВЬТЕ_НАДЁЖНЫЙ_ПАРОЛЬ>';
   ```
   Этот же пароль подставьте в `DATABASE_URL` из шага 1.

## 3. Настройка Supabase Auth и Gmail SMTP

1. **Authentication → URL Configuration**:
   - **Site URL**: адрес сервиса на Render, например `https://paperless.onrender.com` (после шага 4 обновите на точный адрес).
   - **Redirect URLs**: добавьте `https://paperless.onrender.com/auth/confirm` и `https://paperless.onrender.com/**`.
2. **Authentication → Providers → Email**:
   - Включите **Enable Email provider** и **Confirm email**.
3. **Authentication → SMTP Settings** (включите **Enable Custom SMTP**):
   - **Sender email**: почта проекта Gmail.
   - **Sender name**: `Paperless`.
   - **Host**: `smtp.gmail.com`.
   - **Port**: `465`.
   - **Username**: почта проекта Gmail.
   - **Password**: пароль приложения Gmail (**App Password**, создаётся в настройках безопасности аккаунта Google при включённой 2FA; обычный пароль от почты не подойдёт).
4. **Authentication → Email Templates** (шаблоны на русском — важно использовать `token_hash`, а не `{{ .ConfirmationURL }}`):
   - **Confirm signup** (тема: `Подтвердите почту в Paperless`):
     ```html
     <p>Здравствуйте!</p>
     <p>Подтвердите адрес электронной почты, чтобы завершить регистрацию в Paperless:</p>
     <p><a href="{{ .SiteURL }}/auth/confirm?token_hash={{ .TokenHash }}&type=signup">Подтвердить почту</a></p>
     <p>Если вы не регистрировались в Paperless, просто проигнорируйте это письмо.</p>
     ```
   - **Reset password** (тема: `Сброс пароля в Paperless`):
     ```html
     <p>Здравствуйте!</p>
     <p>Перейдите по ссылке, чтобы задать новый пароль в Paperless:</p>
     <p><a href="{{ .SiteURL }}/auth/confirm?token_hash={{ .TokenHash }}&type=recovery">Задать новый пароль</a></p>
     <p>Если вы не запрашивали сброс пароля, просто проигнорируйте это письмо.</p>
     ```
5. **Authentication → Rate Limits**:
   - Убедитесь, что лимит отправки писем не занижен (при своём SMTP Supabase позволяет поднять лимит; помните о суточном лимите обычного аккаунта Gmail — около 500 писем в день).

## 4. Деплой на Render через Blueprint

1. Откройте панель Render → **New → Blueprint**.
2. Подключите GitHub-репозиторий с `render.yaml` в ветке `main`.
3. Render прочитает `render.yaml` и попросит ввести переменные со статусом `sync: false`:
   - `DATABASE_URL` — строка пулера Session (порт 5432) для `paperless_app.<project_ref>`.
   - `MIGRATION_DATABASE_URL` — строка пулера Session (порт 5432) для `postgres.<project_ref>`.
   - `SUPABASE_URL` — URL проекта Supabase.
   - `SUPABASE_ANON_KEY` — публичный `anon` ключ Supabase.
   - `OPENROUTER_API_KEY` — ключ API OpenRouter.
   - `APP_BASE_URL` — пока можно указать `https://<имя-сервиса>.onrender.com` (обновите на шаге 5).
4. Запустите создание сервиса и дождитесь окончания сборки Docker-образа и старта (`alembic upgrade head` выполнится автоматически перед запуском Uvicorn).
5. Откройте `https://<ваш-адрес>.onrender.com/healthz` — ответ должен быть `200 OK` и `{"status":"ok"}`.

> **Гостевой режим на проде выключен (`GUEST_MODE_ENABLED=false` по умолчанию):** в `render.yaml` он намеренно не включается, пока не завершены этапы 11.4–11.6 (индикатор и предупреждение в интерфейсе, регистрация из гостя с сохранением данных и фоновая очистка по `GUEST_TTL_DAYS`). Для последующего включения на проде потребуется включить **Anonymous Sign-Ins** в Supabase Auth и задать в Render `GUEST_MODE_ENABLED=true` и `GUEST_IP_HASH_SALT` (не короче 32 символов, отличается от `SECRET_KEY`).

## 5. Синхронизация адреса после деплоя

1. Скопируйте итоговый URL сервиса из Render (без завершающего `/`, например `https://paperless-xxxx.onrender.com`).
2. В Render (**Environment**) проверьте, что `APP_BASE_URL` совпадает с этим URL (при изменении сервис перезапустится).
3. В Supabase (**Authentication → URL Configuration**) обновите **Site URL** и **Redirect URLs** на этот же URL.

## 6. Проверка вживую

Пройдите короткий сквозной сценарий на продакшен-адресе:

- [ ] Регистрация нового аккаунта.
- [ ] Письмо подтверждения пришло от имени `Paperless`.
- [ ] Переход по ссылке из письма подтверждает почту и открывает главную (в `app.profiles` создан профиль).
- [ ] Выход и повторный вход по паролю.
- [ ] Загрузка файлов `PDF` и `DOC` (статус меняется на «Готово», текст открывается в просмотре).
- [ ] Вопрос в чате по загруженным файлам — приходит потоковый ответ со ссылками на источники.
- [ ] Клик по ссылке-цитате открывает документ на нужном месте с подсветкой.
- [ ] Сброс пароля: запрос письма, переход по ссылке, смена пароля, вход с новым паролем.
- [ ] Выход из аккаунта.

## 7. Что делать, если что-то пошло не так

- **Сервис «спит»**: на бесплатном тарифе Render инстанс засыпает после 15 минут простоя; первое открытие после паузы занимает до 40–60 секунд — это нормально.
- **Миграция упала при старте**: контейнер специально не стартует, если `alembic upgrade head` завершился ошибкой. Откройте **Logs** в Render, проверьте `MIGRATION_DATABASE_URL` (порт 5432, `?ssl=require`, URL-кодирование спецсимволов пароля) и доступность Supabase.
- **Письма не приходят**: проверьте папку «Спам», правильность **App Password** в SMTP (порт 465), логи **Authentication → Logs** в Supabase и не исчерпан ли суточный лимит Gmail / Rate Limits в Supabase.
- **Модели чата перегружены**: бесплатные модели OpenRouter иногда возвращают 429/503; приложение автоматически пробует следующую модель из `LLM_MODELS`. Если все модели временно недоступны, подождите или поменяйте порядок/список `LLM_MODELS` в **Render → Environment**.
