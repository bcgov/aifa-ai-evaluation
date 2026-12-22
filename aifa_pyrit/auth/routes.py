"""FastAPI routes and the /api guard for Keycloak SSO (same /api/auth contract as the tenant portal)."""

from __future__ import annotations

from typing import Awaitable, Callable, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from .models import SessionResult
from .session_service import AuthError, AuthSessionService

PUBLIC_API_PATHS = frozenset({"/api/session"})
PUBLIC_API_PREFIX = "/api/auth/"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
NO_STORE = {"Cache-Control": "no-store"}

router = APIRouter()


def _service(request: Request) -> AuthSessionService:
    return request.app.state.auth


def is_cross_site_write(request: Request, method: str) -> bool:
    """True for a state-changing request the browser says came from another origin.

    SameSite=Lax is not enough on its own: *.azurecontainerapps.io is not a public suffix, so other
    Container Apps count as same-site and their form posts would carry the session cookie.
    """
    if method.upper() not in UNSAFE_METHODS:
        return False
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site not in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin:
        return urlsplit(origin).netloc != request.headers.get("host", "")
    return False


async def _authorize(request: Request, method: str) -> SessionResult:
    if is_cross_site_write(request, method):
        raise AuthError(403, "Cross-site request blocked")
    return await _service(request).authorize(request)


def _with_cookies(response: Response, cookies: list[str]) -> Response:
    for cookie in cookies:
        response.headers.append("set-cookie", cookie)
    return response


def _error_response(error: AuthError) -> Response:
    return _with_cookies(
        JSONResponse({"detail": error.detail}, status_code=error.status_code, headers=NO_STORE),
        error.cookies,
    )


def _redirect(url: str, cookies: list[str]) -> Response:
    return _with_cookies(RedirectResponse(url, status_code=302, headers=NO_STORE), cookies)


@router.get("/api/auth/config")
async def auth_config(request: Request) -> Response:
    try:
        return JSONResponse(await _service(request).public_config(), headers=NO_STORE)
    except AuthError as error:
        return _error_response(error)


@router.get("/api/session")
async def auth_session(request: Request) -> Response:
    service = _service(request)
    try:
        result = await service.get_session(request)
    except AuthError as error:
        return _error_response(error)
    user = result.session.user if result.session else None
    body = {
        "authenticated": user is not None,
        "hasAccess": bool(user and service.has_access(user)),
        "requiredRole": service.config.required_role,
        "user": user.model_dump() if user else None,
    }
    return _with_cookies(JSONResponse(body, headers=NO_STORE), result.cookies)


@router.get("/api/auth/login")
async def auth_login(request: Request, return_to: Optional[str] = None) -> Response:
    try:
        url, cookies = await _service(request).begin_login(request, return_to)
    except AuthError as error:
        return _error_response(error)
    return _redirect(url, cookies)


@router.get("/api/auth/callback")
async def auth_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
) -> Response:
    try:
        url, cookies = await _service(request).complete_login(
            request, code=code, state=state, error=error, error_description=error_description
        )
    except AuthError as auth_error:
        return _error_response(auth_error)
    return _redirect(url, cookies)


@router.get("/api/auth/redirect")
async def auth_redirect(request: Request, state: Optional[str] = None) -> Response:
    return _redirect(await _service(request).complete_redirect(state), [])


@router.get("/api/auth/logout")
async def auth_logout(request: Request, return_to: Optional[str] = None) -> Response:
    url, cookies = await _service(request).logout(request, return_to)
    return _redirect(url, cookies)


@router.get("/api/auth/verify")
async def auth_verify(request: Request) -> Response:
    """nginx auth_request target for routes nginx proxies past FastAPI (promptfoo): 204, 401, 403 or 503.

    nginx's auth subrequest is always a GET, so it forwards the original method in X-Original-Method.
    """
    try:
        result = await _authorize(request, request.headers.get("x-original-method", "GET"))
    except AuthError as error:
        return _error_response(error)
    return _with_cookies(Response(status_code=204, headers=NO_STORE), result.cookies)


def install_auth_guard(app: FastAPI) -> None:
    """Require a session with the configured role on every /api route except the auth endpoints.

    Fail-closed: new /api routes are protected without any per-route change.
    """

    @app.middleware("http")
    async def auth_guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.url.path
        if not path.startswith("/api/") or path in PUBLIC_API_PATHS or path.startswith(PUBLIC_API_PREFIX):
            return await call_next(request)
        try:
            result = await _authorize(request, request.method)
        except AuthError as error:
            return _error_response(error)
        return _with_cookies(await call_next(request), result.cookies)
