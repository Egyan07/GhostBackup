"""OpenID Connect helpers for the central console.

Uses discovery, authorization code flow with PKCE, and ID token verification
against the provider's JWKS. No provider-specific SDK is required.
"""

import base64
import hashlib
import hmac
import json
import secrets
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

import jwt

_HTTP_TIMEOUT_SECONDS = 10
_MAX_RESPONSE_BYTES = 2_000_000
_ALLOWED_ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256"]


class OidcError(RuntimeError):
    """Safe OIDC failure message for logs and the login redirect."""


def _validate_url(url: str, name: str, allow_http: bool = False) -> str:
    value = str(url or "").strip()
    if not value or len(value) > 2048:
        raise OidcError(f"Identity provider {name} is missing or too long.")
    parsed = urlparse(value)
    if parsed.username or parsed.password:
        raise OidcError(f"Identity provider {name} must not contain credentials.")
    if parsed.scheme == "https":
        if not parsed.netloc:
            raise OidcError(f"Identity provider {name} is not valid.")
        return value
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if allow_http and parsed.scheme == "http" and local and parsed.netloc:
        return value
    if parsed.scheme == "http" and local and name == "issuer":
        return value
    raise OidcError(f"Identity provider {name} must use https://.")


def _http_json(
    url: str,
    data: Optional[bytes] = None,
    headers: Optional[dict[str, str]] = None,
    allow_http: bool = False,
) -> dict[str, Any]:
    _validate_url(url, "endpoint", allow_http=allow_http)
    request = Request(
        url,
        data=data,
        headers={"Accept": "application/json", **(headers or {})},
        method="POST" if data is not None else "GET",
    )
    try:
        with urlopen(request, timeout=_HTTP_TIMEOUT_SECONDS) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        raise OidcError(f"Identity provider returned HTTP {exc.code}.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise OidcError("Could not reach the identity provider.") from exc
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise OidcError("Identity provider response is too large.")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise OidcError("Identity provider returned invalid JSON.") from exc
    if not isinstance(parsed, dict):
        raise OidcError("Identity provider returned an invalid response.")
    return parsed


def discover(issuer: str) -> dict[str, Any]:
    base = _validate_url(issuer, "issuer")
    allow_http = base.startswith("http://")
    url = base.rstrip("/") + "/.well-known/openid-configuration"
    metadata = _http_json(url, allow_http=allow_http)
    for key in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not isinstance(metadata.get(key), str) or not metadata[key].strip():
            raise OidcError(f"Identity provider discovery is missing {key}.")
    if metadata["issuer"].rstrip("/") != base.rstrip("/"):
        raise OidcError("Identity provider discovery issuer does not match the configured issuer.")
    metadata["authorization_endpoint"] = _validate_url(
        metadata["authorization_endpoint"], "authorization endpoint", allow_http=allow_http
    )
    metadata["token_endpoint"] = _validate_url(
        metadata["token_endpoint"], "token endpoint", allow_http=allow_http
    )
    metadata["jwks_uri"] = _validate_url(
        metadata["jwks_uri"], "JWKS endpoint", allow_http=allow_http
    )
    return metadata


def make_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def authorization_url(
    config: dict[str, Any],
    state: str,
    nonce: str,
    code_challenge: str,
    redirect_uri: str,
) -> str:
    metadata = discover(str(config["issuer"]))
    params = urlencode(
        {
            "response_type": "code",
            "client_id": str(config["client_id"]),
            "redirect_uri": redirect_uri,
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    endpoint = metadata["authorization_endpoint"]
    return f"{endpoint}{'&' if '?' in endpoint else '?'}{params}"


def exchange_code(
    config: dict[str, Any],
    code: str,
    code_verifier: str,
    redirect_uri: str,
) -> tuple[str, str, str]:
    metadata = discover(str(config["issuer"]))
    basic = base64.b64encode(
        f"{config['client_id']}:{config['client_secret']}".encode("utf-8")
    ).decode("ascii")
    body = urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        }
    ).encode("ascii")
    token = _http_json(
        metadata["token_endpoint"],
        allow_http=str(metadata["token_endpoint"]).startswith("http://"),
        data=body,
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    id_token = token.get("id_token")
    if not isinstance(id_token, str) or not id_token.strip():
        raise OidcError("Identity provider did not return an ID token.")
    return id_token, metadata["issuer"], metadata["jwks_uri"]


def verify_id_token(
    config: dict[str, Any],
    id_token: str,
    nonce: str,
    issuer: str,
    jwks_uri: str,
) -> dict[str, Any]:
    try:
        jwk_client = jwt.PyJWKClient(jwks_uri, timeout=_HTTP_TIMEOUT_SECONDS)
        signing_key = jwk_client.get_signing_key_from_jwt(id_token)
        claims = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=_ALLOWED_ALGORITHMS,
            audience=str(config["client_id"]),
            issuer=issuer,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise OidcError("Identity provider token is not valid.") from exc
    except Exception as exc:
        raise OidcError("Could not verify the identity provider token.") from exc
    if not isinstance(claims, dict):
        raise OidcError("Identity provider token claims are invalid.")
    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, nonce):
        raise OidcError("Identity provider token nonce does not match.")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        raise OidcError("Identity provider token has no subject.")
    return claims
