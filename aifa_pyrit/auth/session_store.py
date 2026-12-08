"""Server-side storage for SSO sessions and short-lived login/redirect state."""

from __future__ import annotations

import logging
import os
import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from .models import AuthConfig, LoginState, RedirectState, SessionRecord

logger = logging.getLogger(__name__)

SESSIONS = "sessions"
LOGIN_STATES = "login-state"
REDIRECT_STATES = "redirect-state"
SESSION_CACHE_TTL_SECONDS = 30
SESSION_CACHE_MAX_ENTRIES = 256
PURGE_INTERVAL_SECONDS = 3600

Model = TypeVar("Model", bound=BaseModel)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class SessionStore(ABC):
    """Synchronous key/value store; async callers run it in a worker thread. Expired records read as missing."""

    @abstractmethod
    def _read(self, kind: str, key: str) -> str | None: ...

    @abstractmethod
    def _write(self, kind: str, key: str, payload: str, expires_at: datetime) -> None: ...

    @abstractmethod
    def _delete(self, kind: str, key: str) -> None: ...

    @abstractmethod
    def _pop(self, kind: str, key: str) -> str | None:
        """Atomically read and delete, so a login/redirect state can only be used once."""

    def _load(self, model: type[Model], kind: str, key: str, raw: str | None) -> Model | None:
        if raw is None:
            return None
        try:
            record = model.model_validate_json(raw)
        except ValidationError:
            self._delete(kind, key)
            return None
        if record.expires_at <= _utcnow():
            self._delete(kind, key)
            return None
        return record

    def get_session(self, session_id: str, *, fresh: bool = False) -> SessionRecord | None:
        return self._load(SessionRecord, SESSIONS, session_id, self._read(SESSIONS, session_id))

    def save_session(self, session: SessionRecord) -> None:
        self._write(SESSIONS, session.id, session.model_dump_json(), session.expires_at)

    def delete_session(self, session_id: str) -> None:
        self._delete(SESSIONS, session_id)

    def save_login_state(self, login_state: LoginState) -> None:
        self._write(LOGIN_STATES, login_state.state, login_state.model_dump_json(), login_state.expires_at)

    def consume_login_state(self, state: str) -> LoginState | None:
        return self._load(LoginState, LOGIN_STATES, state, self._pop(LOGIN_STATES, state))

    def save_redirect_state(self, redirect_state: RedirectState) -> None:
        self._write(REDIRECT_STATES, redirect_state.state, redirect_state.model_dump_json(), redirect_state.expires_at)

    def consume_redirect_state(self, state: str) -> RedirectState | None:
        return self._load(RedirectState, REDIRECT_STATES, state, self._pop(REDIRECT_STATES, state))


class InMemorySessionStore(SessionStore):
    """Process-local store for mock mode and single-replica local runs."""

    def __init__(self) -> None:
        self._items: dict[tuple[str, str], tuple[str, datetime]] = {}
        self._lock = threading.Lock()

    def _read(self, kind: str, key: str) -> str | None:
        with self._lock:
            item = self._items.get((kind, key))
        return item[0] if item else None

    def _write(self, kind: str, key: str, payload: str, expires_at: datetime) -> None:
        now = _utcnow()
        with self._lock:
            for expired in [k for k, (_, exp) in self._items.items() if exp <= now]:
                del self._items[expired]
            self._items[(kind, key)] = (payload, expires_at)

    def _delete(self, kind: str, key: str) -> None:
        with self._lock:
            self._items.pop((kind, key), None)

    def _pop(self, kind: str, key: str) -> str | None:
        with self._lock:
            item = self._items.pop((kind, key), None)
        return item[0] if item else None


