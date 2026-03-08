from fastapi.testclient import TestClient
from app.db import Base, SessionLocal, engine
from app.main import app
from app.seed import seed_if_empty


def reset_db() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_if_empty(db)


def login(client: TestClient, inn: str) -> dict:
    login_response = client.post(
        "/api/v1/auth/login",
        json={"inn": inn, "password": "12345678"},
    )
    assert login_response.status_code == 200
    return login_response.json()


def admin_login(client: TestClient, username: str = "admin", password: str = "admin12345") -> dict:
    response = client.post(
        "/api/v1/admin/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200
    return response.json()


def test_auth_and_me_flow() -> None:
    reset_db()
    client = TestClient(app)

    tokens = login(client, "7701234567")
    me = client.get(
        "/api/v1/me",
        headers={"Authorization": f"Bearer {tokens['accessToken']}"},
    )

    assert me.status_code == 200
    payload = me.json()
    assert payload["inn"] == "7701234567"
    assert len(payload["organizations"]) >= 1


def test_document_access_isolated_by_inn() -> None:
    reset_db()
    client = TestClient(app)

    alfa_tokens = login(client, "7701234567")
    docs = client.get(
        "/api/v1/docs",
        headers={"Authorization": f"Bearer {alfa_tokens['accessToken']}"},
    )
    assert docs.status_code == 200
    doc_id = docs.json()["items"][0]["id"]

    petrov_tokens = login(client, "500300200100")
    forbidden = client.get(
        f"/api/v1/docs/{doc_id}",
        headers={"Authorization": f"Bearer {petrov_tokens['accessToken']}"},
    )

    assert forbidden.status_code == 404


def test_admin_rbac_permissions() -> None:
    reset_db()
    client = TestClient(app)

    admin_tokens = admin_login(client)
    admin_headers = {"Authorization": f"Bearer {admin_tokens['accessToken']}"}

    roles = client.get("/api/v1/admin/rbac/roles", headers=admin_headers)
    assert roles.status_code == 200
    support_role_id = next(item["id"] for item in roles.json() if item["name"] == "support")

    create_support = client.post(
        "/api/v1/admin/rbac/users",
        headers=admin_headers,
        json={
            "username": "support-1",
            "password": "support12345",
            "displayName": "Support One",
            "isActive": True,
            "roleIds": [support_role_id],
        },
    )
    assert create_support.status_code == 201

    support_tokens = admin_login(client, username="support-1", password="support12345")
    support_headers = {"Authorization": f"Bearer {support_tokens['accessToken']}"}

    can_read = client.get("/api/v1/admin/clients", headers=support_headers)
    assert can_read.status_code == 200

    cannot_write = client.post(
        "/api/v1/admin/clients",
        headers=support_headers,
        json={
            "inn": "7812345678",
            "displayName": "ООО Новый клиент",
            "status": "active",
            "otpEmails": ["new@example.ru"],
            "otpPhones": [],
            "organizationIds": [],
            "contractIds": [],
        },
    )
    assert cannot_write.status_code == 403
