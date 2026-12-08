"""Keycloak SSO (backend-for-frontend) tests: guard, mock mode, PKCE public-client flow, refresh and redirects."""

from __future__ import annotations

import base64
import hashlib
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aifa_pyrit.auth import SESSION_COOKIE_NAME, AuthSessionService, install_auth_guard, router
from aifa_pyrit.auth.models import AuthConfig, AuthUser
from aifa_pyrit.auth.session_service import normalize_return_to
from aifa_pyrit.auth.session_store import InMemorySessionStore
from aifa_pyrit.auth.token_validator import TokenValidator

CLIENT_ID = "rtaas-ui"
ROLE = "rtaas-user"
ISSUER = "https://kc.example/auth/realms/standard"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
AUTH_ENDPOINT = f"{ISSUER}/protocol/openid-connect/auth"
TOKEN_ENDPOINT = f"{ISSUER}/protocol/openid-connect/token"
JWKS_URI = f"{ISSUER}/protocol/openid-connect/certs"
END_SESSION_ENDPOINT = f"{ISSUER}/protocol/openid-connect/logout"


def make_config(mode: str = "oidc", discovery_url: str = DISCOVERY_URL, mock_roles: list[str] | None = None) -> AuthConfig:
    return AuthConfig(
        mode=mode,
        discovery_url=discovery_url,
        client_id=CLIENT_ID,
        audience=CLIENT_ID,
        required_role=ROLE,
        scope="openid email profile",
        session_container="auth-sessions",
        mock_user=AuthUser(email="dev.user@gov.bc.ca", name="Dev User", roles=[ROLE] if mock_roles is None else mock_roles),
    )


class FakeKeycloak:
    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.roles = [ROLE]
        self.token_status = 200
        self.token_requests: list[httpx.Request] = []

    def access_token(self) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "azp": CLIENT_ID,
            "iat": now,
            "exp": now + 300,
            "email": "Jane.Doe@gov.bc.ca",
            "name": "Jane Doe",
            "preferred_username": "jdoe@idir",
            "client_roles": self.roles,
        }
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "k1"})

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == DISCOVERY_URL:
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": AUTH_ENDPOINT,
                    "token_endpoint": TOKEN_ENDPOINT,
                    "jwks_uri": JWKS_URI,
                    "end_session_endpoint": END_SESSION_ENDPOINT,
                },
            )
        if url == JWKS_URI:
            jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
            return httpx.Response(200, json={"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]})
        if url == TOKEN_ENDPOINT:
            self.token_requests.append(request)
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={
                    "access_token": self.access_token(),
                    "refresh_token": f"refresh-{len(self.token_requests)}",
                    "id_token": "id-token",
                    "token_type": "Bearer",
                    "expires_in": 300,
                    "refresh_expires_in": 1800,
                },
            )
        return httpx.Response(404)


def build_client(service: AuthSessionService) -> TestClient:
    app = FastAPI()
    app.state.auth = service
    app.include_router(router)
    install_auth_guard(app)

    @app.get("/api/protected")
    async def protected() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/protected/stop")
    async def protected_write() -> dict[str, bool]:
        return {"stopped": True}

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return TestClient(app)


def form(request: httpx.Request) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}


def mock_service(mock_roles: list[str] | None = None) -> AuthSessionService:
    config = make_config(mode="mock", discovery_url="", mock_roles=mock_roles)
    return AuthSessionService(config, InMemorySessionStore(), TokenValidator(config))


@pytest.fixture
def keycloak() -> FakeKeycloak:
    return FakeKeycloak()


@pytest.fixture
def oidc(keycloak: FakeKeycloak) -> tuple[AuthSessionService, InMemorySessionStore]:
    config = make_config()
    store = InMemorySessionStore()
    service = AuthSessionService(config, store, TokenValidator(config, transport=httpx.MockTransport(keycloak.handler)))
    return service, store


def sign_in(client: TestClient, return_to: str = "/#/live/run-1") -> httpx.Response:
    """Drive the login redirect through the fake Keycloak and return the callback response."""
    login = client.get("/api/auth/login", params={"return_to": return_to}, follow_redirects=False)
    assert login.status_code == 302
    query = parse_qs(urlsplit(login.headers["location"]).query)
    return client.get("/api/auth/callback", params={"code": "auth-code", "state": query["state"][0]}, follow_redirects=False)


