"""
console_api.py — GhostBackup central console service.

Production use requires PostgreSQL (GHOSTBACKUP_CONSOLE_DATABASE_URL) and
GHOSTBACKUP_CONSOLE_SECRET_KEY. Local development and tests can use SQLite.
Serve over HTTPS directly (TLS cert/key) or behind a reverse proxy such as Caddy.
"""

import asyncio
import hmac
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, cast
from urllib.parse import quote, urlparse

import yaml  # type: ignore[import-untyped]
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from slowapi.util import get_remote_address

from auth import (
    hash_token,
    new_enrollment_code,
    new_token,
    normalize_enrollment_code,
    role_at_least,
    totp_provisioning_uri,
    totp_qr_data_uri,
    validate_password,
    validate_role,
)
import console_oidc
from console_mail import process_email_outbox, send_smtp
from console_store import ConsoleStore
from console_models import utcnow

logger = logging.getLogger("console_api")
APP_VERSION = "4.2.1"
OFFLINE_AFTER_SECONDS = 300
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
def _rate_limit_key(request: Request) -> str:
    if getattr(request.app.state, "trust_proxy", False):
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
    return get_remote_address(request)


_limiter = Limiter(key_func=_rate_limit_key)


def load_console_config() -> dict:
    path = Path(
        os.getenv(
            "GHOSTBACKUP_CONSOLE_CONFIG",
            str(Path(__file__).parent / "config" / "console.yaml"),
        )
    )
    data: dict = {}
    if path.exists():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, yaml.YAMLError) as exc:
            logger.warning("Could not read console config %s: %s", path, exc)

    def pick(env: str, key: str, default: str = "") -> str:
        value = os.getenv(env)
        if value is not None and value != "":
            return str(value)
        raw = data.get(key, default)
        return str(raw) if raw is not None else default

    def pick_bool(env: str, key: str, default: bool = False) -> bool:
        value = os.getenv(env)
        if value is None or value.strip() == "":
            raw = data.get(key, default)
        else:
            raw = value
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in ("1", "true", "yes", "on")

    return {
        "database_url": pick("GHOSTBACKUP_CONSOLE_DATABASE_URL", "database_url"),
        "host": pick("GHOSTBACKUP_CONSOLE_HOST", "host", "127.0.0.1"),
        "port": int(pick("GHOSTBACKUP_CONSOLE_PORT", "port", "8780") or 8780),
        "tls_cert": pick("GHOSTBACKUP_CONSOLE_TLS_CERT", "tls_cert"),
        "tls_key": pick("GHOSTBACKUP_CONSOLE_TLS_KEY", "tls_key"),
        "setup_token": pick("GHOSTBACKUP_CONSOLE_SETUP_TOKEN", "setup_token"),
        "secret_key": pick("GHOSTBACKUP_CONSOLE_SECRET_KEY", "secret_key"),
        "dist_dir": pick("GHOSTBACKUP_CONSOLE_DIST", "dist_dir"),
        "trust_proxy": pick_bool("GHOSTBACKUP_CONSOLE_TRUST_PROXY", "trust_proxy"),
        "oidc_issuer": pick("GHOSTBACKUP_CONSOLE_OIDC_ISSUER", "oidc_issuer"),
        "oidc_client_id": pick("GHOSTBACKUP_CONSOLE_OIDC_CLIENT_ID", "oidc_client_id"),
        "oidc_client_secret": pick(
            "GHOSTBACKUP_CONSOLE_OIDC_CLIENT_SECRET", "oidc_client_secret"
        ),
        "oidc_allowed_domains": pick(
            "GHOSTBACKUP_CONSOLE_OIDC_ALLOWED_DOMAINS", "oidc_allowed_domains"
        ),
        "oidc_display_name": pick(
            "GHOSTBACKUP_CONSOLE_OIDC_DISPLAY_NAME", "oidc_display_name", "SSO"
        ),
        "oidc_redirect_uri": pick(
            "GHOSTBACKUP_CONSOLE_OIDC_REDIRECT_URI", "oidc_redirect_uri"
        ),
    }


def _resolve_setup_token(provided: Optional[str], store: ConsoleStore) -> str:
    if provided:
        return provided
    env_token = os.getenv("GHOSTBACKUP_CONSOLE_SETUP_TOKEN", "").strip()
    if env_token:
        return env_token
    token = secrets.token_urlsafe(24)
    if store.count_users() == 0:
        logger.warning(
            "First-run setup token: %s (set GHOSTBACKUP_CONSOLE_SETUP_TOKEN to choose your own)",
            token,
        )
        token_path = Path(__file__).parent / "config" / "console.setup.token"
        try:
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(token, encoding="utf-8")
            try:
                os.chmod(token_path, 0o600)
            except OSError:
                pass
        except OSError:
            pass
    return token


