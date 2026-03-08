from __future__ import annotations

from app.models import Client, Organization
from app.services.serialization import to_me_response


def test_to_me_response_uses_client_display_name_when_present() -> None:
    client = Client(id="client-1", inn="7701234567", display_name="ООО Альфа")
    response = to_me_response(client)

    assert response.display_name == "ООО Альфа"


def test_to_me_response_falls_back_to_organization_name_for_inn() -> None:
    client = Client(id="client-2", inn="7701234567", display_name=None)
    client.organizations = [
        Organization(id="org-1", name="ООО Другая", inn="500300200100"),
        Organization(id="org-2", name="ООО По ИНН", inn="7701234567"),
    ]

    response = to_me_response(client)

    assert response.display_name == "ООО По ИНН"