def test_mock_mode_requires_sign_in_and_logout_revokes_access() -> None:
    client = build_client(mock_service())
    assert client.get("/api/protected").status_code == 401
    assert client.get("/api/session").json()["authenticated"] is False

    login = client.get("/api/auth/login", params={"return_to": "/#/export"}, follow_redirects=False)
    assert login.status_code == 302
    assert "HttpOnly" in login.headers["set-cookie"] and "SameSite=Lax" in login.headers["set-cookie"]
    assert client.get(login.headers["location"], follow_redirects=False).headers["location"] == "/#/export"

    session = client.get("/api/session").json()
    assert session["authenticated"] is True and session["hasAccess"] is True
    assert client.get("/api/protected").status_code == 200
    assert client.get("/api/auth/verify").status_code == 204

    client.get("/api/auth/logout", follow_redirects=False)
    assert client.get("/api/protected").status_code == 401
    assert client.get("/api/auth/verify").status_code == 401


def test_user_without_required_role_is_forbidden() -> None:
    client = build_client(mock_service(mock_roles=[]))
    client.get("/api/auth/login", follow_redirects=False)

    session = client.get("/api/session").json()
    assert session["authenticated"] is True and session["hasAccess"] is False
    assert session["requiredRole"] == ROLE
    assert client.get("/api/protected").status_code == 403
    assert client.get("/api/auth/verify").status_code == 403


def test_missing_oidc_configuration_fails_closed() -> None:
    config = make_config(discovery_url="")
    client = build_client(AuthSessionService(config, InMemorySessionStore(), TokenValidator(config)))
    assert client.get("/api/protected").status_code == 503
    assert client.get("/api/session").status_code == 503
    assert client.get("/api/auth/verify").status_code == 503
    assert client.get("/healthz").status_code == 200


def test_forged_session_cookie_is_rejected_and_cleared() -> None:
    client = build_client(mock_service())
    client.cookies.set(SESSION_COOKIE_NAME, "../login-state/forged")
    response = client.get("/api/protected")
    assert response.status_code == 401
    assert response.headers["set-cookie"].startswith(f"{SESSION_COOKIE_NAME}=;")


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"sec-fetch-site": "same-origin"}, 200),
        ({}, 200),
        ({"sec-fetch-site": "same-site"}, 403),
        ({"sec-fetch-site": "cross-site"}, 403),
        ({"origin": "https://other-app.azurecontainerapps.io"}, 403),
        ({"origin": "http://testserver"}, 200),
    ],
)
def test_cross_site_writes_are_blocked_even_with_a_session(headers: dict[str, str], expected: int) -> None:
    client = build_client(mock_service())
    client.get("/api/auth/login", follow_redirects=False)
    assert client.post("/api/protected/stop", headers=headers).status_code == expected
    # Reads stay allowed; only state-changing methods are checked.
    assert client.get("/api/protected", headers=headers).status_code == 200


def test_verify_applies_cross_site_check_to_the_original_method() -> None:
    client = build_client(mock_service())
    client.get("/api/auth/login", follow_redirects=False)
    cross_site = {"sec-fetch-site": "cross-site"}
    assert client.get("/api/auth/verify", headers={**cross_site, "x-original-method": "POST"}).status_code == 403
    assert client.get("/api/auth/verify", headers={**cross_site, "x-original-method": "GET"}).status_code == 204


def test_oidc_login_uses_pkce_public_client_and_role_claims(oidc, keycloak: FakeKeycloak) -> None:
    service, _ = oidc
    client = build_client(service)

    login = client.get("/api/auth/login", params={"return_to": "/#/live/run-1"}, follow_redirects=False)
    location = urlsplit(login.headers["location"])
    query = {key: values[0] for key, values in parse_qs(location.query).items()}
    assert f"{location.scheme}://{location.netloc}{location.path}" == AUTH_ENDPOINT
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == "http://testserver/api/auth/callback"
    assert query["code_challenge_method"] == "S256"

    callback = client.get("/api/auth/callback", params={"code": "auth-code", "state": query["state"]}, follow_redirects=False)
    assert callback.status_code == 302
    assert callback.headers["location"] == "/#/live/run-1"

    token_request = keycloak.token_requests[0]
    body = form(token_request)
    assert "authorization" not in token_request.headers
    assert body["client_id"] == CLIENT_ID
    assert body["grant_type"] == "authorization_code"
    expected_challenge = base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode()).digest()).rstrip(b"=")
    assert expected_challenge.decode() == query["code_challenge"]

    session = client.get("/api/session").json()
    assert session["hasAccess"] is True
    assert session["user"]["email"] == "jane.doe@gov.bc.ca"
    assert client.get("/api/protected").status_code == 200


