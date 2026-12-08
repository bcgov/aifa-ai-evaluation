"""SSO session lifecycle, ported from the tenant onboarding portal's AuthSessionService.

The browser only ever holds an opaque HttpOnly session cookie; Keycloak tokens stay server-side.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import secrets
import weakref
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from typing import Any
from urllib.parse import urlencode, urlsplit

from starlette.requests import Request

from .models import AuthConfig, AuthUser, LoginState, RedirectState, SessionRecord, SessionResult, TokenSet
from .session_store import SessionStore, build_session_store
from .token_validator import OidcError, OidcUnavailable, TokenValidator

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "rtaas-session"
LOGIN_STATE_TTL = timedelta(minutes=10)
REDIRECT_STATE_TTL = timedelta(minutes=10)
MOCK_SESSION_TTL = timedelta(hours=8)
SESSION_REFRESH_INTERVAL = timedelta(minutes=2)
CALLBACK_PATH = "/api/auth/callback"
REDIRECT_PATH = "/api/auth/redirect"
# The SPA uses hash routes (#/new, #/live/<id>), so only these paths are valid post-auth targets.
RETURN_TO_PATHS = frozenset({"/", "/index.html", "/classic.html"})
# Session ids and state values are server-generated base64url tokens; anything else is rejected
# before it can reach the store (cookie values become blob names).
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


class AuthError(Exception):
    def __init__(self, status_code: int, detail: str, cookies: list[str] | None = None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.cookies = cookies or []


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _code_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _with_query(url: str, params: dict[str, str]) -> str:
    return f"{url}{'&' if '?' in url else '?'}{urlencode(params)}"


def normalize_return_to(value: str | None) -> str:
    """Reduce a user-supplied return target to a known same-origin SPA path (open-redirect guard)."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return "/"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return "/"
    path = parts.path if parts.path == "/" else parts.path.rstrip("/")
    if path not in RETURN_TO_PATHS:
        return "/"
    return path + (f"?{parts.query}" if parts.query else "") + (f"#{parts.fragment}" if parts.fragment else "")


