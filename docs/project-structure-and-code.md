# Описание файлов и блоков кода

Документ описывает, за что отвечает каждый каталог/файл и где находятся ключевые блоки кода.

## 1) Корень проекта

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `README.md` | Главная инструкция по запуску и режимам интеграции. | Разделы `Быстрый запуск`, `Интеграция с 1С`, `RBAC`. |
| `docker-compose.yml` | Локальная оркестрация `db + backend + frontend`. | Сервисы `db`, `backend`, `frontend`, переменные окружения `ONEC_*`. |
| `Makefile` | Быстрые команды разработки. | Цели `dev`, `dev-backend`, `dev-frontend`. |
| `.env.example` | Пример переменных окружения для backend. | Конфигурация `JWT_*`, `OTP_*`, `ONEC_*`. |
| `scripts/dev-auto-restart.sh` | Одновременный локальный запуск backend и frontend. | Проверки окружения, запуск двух процессов, graceful cleanup. |
| `docs/openapi-lk.yaml` | OpenAPI-описание API ЛК. | Контракты эндпоинтов и схем. |
| `docs/tz-1c-integration.md` | ТЗ по интеграции с 1С. | Ожидания по интеграционным сценариям. |

## 2) Backend (`backend/`)

### 2.1 Служебные файлы backend

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `backend/README.md` | Краткий гайд по запуску backend. | Локальный запуск, OData-настройки. |
| `backend/pyproject.toml` | Зависимости и настройки проекта Python. | Runtime/dev-зависимости, тестовые инструменты. |
| `backend/Dockerfile` | Сборка backend-контейнера. | Установка зависимостей, запуск uvicorn. |
| `backend/alembic.ini` | Конфиг Alembic. | Параметры миграций БД. |

### 2.2 Миграции (`backend/alembic/`)

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `backend/alembic/env.py` | Инициализация контекста Alembic. | `run_migrations_offline`, `run_migrations_online`. |
| `backend/alembic/versions/20260207_0001_initial.py` | Начальная схема БД. | `upgrade`, `downgrade`. |

### 2.3 Приложение (`backend/app/`)

#### Каркас приложения

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `backend/app/main.py` | Точка входа FastAPI. | `on_startup`, `unhandled_exception_handler`, `health`, `include_router(...)`. |
| `backend/app/db.py` | База SQLAlchemy. | `Base`, `engine`, `SessionLocal`. |
| `backend/app/deps.py` | DI-зависимости FastAPI. | `get_db`, `get_current_client`, `get_current_admin`, `require_permissions`. |
| `backend/app/core/config.py` | Централизованные настройки из `.env`. | `Settings`, `get_settings`, поля `ONEC_*`. |
| `backend/app/core/security.py` | Пароли, JWT и верификация токенов. | `hash_password`, `verify_password`, `create_access_token`, `decode_*_token`. |
| `backend/app/core/rate_limit.py` | Простой in-memory rate limit. | `FixedWindowRateLimiter`. |
| `backend/app/__init__.py` | Маркер python-пакета. | Нет прикладной логики. |

#### Доменные модели и схемы API

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `backend/app/models.py` | SQLAlchemy-модели и enum-ы домена. | `Client`, `Organization`, `Contract`, `Document`, `DocumentLine`, `Admin*`, `AuditLog`, `DocType`, `DocStatus`. |
| `backend/app/schemas.py` | Pydantic-схемы API. | `TokenPair`, `MeResponse`, `DocumentSummary/Details`, `CashDesk*`, `Admin*`, `Rbac*`. |

#### Инициализация данных

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `backend/app/seed.py` | Заполнение демо-данных при старте. | `_seed_clients_and_documents`, `_seed_rbac`, `seed_if_empty`. |

#### Роутеры API (`backend/app/routers/`)

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `backend/app/routers/auth.py` | Клиентская авторизация (пароль/OTP/refresh/logout). | `login_with_password`, `request_otp`, `verify_otp`, `refresh_token`, `logout`. |
| `backend/app/routers/me.py` | Карточка текущего клиента. | `get_me`. |
| `backend/app/routers/docs.py` | Документы клиента, печать и экспорт. | `list_documents`, `get_document`, `print_document`, `export_document`. |
| `backend/app/routers/catalogs.py` | Справочники номенклатуры/касс и документы кассы. | `list_nomenclature`, `list_cash_desks`, `list_cash_desk_documents`. |
| `backend/app/routers/admin_auth.py` | Авторизация админов. | `admin_login`, `admin_refresh`, `admin_logout`, `admin_me`. |
| `backend/app/routers/admin.py` | Бизнес-админка клиентов. | `list_clients`, `create_or_update_client`, `update_client_status`, `integration_health`. |
| `backend/app/routers/admin_rbac.py` | Управление users/roles/permissions. | `list_permissions`, `list_roles`, `create_role`, `update_role`, `list_users`, `create_user`, `update_user`, `set_user_password`. |
| `backend/app/routers/__init__.py` | Экспорт роутеров пакета. | Список модулей роутеров. |

#### Сервисы (`backend/app/services/`)

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `backend/app/services/serialization.py` | Преобразование ORM -> API схемы. | `to_me_response`, `to_document_summary`, `to_document_details`, `to_admin_*`, `to_rbac_*`. |
| `backend/app/services/rbac.py` | Сбор контекста прав админа. | `AdminAuthContext`, `get_admin_user_with_relations`, `collect_permissions`, `build_context`. |
| `backend/app/services/otp.py` | Вспомогательные функции OTP-каналов. | `mask_email`, `mask_phone`, `resolve_destination`. |
| `backend/app/services/audit.py` | Запись аудита действий. | `log_event`. |

