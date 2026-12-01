# remod3 Portfolio Website

Сайт-визитка с системой авторизации, проектами, чатом и админ-панелью.

## Технологии

### Frontend
- **Vanilla JavaScript** (ES6 modules) - без фреймворков!
- Tailwind CSS (CDN)
- Prism.js - подсветка синтаксиса кода
- marked.js - рендеринг Markdown
- KaTeX - математические формулы
- Font Awesome - иконки
- SPA роутер на чистом JavaScript

### Backend
- FastAPI (Python)
- SQLite + SQLAlchemy (асинхронная)
- WebSocket для чата в реальном времени
- JWT для аутентификации
- Bcrypt для хеширования паролей
- SMTP (Gmail) для отправки email

## Функционал

### Публичные страницы
- **Главная** (`/`) - визитка с информацией о пользователе
- **Услуги** (`/services`) - список предоставляемых услуг
- **Контакты** (`/contact`) - форма обратной связи
- **Вход** (`/login`) - авторизация
- **Регистрация** (`/register`) - создание аккаунта
- **Восстановление пароля** (`/password-reset`)

### Для авторизованных пользователей
- **Проекты** (`/projects`) - список проектов с файлами
- **Чат** (`/chat`) - WebSocket чат в реальном времени

### Для администраторов
- **Админ панель** (`/admin`) - управление пользователями и запросами
- CRUD для услуг
- CRUD для проектов и файлов

## Структура проекта

```
/app/
├── index.html              # Главный HTML файл (SPA)
├── assets/
│   ├── css/
│   │   └── app.css        # Все стили
│   ├── js/
│   │   ├── app.js         # Главный файл, инициализация
│   │   ├── router.js      # SPA роутер
│   │   ├── auth.js        # Управление авторизацией
│   │   ├── api.js         # HTTP/WebSocket клиент
│   │   ├── utils.js       # Утилиты
│   │   ├── components/
│   │   │   ├── navbar.js  # Навигационная панель
│   │   │   └── modal.js   # Модальные окна
│   │   └── pages/         # Страницы SPA
│   │       ├── home.js
│   │       ├── login.js
│   │       ├── register.js
│   │       ├── password-reset.js
│   │       ├── projects.js
│   │       ├── project-detail.js
│   │       ├── services.js
│   │       ├── contact.js
│   │       ├── chat.js
│   │       ├── admin-panel.js
│   │       └── not-found.js
│   └── images/
│       └── blue_avatar.png
└── backend/
    ├── server.py           # FastAPI сервер
    ├── database.py         # Модели SQLAlchemy
    ├── .env
    └── scripts/
        ├── create_admin.py
        ├── create_demo_services.py
        └── create_demo_project.py
```

## Установка и запуск

### Backend

Из корня репозитория:

```bash
cp backend/.env.example backend/.env
# Задайте случайные SECRET_KEY и LICENSE_ADMIN_SECRET. Для локального фронтенда задайте ENV=development.
uv sync --locked --python 3.12
uv run --locked alembic upgrade head
uv run --locked python backend/scripts/create_admin.py my-admin
uv run --locked uvicorn --app-dir backend server:app --host 127.0.0.1 --port 8001 --no-proxy-headers
```

Схемой управляет Alembic. Выполняйте миграцию один раз за выпуск, перед запуском реплик. Docker запускает только приложение. Для существующих установок сначала пройдите проверку на копии и запланируйте окно обслуживания.

#### Проверка обновления и откат

