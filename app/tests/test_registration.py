"""Public registration must never create a privileged account."""

import pytest

from app.api.v1.services import auth as auth_service_module
from app.core.security import SecurityService
from app.services.postgres_store import postgres_store

PAYLOAD = {
    "email": "newperson@example.com",
    "username": "newperson",
    "password": "Str0ng!Passw0rd",
    "first_name": "New",
    "last_name": "Person",
}


@pytest.fixture
def stored_users(monkeypatch):
    """Capture what registration would write, without a database."""
    stored = []

    async def fake_create_user(user_dict):
        stored.append(dict(user_dict))
        return {**user_dict, "created_at": "2030-01-01T00:00:00+00:00", "updated_at": "2030-01-01T00:00:00+00:00"}

    async def no_existing_user(_email):
        return None

    async def no_rate_limit(*_args, **_kwargs):
        return None

    monkeypatch.setattr(postgres_store, "create_user", fake_create_user)
    monkeypatch.setattr(auth_service_module.auth_service, "get_user_by_email", no_existing_user)
    monkeypatch.setattr(SecurityService, "enforce_rate_limit", no_rate_limit)
    return stored


@pytest.mark.parametrize("role", ["admin", "tenant_admin"])
def test_register_ignores_requested_role(client, stored_users, role):
    response = client.post("/api/v1/auth/register", json={**PAYLOAD, "role": role})

    assert response.status_code == 200, response.text
    assert len(stored_users) == 1
    assert stored_users[0]["role"] == "tenant_user"
    assert response.json()["role"] == "tenant_user"


def test_register_ignores_requested_tenant(client, stored_users):
    response = client.post(
        "/api/v1/auth/register",
        json={**PAYLOAD, "role": "admin", "tenant_id": "11111111-1111-1111-1111-111111111111"},
    )

    assert response.status_code == 200, response.text
    assert stored_users[0]["tenant_id"] is None