#### Интеграция 1С (`backend/app/onec/`)

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `backend/app/onec/adapter.py` | Единый адаптер для режимов `local`, `odata`, `variant_a`, `variant_b`. | `OneCAdapter` и публичные методы: `list_documents`, `get_document`, `render_pdf`, `export_document`, `list_nomenclature_balances`, `list_cash_desks`, `list_cash_desk_documents`. |

### 2.4 Ключевые блоки в `backend/app/onec/adapter.py`

| Блок | Назначение |
|---|---|
| Транспортные методы (`_request_odata`, `_request_remote`) | Общий HTTP доступ к 1С API/OData. |
| OData-метаданные (`_odata_metadata_*`, `_odata_entity_set_names_from_metadata`) | Определение доступных entity set и навигационных секций. |
| Документы OData (`_odata_entities`, `_odata_entity_rows`, `_odata_to_summary`, `_odata_to_details`, `_odata_lines`) | Листинг/детали документов и чтение табличных частей. |
| Печать/экспорт (`_render_pdf_*`, `_export_document_*`, `_extract_pdf_bytes`) | Получение готовых файлов PDF/CSV/XLSX или fallback-сценарии. |
| Номенклатура (`_list_nomenclature_balances_odata`, `_odata_nomenclature_stock_totals`) | Получение остатков товаров по справочникам/регистрам. |
| Кассы (`_list_cash_desks_odata`, `_odata_cash_balance_totals`, `_best_cash_totals_from_entities`) | Расчет остатков касс и выбор лучшего источника регистров. |
| Документы кассы (`_list_cash_desk_documents_odata`, `_row_matches_cash_desk`) | Фильтрация документов по выбранной кассе. |
| Резолв ссылок кассы (`_extract_cash_reference_guid`, `_extract_cash_reference_name`, `_resolve_cash_name_by_guid`) | Нормализация GUID/имен касс, фильтрация технических/некассовых ссылок. |
| Общие утилиты (`_normalize_guid`, `_pick`, `_as_text`, `_to_float`, `_parse_odata_datetime`) | Базовая нормализация и парсинг данных OData. |

### 2.5 Тесты (`backend/tests/`)

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `backend/tests/test_api.py` | Интеграционные API-тесты (auth/docs/admin/rbac). | `test_auth_and_me_flow`, `test_document_access_isolated_by_inn`, `test_admin_rbac_permissions`. |
| `backend/tests/test_serialization.py` | Проверки сериализации доменных объектов. | Тесты `to_me_response` и related logic. |
| `backend/tests/test_content_disposition.py` | Проверка UTF-8 filename в download headers. | Тест `Content-Disposition`. |
| `backend/tests/test_onec_adapter.py` | Набор unit-тестов адаптера 1С/OData/fallback. | Проверки OData-сканирования, печати, экспорта, касс, номенклатуры, резолва ссылок. |

## 3) Frontend (`frontend/`)

### 3.1 Служебные файлы frontend

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `frontend/package.json` | Скрипты и зависимости frontend. | `npm run dev`, `npm run build`. |
| `frontend/package-lock.json` | Зафиксированные версии npm-зависимостей. | Lockfile. |
| `frontend/vite.config.ts` | Конфиг Vite и proxy API. | `server.proxy['/api/v1']`. |
| `frontend/tsconfig.json` | Конфиг TypeScript. | Compiler options. |
| `frontend/index.html` | HTML-шаблон приложения. | Точка монтирования React. |
| `frontend/Dockerfile` | Сборка/запуск frontend-контейнера. | npm install + npm run dev/build сценарий. |

### 3.2 Исходники (`frontend/src/`)

| Путь | Назначение | Ключевые блоки кода |
|---|---|---|
| `frontend/src/main.tsx` | Старт React-приложения. | `createRoot(...).render(<App />)`. |
| `frontend/src/App.tsx` | Основной UI и state management. | Логин, вкладки `Документы/Номенклатура/Кассы`, админ-панель, загрузка документов кассы по клику. |
| `frontend/src/api.ts` | HTTP-клиент frontend -> backend API. | `request<T>`, `loginWithPassword`, `getDocs`, `getCashDesks`, `getCashDeskDocuments`, `downloadFile`, admin API. |
| `frontend/src/types.ts` | TS-типы API-контрактов. | `TokenPair`, `Document*`, `CashDesk*`, `Admin*`. |
| `frontend/src/styles.css` | Стили интерфейса. | Layout, таблицы, вкладки меню, выделение выбранных строк. |
| `frontend/src/vite-env.d.ts` | Типы окружения Vite. | Базовые декларации env/import meta. |

## 4) Как обновлять этот документ

| Сценарий изменения | Что обновить |
|---|---|
| Добавлен новый модуль/router/service | Добавить строку в соответствующую таблицу раздела 2 или 3. |
| Переименован endpoint/модель | Обновить блок `Ключевые блоки кода` для файла и краткое назначение. |
| Появился новый интеграционный режим | Отразить в разделе `backend/app/onec/adapter.py` и в корневом `README.md`. |