1. Остановите записывающие процессы. Для PostgreSQL сделайте `pg_dump --format=custom --file=site-before.dump` с параметрами подключения вашей установки и восстановите копию через `pg_restore --exit-on-error --dbname=<test-db> site-before.dump`. Для SQLite используйте `sqlite3 -readonly <db-file> ".backup 'site-before.db'"`. Сделайте согласованные копии `VAULT_DIR` вместе с `.git`, постоянного каталога данных и загрузок. Храните резервные копии как секреты.
2. На копии определите текущую ревизию с помощью `uv run --locked alembic current`. В PostgreSQL диагностические запросы выполняйте внутри `BEGIN READ ONLY` / `ROLLBACK`, в SQLite откройте файл с `sqlite3 -readonly`. Для базы со схемой до `d0e1f2a3b4c5` выполните запросы ниже. Запрос к `licenses.user_id` применим начиная с `b2c3d4e5f6a7`, запросы к `lic_*` — после добавления этих таблиц. Каждую найденную связь или группу дублей разбирайте на копии с владельцем данных.

   ```sql
   SELECT count(*) FROM (SELECT key FROM licenses GROUP BY key HAVING count(*) > 1) AS duplicates;
   SELECT count(*) FROM (SELECT slug FROM lic_projects GROUP BY slug HAVING count(*) > 1) AS duplicates;
   SELECT count(*) FROM (SELECT key_hash FROM lic_licenses GROUP BY key_hash HAVING count(*) > 1) AS duplicates;
   SELECT count(*) FROM licenses l LEFT JOIN users u ON u.id = l.user_id
   WHERE l.user_id IS NOT NULL AND u.id IS NULL;
   ```

   В SQLite также запустите `PRAGMA integrity_check;` и `PRAGMA foreign_key_check;`. В PostgreSQL следующий запрос показывает размеры таблиц со старыми timestamp-колонками. Преобразование типов берёт `ACCESS EXCLUSIVE`, может переписать таблицу и её индексы и удерживает блокировки до конца транзакции. Замерьте длительность и расход диска на копии. Для ожидания блокировок добавьте к DSN миграции параметр `lock_timeout=5s`.

   ```sql
   SELECT DISTINCT table_name,
          pg_size_pretty(pg_total_relation_size((quote_ident(table_schema) || '.' || quote_ident(table_name))::regclass)) AS size
   FROM information_schema.columns
   WHERE table_schema = current_schema() AND data_type = 'timestamp without time zone'
   ORDER BY table_name;
   ```

3. Сверьте часовой пояс старого процесса с журналами и несколькими известными датами активаций, платежей и сообщений. Старый код писал как локальные значения, так и UTC. Миграция считает старые значения UTC. Для PostgreSQL с единым другим исходным поясом добавьте `-x legacy_timezone=Europe/Moscow` перед `upgrade`. При смешанных поясах сначала определите затронутые записи и приведите их к UTC на копии. Для SQLite значения без смещения должны быть в UTC до обновления.
4. Для штатно версионированной базы запустите `uv run --locked alembic upgrade head`. Для схемы, созданной прежним backend без полной цепочки Alembic, используйте `uv run --locked alembic -x adopt_legacy=true upgrade head` после проверки копии. Alembic сверяет схему перед принятием ревизии. Проверьте `alembic current --check-heads`, `alembic check`, количество ключевых записей и вход, скачивание, историю Vault и сроки лицензий в тестовом окружении. Для Docker используйте один контейнер выпуска на томе приложения: `docker run --rm -v site-state:/app/backend/data <image> alembic upgrade head`. При PostgreSQL передайте ему тот же секрет подключения, что и приложению.
5. При сбое оставьте запись остановленной и проверьте состояние ревизии. Для отката восстановите резервную копию в отдельное хранилище, переключите прежнюю версию приложения на восстановленные БД и файлы и проверьте её перед открытием трафика. Учтите записи после момента резервного копирования. Откат включает смену `SECRET_KEY`, если прежний backend не учитывает отозванные сессии. Старый код не читает хеши ссылок сброса пароля. После отката выпускайте свежие ссылки по запросу.

### Frontend

Из корня репозитория:

```bash
npm ci --prefix frontend
npm start --prefix frontend
```

Откройте `http://localhost:3000`. Сборка создаёт `dist/index.html`, `dist/assets/` и `dist/_headers` для Cloudflare Pages. Чтобы включить Google Sign-In, передайте публичный OAuth Client ID через `GOOGLE_CLIENT_ID` при сборке.

## Vault

Войдите как администратор и откройте `/vault`. Поиск использует SQLite FTS5. На телефоне список, редактор и связи открываются отдельными вкладками, а граф по умолчанию показывает соседей заметки. Кнопка с ключом открывает токены, ожидающие запросы и журнал Git.

