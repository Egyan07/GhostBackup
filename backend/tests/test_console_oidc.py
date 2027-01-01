"""Tests for OpenID Connect helpers used by the central console."""

import base64
import hashlib
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

import console_oidc


def test_pkce_and_authorization_url(monkeypatch):
    vault = {}

    def discover(issuer):
        vault["issuer"] = issuer
        return {
            "issuer": issuer,
            "authorization_endpoint": "https://idp.example/authorize",
            "token_endpoint": "https://idp.example/token",
            "jwks_uri": "https://idp.example/jwks",
        }

    monkeypatch.setattr(console_oidc, "discover", discover)
    verifier, challenge = console_oidc.make_pkce()
    assert len(verifier) > 40
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    assert challenge == expected
    url = console_oidc.authorization_url(
        {"issuer": "https://idp.example", "client_id": "client-1"},
        "state-1",
        "nonce-1",
        challenge,
        "https://console.example/api/auth/oidc/callback",
    )
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "https" and parsed.netloc == "idp.example"
    assert query["response_type"] == ["code"]
    assert query["client_id"] == ["client-1"]
    assert query["state"] == ["state-1"]
    assert query["nonce"] == ["nonce-1"]
    assert query["code_challenge"] == [challenge]
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == ["https://console.example/api/auth/oidc/callback"]


def test_discovery_rejects_http_public_and_missing_fields(monkeypatch):
    with pytest.raises(console_oidc.OidcError):
        console_oidc.discover("http://idp.example")
    monkeypatch.setattr(console_oidc, "_http_json", lambda *a, **k: {})
    with pytest.raises(console_oidc.OidcError, match="missing issuer"):
        console_oidc.discover("https://idp.example")
    monkeypatch.setattr(
        console_oidc,
        "_http_json",
        lambda *a, **k: {
            "issuer": "https://other.example",
            "authorization_endpoint": "https://idp.example/a",
            "token_endpoint": "https://idp.example/t",
            "jwks_uri": "https://idp.example/j",
        },
    )
    with pytest.raises(console_oidc.OidcError, match="does not match"):
        console_oidc.discover("https://idp.example")


def test_discovery_allows_local_http_endpoints(monkeypatch):
    seen = {}

    def fake_http(url, data=None, headers=None, allow_http=False):
        seen["allow_http"] = allow_http
        return {
            "issuer": "http://localhost:8080/realms/test",
            "authorization_endpoint": "http://localhost:8080/auth",
            "token_endpoint": "http://localhost:8080/token",
            "jwks_uri": "http://localhost:8080/jwks",
        }

    monkeypatch.setattr(console_oidc, "_http_json", fake_http)
    meta = console_oidc.discover("http://localhost:8080/realms/test")
    assert seen["allow_http"] is True
    assert meta["token_endpoint"] == "http://localhost:8080/token"


def test_exchange_code_allows_local_http_token_endpoint(monkeypatch):
    captured = {}

    def fake_http(url, data=None, headers=None, allow_http=False):
        captured["allow_http"] = allow_http
        return {"id_token": "tok"}

    monkeypatch.setattr(console_oidc, "discover", lambda issuer: {
        "issuer": issuer,
        "authorization_endpoint": "http://localhost:8080/auth",
        "token_endpoint": "http://localhost:8080/token",
        "jwks_uri": "http://localhost:8080/jwks",
    })
    monkeypatch.setattr(console_oidc, "_http_json", fake_http)
    token, _, _ = console_oidc.exchange_code(
        {"issuer": "http://localhost:8080", "client_id": "c", "client_secret": "s"},
        "code", "verifier", "http://localhost:3000/cb",
    )
    assert token == "tok"
    assert captured["allow_http"] is True


def test_exchange_code_posts_basic_auth_and_pkce(monkeypatch):
    monkeypatch.setattr(
        console_oidc,
        "discover",
        lambda issuer: {
            "issuer": issuer,
            "authorization_endpoint": "https://idp.example/authorize",
            "token_endpoint": "https://idp.example/token",
            "jwks_uri": "https://idp.example/jwks",
        },
    )
    captured = {}

    def fake_http(url, data=None, headers=None, allow_http=False):
        captured.update(url=url, data=data, headers=headers)
        return {"id_token": "signed-token"}

    monkeypatch.setattr(console_oidc, "_http_json", fake_http)
    token, issuer, jwks = console_oidc.exchange_code(
        {"issuer": "https://idp.example", "client_id": "client", "client_secret": "secret"},
        "auth-code",
        "verifier-1",
        "https://console.example/api/auth/oidc/callback",
    )
    assert token == "signed-token"
    assert issuer == "https://idp.example"
    assert jwks == "https://idp.example/jwks"
    assert captured["url"].endswith("/token")
    body = parse_qs(captured["data"].decode())
    assert body["grant_type"] == ["authorization_code"]
    assert body["code"] == ["auth-code"]
    assert body["code_verifier"] == ["verifier-1"]
    expected_basic = base64.b64encode(b"client:secret").decode()
    assert captured["headers"]["Authorization"] == f"Basic {expected_basic}"


def test_exchange_code_requires_id_token(monkeypatch):
    monkeypatch.setattr(
        console_oidc,
        "discover",
        lambda issuer: {
            "issuer": issuer,
            "authorization_endpoint": "https://idp.example/authorize",
            "token_endpoint": "https://idp.example/token",
            "jwks_uri": "https://idp.example/jwks",
        },
    )
    monkeypatch.setattr(console_oidc, "_http_json", lambda *a, **k: {"access_token": "x"})
    with pytest.raises(console_oidc.OidcError, match="ID token"):
        console_oidc.exchange_code(
            {"issuer": "https://idp.example", "client_id": "c", "client_secret": "s"},
            "code",
            "verifier",
            "https://console.example/cb",
        )


def test_verify_id_token_checks_signature_nonce_and_claims(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()

    class FakeJwkClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_signing_key_from_jwt(self, token):
            return SimpleNamespace(key=public_key)

    monkeypatch.setattr(console_oidc.jwt, "PyJWKClient", FakeJwkClient)
    now = int(time.time())
    payload = {
        "sub": "subject-1",
        "email": "alice@example.com",
        "email_verified": True,
        "nonce": "nonce-1",
        "iss": "https://idp.example",
        "aud": "client-1",
        "iat": now,
        "exp": now + 300,
    }
    token = jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": "key-1"})
    config = {"client_id": "client-1"}
    claims = console_oidc.verify_id_token(
        config, token, "nonce-1", "https://idp.example", "https://idp.example/jwks"
    )
    assert claims["sub"] == "subject-1"
    assert claims["email"] == "alice@example.com"

    with pytest.raises(console_oidc.OidcError, match="nonce"):
        console_oidc.verify_id_token(
            config, token, "wrong-nonce", "https://idp.example", "https://idp.example/jwks"
        )
    with pytest.raises(console_oidc.OidcError, match="not valid"):
        console_oidc.verify_id_token(
            {"client_id": "other-client"},
            token,
            "nonce-1",
            "https://idp.example",
            "https://idp.example/jwks",
        )
    expired = jwt.encode(
        {**payload, "iat": now - 600, "exp": now - 300},
        private_key,
        algorithm="RS256",
        headers={"kid": "key-1"},
    )
    with pytest.raises(console_oidc.OidcError, match="not valid"):
        console_oidc.verify_id_token(
            config, expired, "nonce-1", "https://idp.example", "https://idp.example/jwks"
        )