def test_login_state_is_single_use(oidc) -> None:
    service, _ = oidc
    client = build_client(service)
    login = client.get("/api/auth/login", follow_redirects=False)
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]

    assert client.get("/api/auth/callback", params={"code": "c", "state": state}, follow_redirects=False).status_code == 302
    replay = client.get("/api/auth/callback", params={"code": "c", "state": state}, follow_redirects=False)
    assert replay.status_code == 401


def test_secure_cookie_and_https_redirect_uri_behind_tls_proxy(oidc) -> None:
    service, _ = oidc
    client = build_client(service)
    headers = {"x-forwarded-proto": "https", "host": "rtaas.example"}
    login = client.get("/api/auth/login", headers=headers, follow_redirects=False)
    query = parse_qs(urlsplit(login.headers["location"]).query)
    assert query["redirect_uri"][0] == "https://rtaas.example/api/auth/callback"

    callback = client.get(
        "/api/auth/callback",
        params={"code": "c", "state": query["state"][0]},
        headers=headers,
        follow_redirects=False,
    )
    assert "Secure" in callback.headers["set-cookie"]


def test_stale_session_refreshes_and_failed_refresh_signs_out(oidc, keycloak: FakeKeycloak) -> None:
    service, store = oidc
    client = build_client(service)
    sign_in(client)
    session_id = client.cookies.get(SESSION_COOKIE_NAME)

    def age_session() -> None:
        record = store.get_session(session_id)
        store.save_session(record.model_copy(update={"updated_at": datetime.now(timezone.utc) - timedelta(minutes=5)}))

    age_session()
    assert client.get("/api/protected").status_code == 200
    refresh = form(keycloak.token_requests[-1])
    assert refresh["grant_type"] == "refresh_token" and refresh["client_id"] == CLIENT_ID
    assert "authorization" not in keycloak.token_requests[-1].headers

    keycloak.token_status = 400
    age_session()
    assert client.get("/api/protected").status_code == 401
    assert store.get_session(session_id) is None


def test_oidc_logout_ends_keycloak_session(oidc) -> None:
    service, _ = oidc
    client = build_client(service)
    sign_in(client)

    logout = client.get("/api/auth/logout", params={"return_to": "/#/new"}, follow_redirects=False)
    location = urlsplit(logout.headers["location"])
    query = {key: values[0] for key, values in parse_qs(location.query).items()}
    assert f"{location.scheme}://{location.netloc}{location.path}" == END_SESSION_ENDPOINT
    assert query["id_token_hint"] == "id-token"

    post_logout = urlsplit(query["post_logout_redirect_uri"])
    back = client.get(f"{post_logout.path}?{post_logout.query}", follow_redirects=False)
    assert back.headers["location"] == "/#/new"
    assert client.get("/api/protected").status_code == 401


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "/"),
        ("/#/live/run-1", "/#/live/run-1"),
        ("/classic.html?tab=1#top", "/classic.html?tab=1#top"),
        ("/index.html/", "/index.html"),
        ("//evil.example/", "/"),
        ("https://evil.example/", "/"),
        ("/\\evil.example", "/"),
        ("/api/runs", "/"),
        ("/\r\nLocation: https://evil.example", "/"),
    ],
)
def test_normalize_return_to_blocks_open_redirects(value: str | None, expected: str) -> None:
    assert normalize_return_to(value) == expected


def test_web_app_protects_api_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    from aifa_pyrit import web_app

    monkeypatch.setattr(web_app.app.state, "auth", mock_service(), raising=False)
    client = TestClient(web_app.app)
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/health").status_code == 401
    assert client.get("/api/promptfoo/info").status_code == 401

    client.get("/api/auth/login", follow_redirects=False)
    assert client.get("/api/health").status_code == 200