- Markdown-файлы и история Git лежат в `VAULT_DIR` (по умолчанию `backend/data/vault`). Относительные пути считаются от `backend/`. Для коммитов используется Dulwich, поэтому на хосте не нужен исполняемый файл `git`. Неизменившийся текст не создаёт коммит.
- SQLite хранит индекс, токены и решения по запросам. Сохраняйте **оба** хранилища, каталог vault вместе с `.git` и файл БД. Для пересборки только индекса остановите backend и выполните из `backend/` команду `python scripts/reindex_vault.py --full` с тем же окружением. Таблицы и FTS5 создаются миграциями Alembic. На старте выполняется фоновая сверка индекса.
- Один процесс обслуживает Vault и MCP. Он держит файловую блокировку `.vault.lock` в общем `VAULT_DIR`. Второй процесс или скрипт перестроения с тем же каталогом не получает доступ к Vault. Используйте файловую систему с рабочими межпроцессными блокировками и отдельную БД для каждого Vault. При нескольких репликах направляйте `/api/vault/*` и `/mcp` на выделенную реплику с одним процессом, на остальных задайте `VAULT_ENABLED=off`.
- Изменения на диске подхватывает watchfiles. При сбое используется опрос каталога. После успешного Git-коммита временный сбой индекса приводит к повторной индексации в фоне. SSE посылает heartbeat каждые 15 секунд. Права записи на томе должны быть у процесса Vault и доверенных операторов. Остановите Vault перед ручными Git-операциями и заменой каталогов.

### MCP

В настройках vault выпустите токен `read-write` для `agent/` и `inbox/` и скопируйте его при создании. Префиксы чувствительны к регистру и ограничивают чтение, поиск и запись. Префикс `/` даёт доступ ко всему vault. Для перемещения, корзины и записи за пределами разрешённых папок агент с правом записи получает ID запроса на одобрение. Администратор проверяет операцию и актуальную версию заметки. Токен можно отозвать в любой момент. Содержимое заметок передаётся как недоверенный текст и не управляет правами.

Укажите Streamable HTTP URL `https://licensing.remod3.ru/mcp` и заголовок `Authorization: Bearer <токен>` в клиенте, который поддерживает пользовательский bearer-токен. Например, конфигурация Codex читает значение из окружения:

```toml
[mcp_servers.vault]
url = "https://licensing.remod3.ru/mcp"
bearer_token_env_var = "VAULT_AGENT_TOKEN"
```

Проверка после подключения: вызовите `create_note` для `agent/first.md`. Заметка появится в открытой странице vault, а в журнале будет коммит `agent:<имя токена>`. Вызов для другой папки появится среди запросов и не создаст файл до одобрения. Для `update_note` передайте `expected_hash` из `read_note`.

### Pterodactyl, Cloudflare Tunnel и Vercel

1. Укажите в лаунчере `SITE_DIR` с путём к этому репозиторию, `SITE_PORT=8001` и `SITE_BIND_HOST=127.0.0.1`. Установите зависимости через `uv sync --locked` в корне и выполните `uv run --locked alembic upgrade head` перед запуском. Команда запуска приведена выше. Настройте `backend/.env` по примеру. Задайте постоянный случайный `SECRET_KEY`, а для SQLite удалите строку с примером PostgreSQL `DATABASE_URL`, чтобы сохранить текущий `backend/projects.db`. При использовании прежнего опубликованного пароля смените его до выдачи токенов.
2. Public Hostname для backend в Cloudflare Tunnel должен указывать на **`http://127.0.0.1:8001`**. Подставьте свой `SITE_PORT`. Публичный Host должен быть `licensing.remod3.ru` или входить в `ALLOWED_HOSTS`. Настройте ЮKassa на прямой API URL `https://licensing.remod3.ru/api/payments/webhook`, чтобы проверка видела IP отправителя через Tunnel.
3. Публикуйте `dist` на Cloudflare Pages или Vercel. Для Pages выполните `npm ci --prefix frontend --include=dev && node scripts/build-frontend.js` из корня репозитория и укажите `dist` как каталог вывода. Pages применяет сгенерированный `_headers`. Vercel использует заголовки и прокси из `vercel.json`. Для MCP используйте `https://licensing.remod3.ru/mcp`. Адрес `https://remod3.ru/mcp` требует rewrite на backend. Браузер обращается к API напрямую, включая SSE. Для другого backend поправьте адрес в `assets/js/config.js` и rewrites в `vercel.json`. Укажите origin сайта в `CORS_ORIGINS`, а для MCP-клиентов, которые отправляют `Origin`, добавьте разрешённые значения в `VAULT_MCP_ORIGINS`. На Cloudflare выключите кеширование `/api/vault/*` и `/mcp`.
4. Держите `VAULT_DIR` и БД на постоянном томе. Для резервного Docker-запуска примонтируйте каталог в `/app/backend/data`, задайте `VAULT_DIR=/app/backend/data/vault` и `DATABASE_URL=sqlite+aiosqlite:////app/backend/data/projects.db`. Если cloudflared работает на хосте, опубликуйте порт контейнера через `-p 127.0.0.1:8001:8000`. Для существующей установки перенесите файл SQLite на примонтированный том до запуска контейнера.

