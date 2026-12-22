"""Keycloak SSO for the RTaaS UI using the tenant portal's backend-for-frontend pattern."""

from aifa_pyrit.logging_utils import setup_logger

from .routes import install_auth_guard, router
from .session_service import SESSION_COOKIE_NAME, AuthError, AuthSessionService

setup_logger("aifa_pyrit.auth")

__all__ = ["AuthError", "AuthSessionService", "SESSION_COOKIE_NAME", "install_auth_guard", "router"]
