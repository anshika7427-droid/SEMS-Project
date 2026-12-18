import re
import pytest
from itsdangerous import URLSafeTimedSerializer

from app.config import SECRET_KEY

USER = {"name": "resetuser", "email": "reset@example.com", "password": "OldPass@123"}


@pytest.fixture
def sent_emails(monkeypatch):
    """Capture reset emails instead of sending them."""
    sent = []

    async def fake_send(to_email, name, reset_link):
        sent.append({"to": to_email, "name": name, "link": reset_link})
        return True

    monkeypatch.setattr("app.routes.auth_routes.send_password_reset_email", fake_send)
    return sent


def token_from(link: str) -> str:
    return re.search(r"token=([^&]+)", link).group(1)


async def register(client):
    res = await client.post("/api/auth/register", json=USER)
    assert res.status_code == 200


async def test_forgot_password_sends_link_for_existing_user(client, sent_emails):
    await register(client)
    res = await client.post("/api/auth/forgot-password", json={"email": USER["email"]})
    assert res.status_code == 200
    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == USER["email"]
    assert "/reset-password?token=" in sent_emails[0]["link"]


async def test_forgot_password_is_case_insensitive(client, sent_emails):
    await register(client)
    res = await client.post("/api/auth/forgot-password", json={"email": "RESET@Example.com"})
    assert res.status_code == 200
    assert len(sent_emails) == 1


async def test_forgot_password_unknown_email_same_response_no_email(client, sent_emails):
    await register(client)
    known = await client.post("/api/auth/forgot-password", json={"email": USER["email"]})
    unknown = await client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
    assert unknown.status_code == 200
    assert unknown.json() == known.json()  # cannot enumerate accounts
    assert len(sent_emails) == 1  # only the real account got an email


async def test_reset_password_full_flow(client, sent_emails):
    await register(client)
    await client.post("/api/auth/forgot-password", json={"email": USER["email"]})
    token = token_from(sent_emails[0]["link"])

    res = await client.post("/api/auth/reset-password", json={"token": token, "new_password": "NewPass@456"})
    assert res.status_code == 200

    old = await client.post("/api/auth/login", json={"email": USER["email"], "password": USER["password"]})
    assert old.status_code == 400
    new = await client.post("/api/auth/login", json={"email": USER["email"], "password": "NewPass@456"})
    assert new.status_code == 200


async def test_reset_token_is_single_use(client, sent_emails):
    await register(client)
    await client.post("/api/auth/forgot-password", json={"email": USER["email"]})
    token = token_from(sent_emails[0]["link"])

    first = await client.post("/api/auth/reset-password", json={"token": token, "new_password": "NewPass@456"})
    assert first.status_code == 200
    second = await client.post("/api/auth/reset-password", json={"token": token, "new_password": "Another@789"})
    assert second.status_code == 400


async def test_reset_with_garbage_token_fails(client):
    res = await client.post("/api/auth/reset-password", json={"token": "not-a-real-token-value", "new_password": "NewPass@456"})
    assert res.status_code == 400


async def test_reset_with_token_signed_with_wrong_key_fails(client, sent_emails):
    await register(client)
    forged = URLSafeTimedSerializer("some-other-secret-key", salt="sems-password-reset").dumps({"uid": 1, "fp": "x"})
    res = await client.post("/api/auth/reset-password", json={"token": forged, "new_password": "NewPass@456"})
    assert res.status_code == 400


async def test_expired_token_fails(client, sent_emails, monkeypatch):
    await register(client)
    await client.post("/api/auth/forgot-password", json={"email": USER["email"]})
    token = token_from(sent_emails[0]["link"])
    monkeypatch.setattr("app.services.auth_service.PASSWORD_RESET_EXPIRY_SECONDS", -1)
    res = await client.post("/api/auth/reset-password", json={"token": token, "new_password": "NewPass@456"})
    assert res.status_code == 400


async def test_reset_enforces_password_length(client, sent_emails):
    await register(client)
    await client.post("/api/auth/forgot-password", json={"email": USER["email"]})
    token = token_from(sent_emails[0]["link"])
    res = await client.post("/api/auth/reset-password", json={"token": token, "new_password": "short"})
    assert res.status_code == 422


async def test_reset_password_page_is_public(client):
    res = await client.get("/reset-password")
    assert res.status_code == 200
    assert "Reset Password" in res.text