Укажите в `TRUSTED_PROXIES` через запятую адреса или CIDR фактических прокси, которые дописывают адрес клиента в `X-Forwarded-For`. Для Tunnel на том же хосте это обычно `127.0.0.1`. При отдельном контейнере используйте его реальный адрес или выделенную подсеть. Запускайте Uvicorn с `--no-proxy-headers`: приложение само проверяет цепочку от адреса TCP-соединения. `VAULT_TRUST_PROXY_HEADER` заменён общей проверкой. Некорректная запись останавливает запуск. При неполной цепочке лимиты объединяются по прокси, а webhook отклоняется. Для защищённого веб-доступа используйте HTTPS и задайте дополнительные домены API в `ALLOWED_HOSTS`, а адреса фронтенда в `CORS_ORIGINS`.

Скриншоты AutoMute сохраняются в `backend/data/automute_screenshots`. Сохраняйте этот каталог на постоянном томе. Файлы из прежнего `uploads/automute_screenshots` доступны владельцу лога и администратору через защищённый API.

Мод передаёт подпись загрузки скриншота в `X-Automute-Signature`. На время обновления старых клиентов можно включить `AUTOMUTE_ALLOW_LEGACY_QUERY_SIGNATURE=true`. Сервер журналирует использование этого режима.

Подписанные ответы `/api/activate`, `/api/confirm`, `/api/check` и `/api/automute/log` содержат `signature_version: 2`. Мод также указывает это поле в запросе `/api/automute/log`. Поле `sign` содержит HMAC-SHA256 в hex от UTF-8 JSON всех переданных полей, кроме самого `sign`. Объекты сериализуются с ключами в отсортированном порядке, без пробелов-разделителей и без ASCII-экранирования Unicode. Явный `null` участвует в подписи, пропущенные поля отсутствуют.

Офлайн-токен из `/api/confirm` имеет вид `v2.<hex HMAC-SHA256>`. Вход HMAC — строка `license-offline:v2:`, за которой следует канонический JSON в кодировке base64url без завершающего `=`. Поля JSON — `expiresAt` (целое число миллисекунд UTC), `hwid` (без пробельных символов по краям) и `licenseKey` (ключ из запроса в верхнем регистре, без пробельных символов по краям). Для проверки мод хранит эти три значения вместе с токеном. Согласуйте выкладку сервера с обновлением мода и запросите новый токен через `/api/confirm` для действующих лицензий.

Для нескольких воркеров задайте один и тот же `REDIS_URL`, включая номер базы Redis. Через него разделяются лимиты SlowAPI и счётчики аномалий лицензирования. При пустом `REDIS_URL` каждый воркер ведёт свои счётчики, а при запуске в `ENV=production` сервер выводит предупреждение. Настройки `LOGIN_RATE_LIMIT` и `LOGIN_RATE_WINDOW` по-прежнему действуют вместе с минутным и часовым лимитами входа.

При отказе настроенного Redis маршруты с общими лимитами, включая вход, восстановление пароля, выдачу лицензий, загрузки, отправку сообщений и формы, возвращают `503` с `Retry-After`. Приём webhook ЮKassa, просмотр общедоступных страниц, выход и health остаются независимыми от Redis. MCP применяет ограниченный счётчик одного процесса Vault.