class AuthSessionService:
    def __init__(self, config: AuthConfig, store: SessionStore, validator: TokenValidator):
        self.config = config
        self.store = store
        self.validator = validator
        self._refresh_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    @classmethod
    def from_settings(cls, settings: Any) -> "AuthSessionService":
        config = AuthConfig.from_settings(settings)
        return cls(config, build_session_store(config), TokenValidator(config))

    @property
    def configuration_error(self) -> str | None:
        return self.config.configuration_error()

    def _ensure_configured(self) -> None:
        if self.configuration_error:
            raise AuthError(503, "Authentication is not configured")

    def has_access(self, user: AuthUser) -> bool:
        return self.validator.user_has_access(user)

    async def public_config(self) -> dict[str, Any]:
        self._ensure_configured()
        try:
            return await self.validator.public_config()
        except OidcError as exc:
            raise AuthError(exc.status_code, exc.detail) from exc

    async def get_session(self, request: Request) -> SessionResult:
        """Return the caller's session, refreshing Keycloak tokens when they are stale."""
        self._ensure_configured()
        raw_id = request.cookies.get(SESSION_COOKIE_NAME)
        if raw_id is None:
            return SessionResult(None)
        if not TOKEN_PATTERN.match(raw_id):
            return SessionResult(None, [self._clear_cookie(request)])

        session = await asyncio.to_thread(self.store.get_session, raw_id)
        if session is None:
            return SessionResult(None, [self._clear_cookie(request)])
        if self.config.is_mock or not session.refresh_token or not self._should_refresh(session):
            return SessionResult(session)
        return await self._refresh(request, raw_id)

    async def authorize(self, request: Request) -> SessionResult:
        """Return the session when the caller is signed in with the required role, else raise 401/403/503."""
        result = await self.get_session(request)
        if result.session is None:
            raise AuthError(401, "Authentication required", result.cookies)
        if not self.has_access(result.session.user):
            raise AuthError(403, f"Access requires the '{self.config.required_role}' role", result.cookies)
        return result

    async def _refresh(self, request: Request, session_id: str) -> SessionResult:
        lock = self._refresh_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._refresh_locks[session_id] = lock

        async with lock:
            # Another request or replica may have refreshed (and rotated the refresh token) already.
            session = await asyncio.to_thread(self.store.get_session, session_id, fresh=True)
            if session is None:
                return SessionResult(None, [self._clear_cookie(request)])
            if not self._should_refresh(session):
                return SessionResult(session)

            try:
                tokens = await self.validator.refresh_tokens(session.refresh_token)
                user = await self.validator.validate_access_token(tokens.access_token)
            except OidcUnavailable:
                if not self.validator.is_access_token_expired(session.access_token):
                    logger.warning("Keycloak unavailable during token refresh; keeping the unexpired session")
                    return SessionResult(session)
                await asyncio.to_thread(self.store.delete_session, session_id)
                return SessionResult(None, [self._clear_cookie(request)])
            except OidcError:
                await asyncio.to_thread(self.store.delete_session, session_id)
                return SessionResult(None, [self._clear_cookie(request)])

            now = _utcnow()
            updated = session.model_copy(
                update={
                    "user": user,
                    "access_token": tokens.access_token,
                    "refresh_token": tokens.refresh_token,
                    "id_token": tokens.id_token or session.id_token,
                    "updated_at": now,
                    "expires_at": self._session_expiry(now, tokens),
                }
            )
            await asyncio.to_thread(self.store.save_session, updated)
            return SessionResult(updated, [self._session_cookie(request, updated)])

    async def begin_login(self, request: Request, return_to: str | None) -> tuple[str, list[str]]:
        """Return the redirect URL that starts sign-in (Keycloak with PKCE, or an immediate mock session)."""
        self._ensure_configured()
        target = normalize_return_to(return_to)
        now = _utcnow()

        if self.config.is_mock:
            session = self._new_session(self.config.mock_user, None, now + MOCK_SESSION_TTL)
            await asyncio.to_thread(self.store.save_session, session)
            return await self._stored_redirect(target), [self._session_cookie(request, session)]

        config = await self.public_config()
        authorization_endpoint = config["authorizationEndpoint"]
        if not authorization_endpoint:
            raise AuthError(503, "OIDC configuration is incomplete")

        login_state = LoginState(
            state=secrets.token_urlsafe(24),
            code_verifier=secrets.token_urlsafe(48),
            redirect_uri=self._absolute_url(request, CALLBACK_PATH),
            return_to=target,
            expires_at=now + LOGIN_STATE_TTL,
        )
        await asyncio.to_thread(self.store.save_login_state, login_state)
        return (
            _with_query(
                authorization_endpoint,
                {
                    "client_id": self.config.client_id,
                    "redirect_uri": login_state.redirect_uri,
                    "response_type": "code",
                    "response_mode": "query",
                    "scope": self.config.scope,
                    "state": login_state.state,
                    "code_challenge": _code_challenge(login_state.code_verifier),
                    "code_challenge_method": "S256",
                },
            ),
            [],
        )

    async def complete_login(
        self,
        request: Request,
        *,
        code: str | None,
        state: str | None,
        error: str | None = None,
        error_description: str | None = None,
    ) -> tuple[str, list[str]]:
        """Finish the Keycloak redirect: verify state, exchange the code with PKCE and create the session."""
        self._ensure_configured()
        if self.config.is_mock:
            raise AuthError(404, "The OIDC callback is not used in mock mode")
        if error:
            raise AuthError(401, error_description or error)
        if not code or not state or not TOKEN_PATTERN.match(state):
            raise AuthError(401, "Missing OIDC callback parameters")

        login_state = await asyncio.to_thread(self.store.consume_login_state, state)
        if login_state is None:
            raise AuthError(401, "OIDC login state is missing or expired")

        try:
            tokens = await self.validator.exchange_authorization_code(
                code, login_state.redirect_uri, login_state.code_verifier
            )
            user = await self.validator.validate_access_token(tokens.access_token)
        except OidcError as exc:
            raise AuthError(exc.status_code, exc.detail) from exc

        session = self._new_session(user, tokens, self._session_expiry(_utcnow(), tokens))
        await asyncio.to_thread(self.store.save_session, session)
        return login_state.return_to, [self._session_cookie(request, session)]

    async def complete_redirect(self, state: str | None) -> str:
        """Resolve a stored redirect state; keeps user-supplied targets out of redirect sinks."""
        if not state or not TOKEN_PATTERN.match(state):
            return "/"
        redirect_state = await asyncio.to_thread(self.store.consume_redirect_state, state)
        return redirect_state.return_to if redirect_state else "/"

    async def logout(self, request: Request, return_to: str | None) -> tuple[str, list[str]]:
        """Delete the session and, in OIDC mode, end the Keycloak session too."""
        target = normalize_return_to(return_to)
        cookies = [self._clear_cookie(request)]
        session: SessionRecord | None = None
        raw_id = request.cookies.get(SESSION_COOKIE_NAME)
        if raw_id and TOKEN_PATTERN.match(raw_id):
            session = await asyncio.to_thread(self.store.get_session, raw_id, fresh=True)
            await asyncio.to_thread(self.store.delete_session, raw_id)

        if self.configuration_error or self.config.is_mock:
            return await self._stored_redirect(target), cookies

        try:
            config = await self.validator.public_config()
        except OidcError:
            logger.warning("Keycloak unavailable during logout; cleared the local session only")
            return await self._stored_redirect(target), cookies
        end_session_endpoint = config["endSessionEndpoint"]
        if not end_session_endpoint:
            return await self._stored_redirect(target), cookies

        redirect_state = await self._create_redirect_state(target)
        params = {
            "client_id": self.config.client_id,
            "post_logout_redirect_uri": self._absolute_url(request, f"{REDIRECT_PATH}?state={redirect_state.state}"),
        }
        if session and session.id_token:
            params["id_token_hint"] = session.id_token
        return _with_query(end_session_endpoint, params), cookies

    async def _create_redirect_state(self, target: str) -> RedirectState:
        redirect_state = RedirectState(
            state=secrets.token_urlsafe(24),
            return_to=target,
            expires_at=_utcnow() + REDIRECT_STATE_TTL,
        )
        await asyncio.to_thread(self.store.save_redirect_state, redirect_state)
        return redirect_state

    async def _stored_redirect(self, target: str) -> str:
        redirect_state = await self._create_redirect_state(target)
        return f"{REDIRECT_PATH}?state={redirect_state.state}"

    def _new_session(self, user: AuthUser, tokens: TokenSet | None, expires_at: datetime) -> SessionRecord:
        now = _utcnow()
        return SessionRecord(
            id=secrets.token_urlsafe(32),
            user=user,
            access_token=tokens.access_token if tokens else "",
            refresh_token=tokens.refresh_token if tokens else "",
            id_token=tokens.id_token if tokens else "",
            created_at=now,
            updated_at=now,
            expires_at=expires_at,
        )

    def _should_refresh(self, session: SessionRecord) -> bool:
        if self.validator.is_access_token_expired(session.access_token):
            return True
        return _utcnow() - session.updated_at >= SESSION_REFRESH_INTERVAL

    @staticmethod
    def _session_expiry(now: datetime, tokens: TokenSet) -> datetime:
        return now + timedelta(seconds=max(tokens.refresh_expires_in, tokens.expires_in, 60))

    @staticmethod
    def _forwarded_proto(request: Request) -> str:
        return request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()

    def _is_secure(self, request: Request) -> bool:
        return request.url.scheme == "https" or self._forwarded_proto(request) == "https"

    def _absolute_url(self, request: Request, path: str) -> str:
        forwarded = self._forwarded_proto(request)
        scheme = forwarded if forwarded in ("http", "https") else request.url.scheme
        host = request.headers.get("host") or request.url.netloc
        return f"{scheme}://{host}{path}"

    def _session_cookie(self, request: Request, session: SessionRecord) -> str:
        max_age = max(0, int((session.expires_at - _utcnow()).total_seconds()))
        return self._serialize_cookie(request, session.id, max_age, session.expires_at)

    def _clear_cookie(self, request: Request) -> str:
        return self._serialize_cookie(request, "", 0, datetime(1970, 1, 1, tzinfo=timezone.utc))

    def _serialize_cookie(self, request: Request, value: str, max_age: int, expires_at: datetime) -> str:
        parts = [
            f"{SESSION_COOKIE_NAME}={value}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={max_age}",
            f"Expires={format_datetime(expires_at.astimezone(timezone.utc), usegmt=True)}",
        ]
        if self._is_secure(request):
            parts.append("Secure")
        return "; ".join(parts)
