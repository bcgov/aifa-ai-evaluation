"""Data models for the Keycloak SSO session flow."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field

AUTH_MODES = ("oidc", "mock")


class AuthUser(BaseModel):
    email: str = ""
    name: str = ""
    preferred_username: str = ""
    roles: list[str] = Field(default_factory=list)


class TokenSet(BaseModel):
    access_token: str
    refresh_token: str
    id_token: str = ""
    token_type: str = "Bearer"
    expires_in: int = 0
    refresh_expires_in: int = 0


class SessionRecord(BaseModel):
    id: str
    user: AuthUser
    access_token: str = ""
    refresh_token: str = ""
    id_token: str = ""
    created_at: datetime
    updated_at: datetime
    expires_at: datetime


class LoginState(BaseModel):
    state: str
    code_verifier: str
    redirect_uri: str
    return_to: str
    expires_at: datetime


class RedirectState(BaseModel):
    state: str
    return_to: str
    expires_at: datetime


@dataclass(frozen=True)
class AuthConfig:
    mode: str
    discovery_url: str
    client_id: str
    audience: str
    required_role: str
    scope: str
    session_container: str
    mock_user: AuthUser

    @classmethod
    def from_settings(cls, settings: Any) -> "AuthConfig":
        required_role = (settings.oidc_required_role or "").strip()
        mock_roles: Optional[str] = settings.auth_mock_user_roles
        roles = [required_role] if mock_roles is None else [r.strip() for r in mock_roles.split(",") if r.strip()]
        client_id = (settings.oidc_client_id or "").strip()
        return cls(
            mode=(settings.auth_mode or "").strip().lower(),
            discovery_url=(settings.oidc_discovery_url or "").strip(),
            client_id=client_id,
            audience=(settings.oidc_audience or "").strip() or client_id,
            required_role=required_role,
            scope=(settings.oidc_scope or "").strip() or "openid email profile",
            session_container=(settings.auth_session_container_name or "").strip() or "auth-sessions",
            mock_user=AuthUser(
                email=(settings.auth_mock_user_email or "").strip().lower(),
                name=(settings.auth_mock_user_name or "").strip(),
                preferred_username=(settings.auth_mock_user_username or "").strip(),
                roles=roles,
            ),
        )

    @property
    def is_mock(self) -> bool:
        return self.mode == "mock"

    def configuration_error(self) -> str | None:
        """Return why auth cannot run, or None. Misconfiguration must block access, never open it."""
        if self.mode not in AUTH_MODES:
            return f"AUTH_MODE must be one of {', '.join(AUTH_MODES)}"
        if not self.required_role:
            return "OIDC_REQUIRED_ROLE must not be empty"
        if self.mode == "oidc":
            required = (("OIDC_DISCOVERY_URL", self.discovery_url), ("OIDC_CLIENT_ID", self.client_id))
            missing = [name for name, value in required if not value]
            if missing:
                return "Missing " + ", ".join(missing)
            if "/realms/" not in self.discovery_url:
                return "OIDC_DISCOVERY_URL must be a Keycloak realm discovery URL"
        return None


@dataclass
class SessionResult:
    """A session lookup plus any Set-Cookie headers the caller must append to its response."""

    session: SessionRecord | None
    cookies: list[str] = field(default_factory=list)