Сессия сайта хранится в защищённой cookie. Для браузерного входа используйте HTTPS и один сайт для frontend и API, например `remod3.ru` и `licensing.remod3.ru`. Добавляйте дополнительные разрешённые origins в `CORS_ORIGINS`. Для локальной проверки на `localhost:3000` запустите backend с `ENV=development`.

Для подключения Google войдите по паролю, откройте настройки профиля, выберите Google-аккаунт с тем же email и подтвердите пароль сайта. Если вы забыли пароль, восстановите доступ через письмо. Ранее сохранённые привязки продолжают действовать.

Выход из сайта или лицензионного портала отзывает текущую сессию. Другие устройства сохраняют доступ. Старые JWT, выданные в одну секунду, могли совпадать, поэтому выход отзывает все копии такого JWT. Сброс пароля владельцем или администратором отзывает все сессии сайта для этого аккаунта и аннулирует остальные ссылки сброса. Для открытого чата проверка отзыва выполняется при отправке сообщения и каждые 15 секунд в простое. Администратор портала по-прежнему может отозвать все сессии клиента. Действующий лицензионный ключ позволяет снова войти в портал.

Локальный прогон из корня репозитория после установки backend-зависимостей:

```bash
backend/.venv/bin/python -m pip install pytest
backend/.venv/bin/python -m pytest -q backend/tests
```

## API Endpoints

### Авторизация
- `POST /api/auth/register` - Регистрация
- `POST /api/auth/login` - Вход
- `POST /api/auth/google` - Вход через Google
- `POST /api/auth/google/link` - Подключение Google из сессии сайта с подтверждением пароля
- `POST /api/auth/logout` - Отзыв текущей сессии и очистка cookie
- `GET /api/auth/me` - Текущий пользователь
- `POST /api/auth/password-reset-request` - Запрос сброса пароля
- `POST /api/auth/password-reset` - Сброс пароля

### Проекты
- `GET /api/projects` - Список проектов
- `GET /api/projects/{id}` - Проект с файлами
- `POST /api/projects` - Создать проект (admin)
- `PUT /api/projects/{id}` - Обновить проект (admin)
- `DELETE /api/projects/{id}` - Удалить проект (admin)

### Файлы
- `GET /api/files/{id}` - Получить файл
- `POST /api/files` - Создать файл (admin)
- `POST /api/files/upload` - Загрузить файл (admin)
- `PUT /api/files/{id}` - Обновить файл (admin)
- `DELETE /api/files/{id}` - Удалить файл (admin)

### Услуги
- `GET /api/services` - Список услуг
- `POST /api/services` - Создать услугу (admin)
- `PUT /api/services/{id}` - Обновить услугу (admin)
- `DELETE /api/services/{id}` - Удалить услугу (admin)

### Чат
- `WebSocket /api/ws/chat` — чат. Сервер проверяет `Origin` и JWT из cookie до согласования протокола `chat`.

### Контакты
- `POST /api/contact` - Отправить сообщение

### Админ
- `GET /api/admin/users` - Список пользователей
- `PUT /api/admin/users/{id}/role` - Изменить роль
- `POST /api/admin/reset-password/{id}` - Сброс пароля
- `GET /api/admin/reset-requests` - Запросы на сброс

## Поддерживаемые типы файлов

### С подсветкой синтаксиса
- Python (.py)
- JavaScript (.js)
- TypeScript (.ts)
- HTML (.html)
- CSS (.css)
- JSON (.json)
- SQL (.sql)
- YAML (.yml)
- XML (.xml)
- и другие...

### Markdown (.md)
- GitHub Flavored Markdown
- Математические формулы (KaTeX)
- Таблицы
- Task lists
- Блоки кода с подсветкой

### Медиафайлы
- Изображения: PNG, JPG, GIF, WebP
- Видео: MP4, AVI, MOV, WebM

## Особенности

- ✅ SPA без перезагрузки страницы
- ✅ Адаптивный дизайн (desktop + mobile)
- ✅ Тёмная тема в стиле Discord/GitHub
- ✅ JWT авторизация с ролями
- ✅ WebSocket чат в реальном времени
- ✅ Подсветка синтаксиса кода (Prism.js)
- ✅ Рендеринг Markdown с формулами
- ✅ Отправка email через Gmail SMTP
- ✅ Без npm/webpack - только чистые файлы + CDN
