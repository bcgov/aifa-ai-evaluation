"""Load the judge's KB documents from a blob container (read-only, managed identity).

Opt-in via env vars. When unset, the local TF-IDF index over private/kb_docs is used as-is.
Needs the managed identity to have Storage Blob Data Reader on the container.
"""
from __future__ import annotations

import logging
import os
import tempfile
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

CACHE_DIR = Path(tempfile.gettempdir()) / "aifa-kb"


def configured() -> bool:
    return bool(os.getenv("JUDGE_KB_BLOB_ACCOUNT") and os.getenv("JUDGE_KB_BLOB_CONTAINER"))


@lru_cache
def kb_folder() -> Path | None:
    """Download the container once to a local cache and return the folder. None when not configured."""
    if not configured():
        return None
    account = os.environ["JUDGE_KB_BLOB_ACCOUNT"]
    container = os.environ["JUDGE_KB_BLOB_CONTAINER"]
    prefix = os.getenv("JUDGE_KB_BLOB_PREFIX", "")
    try:
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient
    except ImportError:
        log.warning("azure-identity/azure-storage-blob missing: blob KB disabled")
        return None
    out = CACHE_DIR / f"{account}-{container}".replace("/", "_")
    out.mkdir(parents=True, exist_ok=True)
    try:
        client = BlobServiceClient(account_url=f"https://{account}.blob.core.windows.net",
                                   credential=DefaultAzureCredential())
        cc = client.get_container_client(container)
        n = 0
        for blob in cc.list_blobs(name_starts_with=prefix):
            name = Path(blob.name).name
            if not name:
                continue
            with open(out / name, "wb") as f:
                f.write(cc.download_blob(blob.name).readall())
            n += 1
        log.info("judge KB loaded from blob: account=%s container=%s files=%d", account, container, n)
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("blob KB load failed, using local KB: %s", exc)
        return None