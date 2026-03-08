# LKDealerTrile

Проект "Личный кабинет клиента" по ТЗ:
- авторизация клиента `ИНН + пароль`,
- показ только своих документов,
- карточка документа и выгрузки `PDF / CSV / XLSX`,
- админка с полноценной `RBAC` (users/roles/permissions),
- интеграция с 1С в режимах `Variant A` и `Variant B`.

## Структура

- `backend/` — FastAPI + SQLAlchemy + Alembic + PostgreSQL
- `frontend/` — React + Vite
- `docs/openapi-lk.yaml` — OpenAPI спецификация
- `docs/tz-1c-integration.md` — ТЗ для программиста 1С
- `docs/project-structure-and-code.md` — подробное описание файлов и ключевых блоков кода
- `docker-compose.yml` — запуск всего проекта

## Быстрый запуск (Docker)

```bash
docker compose up --build
```

После старта:
- Frontend: `http://localhost:5173`
- Backend: `http://localhost:8003`
- Swagger: `http://localhost:8003/docs`

Frontend использует прокси `/api/v1 -> backend:8003` внутри Docker-сети.

Контейнер backend на старте выполняет `alembic upgrade head`.

## Локальный запуск с авто-перезапуском

```bash
make dev
```

Команда поднимет:
- backend (`uvicorn --reload --port 8003`) с авто-перезапуском при изменениях Python-кода;
- frontend (`vite --host 0.0.0.0 --port 5173`) с hot-reload.

В локальном режиме frontend проксирует `/api/v1` в `VITE_API_PROXY_TARGET` (по умолчанию `http://127.0.0.1:8003`).

Также доступны команды по отдельности:

```bash
make dev-backend
make dev-frontend
```

## Миграции Alembic

```bash
cd backend
alembic upgrade head
alembic downgrade -1
```

## Интеграция с 1С (OData / Variant A/B)

Настройки в `backend/.env`:
- `ONEC_INTEGRATION_MODE=local|odata|variant_a|variant_b`
- `ONEC_API_BASE_URL` (Variant A)
- `ONEC_GATEWAY_BASE_URL` (Variant B)
- `ONEC_SERVICE_TOKEN` и/или `ONEC_BASIC_USERNAME` + `ONEC_BASIC_PASSWORD`
- `ONEC_ODATA_BASE_URL` (например `http://1c.local/base/odata/standard.odata`)
- `ONEC_ODATA_COUNTERPARTY_ENTITY` и поля `ONEC_ODATA_*_FIELD`
- `ONEC_ODATA_ENTITY_*` для маппинга типов документов на OData entity set

Роуты документов (`/docs*`) используют `app/onec/adapter.py`:
- `local` — локальный fallback (seed/БД),
- `odata` — прямое чтение через OData 1С (`Catalog_*`, `Document_*`),
- `variant_a` — прямой вызов API 1С,
- `variant_b` — вызов интеграционного gateway.

Поддержанные OData-параметры в реализации:
- `$filter` (ИНН -> контрагенты -> документы, период, номер),
- `$top` / `$skip` (постраничное чтение),
- `$format=json`.

## RBAC админка

### Клиентская авторизация
- `POST /api/v1/auth/login` (`inn` + `password`)
- `POST /api/v1/auth/refresh`
- `POST /api/v1/auth/logout`

### Админ-авторизация
- `POST /api/v1/admin/auth/login`
- `POST /api/v1/admin/auth/refresh`
- `POST /api/v1/admin/auth/logout`
- `GET /api/v1/admin/auth/me`

### Управление доступами
- `GET /api/v1/admin/rbac/permissions`
- `GET/POST/PATCH /api/v1/admin/rbac/roles...`
- `GET/POST/PATCH /api/v1/admin/rbac/users...`
- `POST /api/v1/admin/rbac/users/{id}/password`

### Бизнес-админка
- `GET/POST/PATCH /api/v1/admin/clients...`
- `GET /api/v1/admin/integration/health`

## Демо-данные

Создаются на старте (если `BOOTSTRAP_DEMO_DATA=true`).

Клиенты:
- `7701234567`
- `500300200100`
- `7722334455` (blocked)

RBAC:
- логин: `admin`
- пароль: `admin12345`

Пароль клиента по умолчанию: `12345678` (настраивается через `CLIENT_DEFAULT_PASSWORD`).
OTP-эндпоинты оставлены как резервный сценарий.