class BlobSessionStore(SessionStore):
    """Azure Blob store shared by all replicas. Session reads are cached briefly because nginx
    checks the session on every promptfoo call."""

    def __init__(self, container_client) -> None:
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError

        self._container = container_client
        self._match_unmodified = MatchConditions.IfNotModified
        self._not_found = ResourceNotFoundError
        self._modified = ResourceModifiedError
        self._cache: dict[str, tuple[float, str]] = {}
        self._cache_lock = threading.Lock()
        self._last_purge: float | None = None

    @classmethod
    def from_environment(cls, container_name: str) -> "BlobSessionStore":
        # Reuse the report store's connection-string / managed-identity setup and container creation.
        from aifa_pyrit.storage import AzureBlobReportStore

        return cls(AzureBlobReportStore(container_name=container_name).container_client)

    @staticmethod
    def _blob_name(kind: str, key: str) -> str:
        return f"{kind}/{key}.json"

    def _read(self, kind: str, key: str) -> str | None:
        try:
            return self._container.get_blob_client(self._blob_name(kind, key)).download_blob().readall().decode("utf-8")
        except self._not_found:
            return None

    def _write(self, kind: str, key: str, payload: str, expires_at: datetime) -> None:
        self._container.get_blob_client(self._blob_name(kind, key)).upload_blob(
            payload.encode("utf-8"),
            overwrite=True,
            metadata={"expires_at": expires_at.isoformat()},
        )
        if kind == SESSIONS:
            self._cache_put(key, payload)
        self._maybe_purge()

    def _delete(self, kind: str, key: str) -> None:
        if kind == SESSIONS:
            with self._cache_lock:
                self._cache.pop(key, None)
        try:
            self._container.get_blob_client(self._blob_name(kind, key)).delete_blob()
        except self._not_found:
            pass

    def _pop(self, kind: str, key: str) -> str | None:
        blob = self._container.get_blob_client(self._blob_name(kind, key))
        try:
            downloader = blob.download_blob()
            raw = downloader.readall().decode("utf-8")
            blob.delete_blob(etag=downloader.properties.etag, match_condition=self._match_unmodified)
        except (self._not_found, self._modified):
            return None
        return raw

    def _cache_put(self, session_id: str, payload: str) -> None:
        now = time.monotonic()
        with self._cache_lock:
            if len(self._cache) >= SESSION_CACHE_MAX_ENTRIES:
                for stale in [k for k, (at, _) in self._cache.items() if now - at >= SESSION_CACHE_TTL_SECONDS]:
                    del self._cache[stale]
            self._cache[session_id] = (now, payload)

    def get_session(self, session_id: str, *, fresh: bool = False) -> SessionRecord | None:
        if not fresh:
            with self._cache_lock:
                cached = self._cache.get(session_id)
            if cached and time.monotonic() - cached[0] < SESSION_CACHE_TTL_SECONDS:
                return self._load(SessionRecord, SESSIONS, session_id, cached[1])

        raw = self._read(SESSIONS, session_id)
        if raw is None:
            with self._cache_lock:
                self._cache.pop(session_id, None)
        else:
            self._cache_put(session_id, raw)
        return self._load(SessionRecord, SESSIONS, session_id, raw)

    def _maybe_purge(self) -> None:
        """Delete abandoned records (users who never signed out) at most once an hour."""
        now = time.monotonic()
        if self._last_purge is not None and now - self._last_purge < PURGE_INTERVAL_SECONDS:
            return
        self._last_purge = now
        cutoff = _utcnow()
        try:
            for blob in self._container.list_blobs(include=["metadata"]):
                try:
                    expired = datetime.fromisoformat((blob.metadata or {}).get("expires_at", "")) <= cutoff
                except (TypeError, ValueError):
                    continue
                if expired:
                    try:
                        self._container.delete_blob(blob.name)
                    except self._not_found:
                        pass
        except Exception:
            logger.warning("Expired SSO session cleanup failed", exc_info=True)


def build_session_store(config: AuthConfig) -> SessionStore:
    if config.is_mock:
        return InMemorySessionStore()
    if not (os.getenv("AZURE_STORAGE_CONNECTION_STRING") or os.getenv("AZURE_STORAGE_ACCOUNT_NAME")):
        logger.warning("No Azure storage configured: SSO sessions are kept in memory and are not shared between replicas")
        return InMemorySessionStore()
    try:
        store = BlobSessionStore.from_environment(config.session_container)
        logger.info("Using Azure Blob SSO session store container=%s", config.session_container)
        return store
    except Exception:
        logger.exception("Azure Blob SSO session store unavailable; falling back to in-memory sessions")
        return InMemorySessionStore()
