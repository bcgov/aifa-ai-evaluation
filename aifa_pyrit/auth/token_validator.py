"""Keycloak OIDC client: discovery, JWKS validation and public-client (PKCE) token exchange."""

from __future__ import annotations

import time
from typing import Any

import httpx
import jwt

from .models import AuthConfig, AuthUser, TokenSet

ALLOWED_ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512"]
JWKS_REFRESH_MIN_INTERVAL_SECONDS = 30
HTTP_TIMEOUT_SECONDS = 10.0


class OidcError(Exception):
    status_code = 503

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class OidcUnauthorized(OidcError):
    status_code = 401


class OidcUnavailable(OidcError):
    status_code = 503


def _str_claim(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _str_list(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


class TokenValidator:
    def __init__(self, config: AuthConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.config = config
        self._transport = transport
        self._metadata: dict[str, Any] | None = None
        self._jwks: jwt.PyJWKSet | None = None
        self._jwks_fetched_at = 0.0

    def _client(self) -> httpx.AsyncClient:
        # trust_env=False: developer SOCKS/HTTP proxies (ALL_PROXY etc.) target private Azure endpoints, not Keycloak.
        return httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, trust_env=False, transport=self._transport)

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            async with self._client() as client:
                response = await client.get(url, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise OidcUnavailable("Identity provider is unreachable") from exc
        if response.status_code != 200:
            raise OidcUnavailable("Identity provider returned an unexpected response")
        try:
            payload = response.json()
        except ValueError as exc:
            raise OidcUnavailable("Identity provider returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise OidcUnavailable("Identity provider returned invalid JSON")
        return payload

    async def metadata(self) -> dict[str, Any]:
        if self._metadata is None:
            self._metadata = await self._get_json(self.config.discovery_url)
        return self._metadata

    async def public_config(self) -> dict[str, Any]:
        """Return what the browser may know about auth; never includes tokens or secrets."""
        config = {
            "mode": self.config.mode,
            "enabled": not self.config.is_mock,
            "url": "",
            "realm": "",
            "clientId": self.config.client_id,
            "audience": self.config.audience,
            "requiredRole": self.config.required_role,
            "authorizationEndpoint": "",
            "endSessionEndpoint": "",
            "scope": self.config.scope,
        }
        if self.config.is_mock:
            return config

        metadata = await self.metadata()
        base_url, realm_path = self.config.discovery_url.split("/realms/", 1)
        config.update(
            url=base_url,
            realm=realm_path.split("/", 1)[0],
            authorizationEndpoint=_str_claim(metadata, "authorization_endpoint"),
            endSessionEndpoint=_str_claim(metadata, "end_session_endpoint"),
        )
        return config

    async def validate_access_token(self, token: str) -> AuthUser:
        metadata = await self.metadata()
        issuer = _str_claim(metadata, "issuer")
        jwks_uri = _str_claim(metadata, "jwks_uri")
        if not issuer or not jwks_uri:
            raise OidcUnavailable("OIDC configuration is incomplete")

        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.InvalidTokenError as exc:
            raise OidcUnauthorized("Invalid access token") from exc
        if not isinstance(kid, str) or not kid:
            raise OidcUnauthorized("Invalid access token")

        signing_key = await self._signing_key(jwks_uri, kid)
        audience = self.config.audience
        try:
            claims = jwt.decode(
                token,
                key=signing_key.key,
                algorithms=ALLOWED_ALGORITHMS,
                issuer=issuer,
                audience=audience or None,
                options={"verify_aud": bool(audience), "require": ["exp", "iss"]},
            )
        except jwt.InvalidTokenError as exc:
            raise OidcUnauthorized("Invalid access token") from exc
        return self.build_user(claims)

    def _find_key(self, kid: str) -> jwt.PyJWK | None:
        if self._jwks is None:
            return None
        return next((key for key in self._jwks.keys if key.key_id == kid), None)

    async def _signing_key(self, jwks_uri: str, kid: str) -> jwt.PyJWK:
        key = self._find_key(kid)
        stale = time.monotonic() - self._jwks_fetched_at >= JWKS_REFRESH_MIN_INTERVAL_SECONDS
        # Refetch on an unknown kid so Keycloak key rotation is picked up, but rate-limit it.
        if key is None and (self._jwks is None or stale):
            payload = await self._get_json(jwks_uri)
            keys = [k for k in payload.get("keys", []) if isinstance(k, dict) and k.get("use", "sig") == "sig"]
            try:
                self._jwks = jwt.PyJWKSet.from_dict({"keys": keys})
            except jwt.PyJWKSetError as exc:
                raise OidcUnavailable("Identity provider published no usable signing keys") from exc
            self._jwks_fetched_at = time.monotonic()
            key = self._find_key(kid)
        if key is None:
            raise OidcUnauthorized("Access token signing key is unknown")
        return key

    @staticmethod
    def is_access_token_expired(token: str) -> bool:
        """True when the token's exp claim is in the past; tokens without a readable exp count as unexpired."""
        try:
            claims = jwt.decode(token, options={"verify_signature": False})
        except jwt.InvalidTokenError:
            return False
        exp = claims.get("exp")
        return isinstance(exp, (int, float)) and exp <= time.time()

    async def exchange_authorization_code(self, code: str, redirect_uri: str, code_verifier: str) -> TokenSet:
        return await self._exchange_token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
            }
        )

    async def refresh_tokens(self, refresh_token: str) -> TokenSet:
        return await self._exchange_token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    async def _exchange_token(self, params: dict[str, str]) -> TokenSet:
        if self.config.mode != "oidc":
            raise OidcUnauthorized("OIDC token exchange is disabled")

        metadata = await self.metadata()
        token_endpoint = _str_claim(metadata, "token_endpoint")
        if not token_endpoint:
            raise OidcUnavailable("OIDC configuration is incomplete")

        # Public client: client_id goes in the form body and there is no secret; PKCE protects the code exchange.
        form = {**params, "client_id": self.config.client_id}
        try:
            async with self._client() as client:
                response = await client.post(token_endpoint, data=form, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise OidcUnavailable("Unable to reach the OIDC token endpoint") from exc

        if response.status_code in (400, 401):
            raise OidcUnauthorized("Unable to exchange OIDC tokens")
        if response.status_code != 200:
            raise OidcUnavailable("Unable to exchange OIDC tokens")
        try:
            payload = response.json()
        except ValueError as exc:
            raise OidcUnavailable("OIDC token response is invalid") from exc

        access_token = _str_claim(payload, "access_token")
        refresh_token = _str_claim(payload, "refresh_token")
        if not access_token or not refresh_token:
            raise OidcUnavailable("OIDC token response is incomplete")
        expires_in = payload.get("expires_in")
        refresh_expires_in = payload.get("refresh_expires_in")
        return TokenSet(
            access_token=access_token,
            refresh_token=refresh_token,
            id_token=_str_claim(payload, "id_token"),
            token_type=_str_claim(payload, "token_type") or "Bearer",
            expires_in=expires_in if isinstance(expires_in, int) else 0,
            refresh_expires_in=refresh_expires_in if isinstance(refresh_expires_in, int) else 0,
        )

    def build_user(self, claims: dict[str, Any]) -> AuthUser:
        """Collect roles from realm_access, resource_access[client_id] and the BC Gov client_roles claim."""
        client_id = self.config.client_id or _str_claim(claims, "azp")
        resource_access = claims.get("resource_access")
        client_access = resource_access.get(client_id) if isinstance(resource_access, dict) else None
        realm_access = claims.get("realm_access")
        roles = {
            *_str_list(realm_access.get("roles") if isinstance(realm_access, dict) else None),
            *_str_list(client_access.get("roles") if isinstance(client_access, dict) else None),
            *_str_list(claims.get("client_roles")),
        }
        preferred_username = _str_claim(claims, "preferred_username")
        return AuthUser(
            email=_str_claim(claims, "email").lower(),
            name=_str_claim(claims, "name") or _str_claim(claims, "display_name") or preferred_username,
            preferred_username=preferred_username,
            roles=sorted(roles),
        )

    def user_has_access(self, user: AuthUser) -> bool:
        return self.config.required_role in user.roles