def _dt_parse(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _agent_view(agent: dict, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    seen = _dt_parse(agent.get("last_seen_at"))
    online = bool(seen and (now - seen).total_seconds() <= OFFLINE_AFTER_SECONDS)
    if not online:
        health = "offline"
    elif agent.get("backups_paused"):
        health = "paused"
    elif agent.get("last_run_status") == "success":
        health = "ok"
    elif agent.get("last_run_status") == "partial":
        health = "warning"
    elif agent.get("last_run_status") == "failed":
        health = "error"
    elif agent.get("last_run_status") == "interrupted":
        health = "interrupted"
    else:
        health = "unknown"
    total = agent.get("disk_total_bytes")
    free = agent.get("disk_free_bytes")
    free_percent = None
    if isinstance(total, int) and isinstance(free, int) and total > 0:
        free_percent = round(max(0.0, min(100.0, free / total * 100)), 1)
    return {**agent, "online": online, "health": health, "disk_free_percent": free_percent}


def _validate_smtp_request(body: dict) -> list[str]:
    recipients = body.get("recipients") or []
    if not isinstance(recipients, list):
        raise HTTPException(400, "Recipients must be a list of email addresses.")
    clean: list[str] = []
    for item in recipients:
        address = str(item).strip()
        if not address:
            continue
        if not EMAIL_RE.fullmatch(address) or len(address) > 254:
            raise HTTPException(400, f"Invalid email address: {address[:60]}")
        clean.append(address)
    host = str(body.get("host") or "").strip()
    if any(ch in host for ch in "\r\n\x00"):
        raise HTTPException(400, "SMTP host is invalid.")
    if not isinstance(body.get("port", 587), int) or isinstance(body.get("port"), bool):
        raise HTTPException(400, "SMTP port must be a number.")
    port = int(body.get("port", 587))
    if port < 1 or port > 65535:
        raise HTTPException(400, "SMTP port must be between 1 and 65535.")
    if bool(body.get("enabled")) and (not host or not clean):
        raise HTTPException(400, "SMTP host and at least one recipient are required.")
    if bool(body.get("enabled")) and not (body.get("from_address") or body.get("user")):
        raise HTTPException(400, "SMTP from address or user is required.")
    return clean


# ── Request models ────────────────────────────────────────────────────────────


class SetupRequest(BaseModel):
    username: str
    display_name: str = ""
    password: str
    setup_token: str = ""


class LoginRequest(BaseModel):
    username: str
    password: str
    code: Optional[str] = None


class MfaVerifyRequest(BaseModel):
    code: str = ""


class OidcExchangeRequest(BaseModel):
    code: str = ""


class UserCreateRequest(BaseModel):
    username: str
    display_name: str = ""
    password: str
    role: str = "viewer"


class UserUpdateRequest(BaseModel):
    display_name: Optional[str] = None
    role: Optional[str] = None
    disabled: Optional[bool] = None
    password: Optional[str] = None


class EnrollmentCreateRequest(BaseModel):
    label: str = ""
    expires_in_minutes: int = 60


class EnrollRequest(BaseModel):
    code: str
    name: str
    machine_name: str = ""
    app_version: str = ""


class HeartbeatRun(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int
    started_at: Optional[str] = Field(default=None, max_length=60)
    finished_at: Optional[str] = Field(default=None, max_length=60)
    status: str = Field(default="", max_length=30)
    files_transferred: int = Field(default=0, ge=0)
    files_skipped: int = Field(default=0, ge=0)
    files_failed: int = Field(default=0, ge=0)
    bytes_transferred: int = Field(default=0, ge=0)
    duration_seconds: int = Field(default=0, ge=0)


class HeartbeatAlert(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int
    level: str = Field(default="info", max_length=20)
    title: str = Field(default="", max_length=200)
    created_at: Optional[str] = Field(default=None, max_length=60)


class HeartbeatDisk(BaseModel):
    total_bytes: Optional[int] = Field(default=None, ge=0)
    free_bytes: Optional[int] = Field(default=None, ge=0)


class HeartbeatHealth(BaseModel):
    encryption_enabled: bool = False
    backups_paused: bool = False


class HeartbeatDrill(BaseModel):
    model_config = ConfigDict(extra="ignore")
    last_completed: Optional[str] = Field(default=None, max_length=60)
    status: str = Field(default="", max_length=20)
    files_checked: int = Field(default=0, ge=0)
    files_failed: int = Field(default=0, ge=0)
    checked_at: Optional[str] = Field(default=None, max_length=60)
    interval_days: int = Field(default=30, ge=1, le=365)


class HeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    machine_name: str = Field(default="", max_length=120)
    app_version: str = Field(default="", max_length=40)
    disk: HeartbeatDisk = Field(default_factory=HeartbeatDisk)
    health: HeartbeatHealth = Field(default_factory=HeartbeatHealth)
    runs: list[HeartbeatRun] = Field(default_factory=list, max_length=100)
    alerts: list[HeartbeatAlert] = Field(default_factory=list, max_length=100)
    drill: Optional[HeartbeatDrill] = None


class SmtpUpdateRequest(BaseModel):
    enabled: bool = False
    host: str = ""
    port: int = 587
    use_tls: bool = True
    use_ssl: bool = False
    user: str = ""
    from_address: str = ""
    recipients: list[str] = Field(default_factory=list)
    password: Optional[str] = None
    clear_password: bool = False


# ── App factory ───────────────────────────────────────────────────────────────


def create_app(
    database_url: Optional[str] = None,
    store: Optional[ConsoleStore] = None,
    dist_dir: Optional[Path] = None,
    setup_token: Optional[str] = None,
    start_worker: bool = True,
    secret_key: Optional[bytes] = None,
    trust_proxy: Optional[bool] = None,
    oidc_settings: Optional[dict] = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings: dict = {}
        resolved_trust_proxy = trust_proxy
        resolved_oidc = oidc_settings
        active_store = store
        if active_store is None:
            settings = load_console_config()
            configured_key = secret_key
            if configured_key is None and settings.get("secret_key"):
                configured_key = str(settings["secret_key"]).encode("ascii")
            active_store = ConsoleStore(
                settings.get("database_url") or database_url,
                secret_key=configured_key,
            )
        if resolved_trust_proxy is None:
            if not settings:
                settings = load_console_config()
            resolved_trust_proxy = bool(settings.get("trust_proxy", False))
        if resolved_oidc is None:
            if not settings:
                settings = load_console_config()
            resolved_oidc = {
                key: settings.get(key, "")
                for key in (
                    "oidc_issuer",
                    "oidc_client_id",
                    "oidc_client_secret",
                    "oidc_allowed_domains",
                    "oidc_display_name",
                    "oidc_redirect_uri",
                )
            }
        app.state.trust_proxy = resolved_trust_proxy
        app.state.oidc = resolved_oidc
        app.state.store = active_store
        app.state.setup_token = _resolve_setup_token(setup_token, active_store)
        stop_event = asyncio.Event()
        app.state.stop_event = stop_event

        async def _outbox_loop() -> None:
            while not stop_event.is_set():
                try:
                    await asyncio.to_thread(process_email_outbox, active_store)
                except Exception as exc:
                    logger.warning("Console email outbox worker error: %s", exc)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=10)
                except (asyncio.TimeoutError, TimeoutError):
                    pass

        worker_task: Optional[asyncio.Task] = None
        if start_worker:
            worker_task = asyncio.create_task(_outbox_loop())
        try:
            yield
        finally:
            stop_event.set()
            if worker_task is not None:
                worker_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await worker_task
            if store is None:
                active_store.close()

    app = FastAPI(
        title="GhostBackup Central Console",
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.limiter = _limiter
    app.add_exception_handler(
        RateLimitExceeded,
        lambda req, exc: JSONResponse(
            status_code=429, content={"detail": "Too many requests. Slow down."}
        ),
    )
    app.add_middleware(SlowAPIMiddleware)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'",
        )
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        if proto == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    def get_store(request: Request) -> ConsoleStore:
        return cast(ConsoleStore, request.app.state.store)

    def bearer_token(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            return header[7:].strip()
        raise HTTPException(401, "Sign in required.")

    def current_user(
        request: Request, db: ConsoleStore = Depends(get_store)
    ) -> dict:
        token = bearer_token(request)
        user = db.get_session_user(hash_token(token))
        if user is None:
            raise HTTPException(401, "Session expired or not valid.")
        if (
            user.get("role") == "admin"
            and not user.get("mfa_enabled")
            and not user.get("oidc")
        ):
            allowed = {
                "/api/auth/me",
                "/api/auth/logout",
                "/api/auth/mfa/setup",
                "/api/auth/mfa/verify",
            }
            if request.url.path not in allowed:
                raise HTTPException(403, "Set up authenticator MFA before using the console.")
        request.state.user = user
        request.state.token_hash = hash_token(token)
        return user

    def require_role(minimum: str) -> Callable:
        def dependency(request: Request, user: dict = Depends(current_user)) -> dict:
            if not role_at_least(user.get("role", ""), minimum):
                raise HTTPException(403, "You do not have permission for this action.")
            request.state.user = user
            return user
        return dependency

    def current_agent(
        request: Request, db: ConsoleStore = Depends(get_store)
    ) -> dict:
        token = bearer_token(request)
        agent = db.get_agent_by_token_hash(hash_token(token))
        if agent is None:
            raise HTTPException(401, "Agent token is not valid.")
        return agent

    def client_ip(request: Request) -> str:
        if getattr(request.app.state, "trust_proxy", False):
            forwarded = request.headers.get("x-forwarded-for", "")
            if forwarded:
                return forwarded.split(",")[0].strip()[:64]
        return request.client.host if request.client else ""

    def permissions(user: dict) -> dict:
        return {
            "manage_users": role_at_least(user["role"], "admin"),
            "manage_enrollment": role_at_least(user["role"], "admin"),
            "manage_smtp": role_at_least(user["role"], "admin"),
            "view_audit": role_at_least(user["role"], "admin"),
            "dismiss_alerts": role_at_least(user["role"], "operator"),
            "remove_agents": role_at_least(user["role"], "admin"),
        }

    def _oidc_settings(request: Request) -> dict:
        raw = getattr(request.app.state, "oidc", {}) or {}

        def value(key: str) -> str:
            return str(raw.get(key, "") or "").strip()

        domains = tuple(
            dict.fromkeys(
                part.lower().lstrip("@")
                for part in re.split(r"[,\s]+", value("oidc_allowed_domains"))
                if part.strip()
            )
        )
        issuer = value("oidc_issuer")
        client_id = value("oidc_client_id")
        client_secret = value("oidc_client_secret")
        return {
            "issuer": issuer,
            "client_id": client_id,
            "client_secret": client_secret,
            "allowed_domains": domains,
            "display_name": value("oidc_display_name") or "SSO",
            "redirect_uri": value("oidc_redirect_uri"),
            "enabled": bool(issuer and client_id and client_secret and domains),
        }

    def _public_origin(request: Request) -> str:
        cfg = _oidc_settings(request)
        if cfg["redirect_uri"]:
            parsed = urlparse(cfg["redirect_uri"])
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
        proto = request.url.scheme
        host = request.headers.get("host") or request.url.netloc
        if getattr(request.app.state, "trust_proxy", False):
            forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
            forwarded_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
            if forwarded_proto:
                proto = forwarded_proto
            if forwarded_host:
                host = forwarded_host
        return f"{proto}://{host}".rstrip("/")

    def _callback_url(request: Request) -> str:
        cfg = _oidc_settings(request)
        if cfg["redirect_uri"]:
            return str(cfg["redirect_uri"])
        return _public_origin(request) + "/api/auth/oidc/callback"

    def _frontend_fragment_url(request: Request, fragment: str) -> str:
        return f"{_public_origin(request)}/#{fragment}"

    def _oidc_fail(
        request: Request,
        db: ConsoleStore,
        message: str,
        detail: str,
        target: str = "oidc",
    ) -> RedirectResponse:
        db.add_audit(
            None,
            "login.failed",
            target=target[:80],
            detail=detail,
            ip_address=client_ip(request),
        )
        return RedirectResponse(
            _frontend_fragment_url(request, f"oidc_error={quote(message, safe='')}"),
            status_code=302,
        )

    # ── Public ────────────────────────────────────────────────────────────────

    @app.get("/api/health")
    async def health() -> dict:
        return {"status": "ok", "service": "ghostbackup-console", "version": APP_VERSION}

    @app.get("/api/setup")
    async def setup_status(db: ConsoleStore = Depends(get_store)) -> dict:
        return {"needs_setup": db.count_users() == 0}

    @app.post("/api/setup")
    @_limiter.limit("5/minute")
    async def setup(
        request: Request,
        req: SetupRequest,
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        if db.count_users() > 0:
            raise HTTPException(409, "Console setup is already complete.")
        expected = request.app.state.setup_token or ""
        if expected and not hmac.compare_digest(req.setup_token.strip(), expected):
            raise HTTPException(403, "Setup token is incorrect.")
        try:
            validate_role("admin")
            user = db.create_user(req.username, req.display_name, req.password, "admin")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        token = new_token("gbc_")
        expires = db.create_session(user["id"], hash_token(token))
        db.add_audit(user, "setup", target=user["username"], ip_address=client_ip(request))
        return {
            "token": token,
            "expires_at": expires,
            "user": user,
            "permissions": permissions(user),
        }

    @app.post("/api/auth/login")
    @_limiter.limit("15/minute")
    async def login(
        request: Request,
        req: LoginRequest,
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        result = db.authenticate(req.username, req.password, req.code)
        if result["reason"] == "mfa_required":
            return {"mfa_required": True}
        user = result["user"]
        if user is None:
            db.add_audit(
                None,
                "login.failed",
                target=str(req.username)[:80],
                detail=result["reason"],
                ip_address=client_ip(request),
            )
            if result["reason"] == "mfa_invalid":
                raise HTTPException(401, "Invalid authentication code.")
            raise HTTPException(401, "Invalid username or password.")
        token = new_token("gbc_")
        expires = db.create_session(user["id"], hash_token(token))
        db.add_audit(user, "login", target=user["username"], ip_address=client_ip(request))
        return {
            "token": token,
            "expires_at": expires,
            "user": user,
            "permissions": permissions(user),
        }

    @app.post("/api/auth/logout")
    async def logout(
        request: Request,
        user: dict = Depends(current_user),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        token_hash = getattr(request.state, "token_hash", "")
        if token_hash:
            db.delete_session(token_hash)
        db.add_audit(user, "logout", target=user["username"], ip_address=client_ip(request))
        return {"message": "Signed out."}

    @app.get("/api/auth/me")
    async def me(user: dict = Depends(current_user)) -> dict:
        return {"user": user, "permissions": permissions(user)}

    @app.get("/api/auth/sso")
    async def sso_status(request: Request) -> dict:
        cfg = _oidc_settings(request)
        return {"enabled": cfg["enabled"], "display_name": cfg["display_name"]}

    @app.get("/api/auth/oidc/start")
    @_limiter.limit("20/minute")
    async def oidc_start(
        request: Request,
        db: ConsoleStore = Depends(get_store),
    ) -> RedirectResponse:
        cfg = _oidc_settings(request)
        if not cfg["enabled"]:
            raise HTTPException(404, "SSO is not configured.")
        if db.count_users() == 0:
            raise HTTPException(409, "Complete console setup before using SSO.")
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier, challenge = console_oidc.make_pkce()
        redirect_uri = _callback_url(request)
        db.create_oidc_state(
            hash_token(state),
            {"nonce": nonce, "verifier": verifier, "redirect_uri": redirect_uri},
        )
        try:
            url = console_oidc.authorization_url(cfg, state, nonce, challenge, redirect_uri)
        except console_oidc.OidcError as exc:
            logger.warning("OIDC start failed: %s", exc)
            raise HTTPException(
                502, "Could not start SSO sign-in. Check the identity provider settings."
            ) from exc
        return RedirectResponse(url, status_code=302)

    @app.get("/api/auth/oidc/callback", name="oidc_callback")
    async def oidc_callback(
        request: Request,
        code: str = "",
        state: str = "",
        error: str = "",
        db: ConsoleStore = Depends(get_store),
    ) -> RedirectResponse:
        cfg = _oidc_settings(request)
        if not cfg["enabled"]:
            raise HTTPException(404, "SSO is not configured.")
        if db.count_users() == 0:
            return _oidc_fail(request, db, "Complete console setup first.", "oidc_setup")
        if error:
            message = "Sign-in was cancelled." if error == "access_denied" else "Identity provider sign-in failed."
            return _oidc_fail(request, db, message, "oidc_provider_error")
        if not code.strip() or not state.strip():
            return _oidc_fail(request, db, "Sign-in response is incomplete.", "oidc_incomplete")
        state_data = db.consume_oidc_state(hash_token(state.strip()))
        if not state_data:
            return _oidc_fail(request, db, "Sign-in session expired. Try again.", "oidc_state")
        try:
            id_token, issuer, jwks_uri = console_oidc.exchange_code(
                cfg,
                code.strip(),
                str(state_data.get("verifier", "")),
                str(state_data.get("redirect_uri", "")),
            )
            claims = console_oidc.verify_id_token(
                cfg,
                id_token,
                str(state_data.get("nonce", "")),
                issuer,
                jwks_uri,
            )
        except console_oidc.OidcError as exc:
            logger.warning("OIDC callback failed: %s", exc)
            return _oidc_fail(
                request,
                db,
                "Could not verify sign-in with the identity provider.",
                "oidc_token",
            )
        email = str(claims.get("email") or claims.get("preferred_username") or "").strip().lower()
        if not email or "@" not in email or len(email) > 80:
            return _oidc_fail(request, db, "The identity provider did not return an email address.", "oidc_email")
        if claims.get("email_verified") is False:
            return _oidc_fail(request, db, "The identity provider email is not verified.", "oidc_email_unverified", email)
        domain = email.rsplit("@", 1)[1]
        if domain not in cfg["allowed_domains"]:
            return _oidc_fail(request, db, "This email domain is not allowed to sign in.", "oidc_domain", email)
        subject = str(claims.get("sub") or "").strip()
        if not subject:
            return _oidc_fail(request, db, "The identity provider did not return a subject.", "oidc_subject", email)
        user = db.get_user_by_oidc(issuer, subject)
        if user is None:
            if db.get_user_by_username(email) is not None:
                return _oidc_fail(
                    request,
                    db,
                    "An account with this email already exists. Sign in with your password.",
                    "oidc_account_exists",
                    email,
                )
            try:
                user = db.create_oidc_user(
                    issuer,
                    subject,
                    email,
                    str(claims.get("name") or email)[:120],
                    "viewer",
                )
            except ValueError:
                logger.warning("OIDC account creation failed for %s", email)
                return _oidc_fail(
                    request,
                    db,
                    "Could not create the console account. Contact an admin.",
                    "oidc_provision",
                    email,
                )
            db.add_audit(
                user,
                "oidc.provision",
                target=user["username"],
                detail={"issuer": issuer, "role": user["role"]},
                ip_address=client_ip(request),
            )
        if user.get("disabled"):
            return _oidc_fail(request, db, "This account is disabled.", "oidc_disabled", email)
        login_code = new_token("gbo_")
        db.create_oidc_login(hash_token(login_code), int(user["id"]))
        return RedirectResponse(
            _frontend_fragment_url(request, f"oidc_code={quote(login_code, safe='')}"),
            status_code=302,
        )

    @app.post("/api/auth/oidc/exchange")
    @_limiter.limit("20/minute")
    async def oidc_exchange(
        request: Request,
        req: OidcExchangeRequest,
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        cfg = _oidc_settings(request)
        if not cfg["enabled"]:
            raise HTTPException(404, "SSO is not configured.")
        code = req.code.strip()
        user_id = db.consume_oidc_login(hash_token(code)) if code else None
        if user_id is None:
            raise HTTPException(400, "Sign-in code is invalid or expired.")
        user = db.get_user(user_id)
        if user is None or user.get("disabled") or not user.get("oidc"):
            raise HTTPException(401, "This account cannot sign in.")
        token = new_token("gbc_")
        expires = db.create_session(user["id"], hash_token(token))
        db.add_audit(user, "oidc.login", target=user["username"], ip_address=client_ip(request))
        return {
            "token": token,
            "expires_at": expires,
            "user": user,
            "permissions": permissions(user),
        }

    @app.post("/api/auth/mfa/setup")
    @_limiter.limit("10/minute")
    async def mfa_setup(
        request: Request,
        user: dict = Depends(current_user),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        try:
            secret = db.start_mfa_setup(user["id"])
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not secret:
            raise HTTPException(404, "User not found.")
        db.add_audit(user, "mfa.setup", target=user["username"], ip_address=client_ip(request))
        return {
            "secret": secret,
            "otpauth_uri": totp_provisioning_uri(secret, user["username"]),
            "qr_data_uri": totp_qr_data_uri(secret, user["username"]),
        }

    @app.post("/api/auth/mfa/verify")
    @_limiter.limit("10/minute")
    async def mfa_verify(
        request: Request,
        req: MfaVerifyRequest,
        user: dict = Depends(current_user),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        try:
            codes = db.verify_mfa_setup(user["id"], req.code)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not codes:
            raise HTTPException(400, "Invalid authentication code.")
        db.add_audit(user, "mfa.enable", target=user["username"], ip_address=client_ip(request))
        return {"mfa_enabled": True, "recovery_codes": codes}

    # ── Users ─────────────────────────────────────────────────────────────────

    @app.get("/api/users")
    async def list_users(
        _: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> list[dict]:
        return db.list_users()

    @app.post("/api/users", status_code=201)
    async def create_user(
        request: Request,
        req: UserCreateRequest,
        user: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        try:
            validate_role(req.role)
            created = db.create_user(req.username, req.display_name, req.password, req.role)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.add_audit(
            user,
            "user.create",
            target=created["username"],
            detail={"role": created["role"]},
            ip_address=client_ip(request),
        )
        return created

    @app.patch("/api/users/{user_id}")
    async def update_user(
        user_id: int,
        request: Request,
        req: UserUpdateRequest,
        user: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        try:
            if req.role is not None:
                validate_role(req.role)
            if req.password:
                validate_password(req.password)
            updated = db.update_user(
                user_id,
                display_name=req.display_name,
                role=req.role,
                disabled=req.disabled,
                password=req.password or None,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if updated is None:
            raise HTTPException(404, "User not found.")
        if req.disabled is True or req.password:
            db.delete_user_sessions(user_id)
        db.add_audit(
            user,
            "user.update",
            target=updated["username"],
            detail={
                "role": updated["role"],
                "disabled": updated["disabled"],
                "password_changed": bool(req.password),
            },
            ip_address=client_ip(request),
        )
        return updated

    @app.post("/api/users/{user_id}/reset-mfa")
    async def reset_user_mfa(
        user_id: int,
        request: Request,
        user: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        updated = db.reset_mfa(user_id)
        if updated is None:
            raise HTTPException(404, "User not found.")
        db.add_audit(
            user,
            "user.reset_mfa",
            target=updated["username"],
            ip_address=client_ip(request),
        )
        return updated

    # ── Enrollment and agents ────────────────────────────────────────────────

    @app.get("/api/enrollment-codes")
    async def list_enrollment_codes(
        _: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> list[dict]:
        return db.list_enrollment_codes()

    @app.post("/api/enrollment-codes", status_code=201)
    @_limiter.limit("20/minute")
    async def create_enrollment_code(
        request: Request,
        req: EnrollmentCreateRequest,
        user: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        minutes = max(5, min(int(req.expires_in_minutes), 1440))
        formatted, normalized = new_enrollment_code()
        expires = utcnow() + timedelta(minutes=minutes)
        row = db.create_enrollment_code(
            hash_token(normalized), user["id"], req.label, expires
        )
        db.add_audit(
            user,
            "enrollment.create",
            target=str(row["id"]),
            detail={"label": row["label"], "expires_at": row["expires_at"]},
            ip_address=client_ip(request),
        )
        return {**row, "code": formatted}

    @app.post("/api/agents/enroll")
    @_limiter.limit("15/minute")
    async def enroll_agent(
        request: Request,
        req: EnrollRequest,
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        name = str(req.name or "").strip()
        if not name or len(name) > 80 or any(ord(ch) < 32 for ch in name):
            raise HTTPException(400, "Agent name must be 1-80 characters.")
        normalized_code = normalize_enrollment_code(req.code)
        if not normalized_code:
            raise HTTPException(400, "Enrollment code is required.")
        token = new_token("gba_")
        try:
            agent = db.enroll_agent(
                hash_token(normalized_code),
                name,
                req.machine_name,
                req.app_version,
                hash_token(token),
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if agent is None:
            raise HTTPException(401, "Enrollment code is invalid or expired.")
        db.add_audit(
            None,
            "enrollment.use",
            target=agent["name"],
            detail={"agent_id": agent["id"]},
            ip_address=client_ip(request),
        )
        return {
            "agent_id": agent["id"],
            "agent_token": token,
            "name": agent["name"],
        }

    @app.post("/api/agents/heartbeat")
    async def heartbeat(
        request: Request,
        req: HeartbeatRequest,
        agent: dict = Depends(current_agent),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        payload = req.model_dump()
        result = db.ingest_heartbeat(agent["id"], payload)
        if result is None:
            raise HTTPException(401, "Agent token is not valid.")
        new_alerts = result.get("new_alerts") or []
        important = [
            alert for alert in new_alerts
            if str(alert.get("level", "")).lower() in ("error", "critical")
        ]
        smtp = db.get_smtp_settings()
        if important and smtp.get("enabled") and smtp.get("host") and smtp.get("recipients"):
            lines = [
                f"Agent: {agent['name']} ({req.machine_name or 'unknown machine'})",
                "",
            ]
            for alert in important[:20]:
                lines.append(
                    f"[{str(alert.get('level', '')).upper()}] "
                    f"{alert.get('title', '')} at {alert.get('created_at') or 'now'}"
                )
            db.queue_email(
                smtp["recipients"],
                f"GhostBackup alert: {agent['name']}",
                "\n".join(lines),
            )
        return {
            "ok": True,
            "agent_id": agent["id"],
            "name": agent["name"],
            "new_alerts": len(new_alerts),
        }

    # ── Console views ─────────────────────────────────────────────────────────

    @app.get("/api/console/overview")
    async def overview(
        _: dict = Depends(require_role("viewer")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        now = datetime.now(timezone.utc)
        agents = [_agent_view(agent, now) for agent in db.list_agents()]
        alerts = db.list_alerts(include_dismissed=False, limit=200)
        counts = {
            "agents": len(agents),
            "online": sum(1 for a in agents if a["online"]),
            "offline": sum(1 for a in agents if not a["online"]),
            "healthy": sum(1 for a in agents if a["online"] and a["health"] == "ok"),
            "open_alerts": len(alerts),
        }
        return {
            "generated_at": now.isoformat(),
            "counts": counts,
            "agents": agents,
            "alerts": alerts[:20],
        }

    @app.get("/api/console/agents")
    async def list_console_agents(
        _: dict = Depends(require_role("viewer")),
        db: ConsoleStore = Depends(get_store),
    ) -> list[dict]:
        now = datetime.now(timezone.utc)
        return [_agent_view(agent, now) for agent in db.list_agents()]

    @app.get("/api/console/agents/{agent_id}")
    async def get_console_agent(
        agent_id: int,
        _: dict = Depends(require_role("viewer")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        agent = db.get_agent(agent_id)
        if agent is None:
            raise HTTPException(404, "Agent not found.")
        return {
            "agent": _agent_view(agent),
            "runs": db.get_agent_runs(agent_id, limit=50),
            "alerts": db.get_agent_alerts(agent_id, limit=50),
        }

    @app.post("/api/console/agents/{agent_id}/rotate-token")
    async def rotate_console_agent_token(
        agent_id: int,
        request: Request,
        user: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        agent = db.get_agent(agent_id)
        if agent is None:
            raise HTTPException(404, "Agent not found.")
        token = new_token("gba_")
        updated = db.rotate_agent_token(agent_id, hash_token(token))
        if updated is None:
            raise HTTPException(404, "Agent not found.")
        db.add_audit(
            user,
            "agent.rotate_token",
            target=agent["name"],
            detail={"agent_id": agent_id},
            ip_address=client_ip(request),
        )
        return {
            "agent_id": updated["id"],
            "name": updated["name"],
            "agent_token": token,
        }

    @app.delete("/api/console/agents/{agent_id}")
    async def delete_console_agent(
        agent_id: int,
        request: Request,
        user: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        agent = db.get_agent(agent_id)
        if agent is None:
            raise HTTPException(404, "Agent not found.")
        db.remove_agent(agent_id)
        db.add_audit(
            user,
            "agent.remove",
            target=agent["name"],
            detail={"agent_id": agent_id},
            ip_address=client_ip(request),
        )
        return {"message": "Agent removed."}

    @app.get("/api/console/alerts")
    async def console_alerts(
        include_dismissed: bool = False,
        limit: int = Query(default=100, ge=1, le=500),
        _: dict = Depends(require_role("viewer")),
        db: ConsoleStore = Depends(get_store),
    ) -> list[dict]:
        return db.list_alerts(include_dismissed=include_dismissed, limit=limit)

    @app.post("/api/console/alerts/{alert_id}/dismiss")
    async def dismiss_console_alert(
        alert_id: int,
        request: Request,
        user: dict = Depends(require_role("operator")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        if not db.dismiss_alert(alert_id, user["id"]):
            raise HTTPException(404, "Alert not found.")
        db.add_audit(
            user, "alert.dismiss", target=str(alert_id), ip_address=client_ip(request)
        )
        return {"dismissed": alert_id}

    @app.post("/api/console/alerts/dismiss-all")
    async def dismiss_all_console_alerts(
        request: Request,
        user: dict = Depends(require_role("operator")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        count = db.dismiss_all_alerts(user["id"])
        db.add_audit(
            user, "alert.dismiss_all", detail={"dismissed": count},
            ip_address=client_ip(request),
        )
        return {"dismissed": count}

    # ── SMTP, outbox, audit ───────────────────────────────────────────────────

    @app.get("/api/console/settings/smtp")
    async def get_smtp(
        _: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        return db.get_smtp_settings()

    @app.patch("/api/console/settings/smtp")
    async def update_smtp(
        request: Request,
        req: SmtpUpdateRequest,
        user: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        payload = req.model_dump()
        clean = _validate_smtp_request(payload)
        payload["recipients"] = clean
        saved = db.save_smtp_settings(
            payload,
            password=req.password or None,
            clear_password=req.clear_password,
        )
        db.add_audit(
            user,
            "smtp.update",
            target=saved["host"],
            detail={
                "enabled": saved["enabled"],
                "recipients": len(saved["recipients"]),
                "password_changed": bool(req.password),
            },
            ip_address=client_ip(request),
        )
        return saved

    @app.post("/api/console/settings/smtp/test")
    async def test_smtp(
        request: Request,
        user: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> dict:
        settings = db.get_smtp_settings()
        if not settings.get("host") or not settings.get("recipients"):
            raise HTTPException(400, "Save an SMTP host and recipient first.")
        password = db.get_smtp_password()
        try:
            await asyncio.to_thread(
                send_smtp,
                settings,
                password,
                settings["recipients"],
                "GhostBackup console test email",
                "This is a test email from the GhostBackup central console.",
            )
        except Exception as exc:
            db.add_audit(
                user, "smtp.test.failed", detail=str(exc)[:400],
                ip_address=client_ip(request),
            )
            raise HTTPException(502, f"SMTP test failed: {exc}") from exc
        db.add_audit(user, "smtp.test", target=settings.get("host", ""),
                     ip_address=client_ip(request))
        return {"message": "Test email sent."}

    @app.get("/api/console/email-outbox")
    async def get_email_outbox(
        _: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> list[dict]:
        return db.list_email_outbox(limit=50)

    @app.get("/api/console/audit")
    async def get_audit_log(
        limit: int = Query(default=100, ge=1, le=500),
        _: dict = Depends(require_role("admin")),
        db: ConsoleStore = Depends(get_store),
    ) -> list[dict]:
        return db.list_audit(limit=limit)

    # ── Static browser console ────────────────────────────────────────────────

    configured_dist = dist_dir
    if configured_dist is None:
        settings = load_console_config()
        if settings.get("dist_dir"):
            configured_dist = Path(settings["dist_dir"])
    if configured_dist is None:
        configured_dist = Path(__file__).parent.parent / "console-dist"
    if configured_dist.exists() and (configured_dist / "index.html").exists():
        app.mount(
            "/",
            StaticFiles(directory=str(configured_dist), html=True),
            name="console-ui",
        )
    else:
        @app.get("/")
        async def console_ui_missing() -> JSONResponse:
            return JSONResponse(
                {
                    "service": "GhostBackup Central Console",
                    "message": "Console UI is not built. Run npm run build:console.",
                }
            )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    cfg = load_console_config()
    uvicorn.run(
        "console_api:app",
        host=cfg["host"],
        port=cfg["port"],
        log_level="info",
        ssl_certfile=cfg["tls_cert"] or None,
        ssl_keyfile=cfg["tls_key"] or None,
    )
