# LK Backend

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .[dev]
cp .env.example .env
alembic upgrade head
uvicorn app.main:app --reload --port 8003
```

API docs: `http://localhost:8003/docs`

Detailed project structure and key code blocks:
- `../docs/project-structure-and-code.md`

Client login endpoint:
- `POST /api/v1/auth/login` with body `{"inn":"7701234567","password":"12345678"}`.

## OData mode (1C)

Set in `.env`:
- `ONEC_INTEGRATION_MODE=odata`
- `ONEC_ODATA_BASE_URL=http://1c.local/base/odata/standard.odata`
- map entities via `ONEC_ODATA_ENTITY_*` if names differ in your config.
