import logging
import mimetypes
import os
import re
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx
from fastapi import HTTPException, status

from app.config import (
    IS_VERCEL,
    STORAGE_BACKEND,
    SUPABASE_STORAGE_BUCKET,
    SUPABASE_SERVICE_ROLE_KEY,
    SUPABASE_URL,
)

logger = logging.getLogger("storage_service")

BASE_DIR = Path(__file__).resolve().parent.parent.parent
LOCAL_STORAGE_ROOT = BASE_DIR / "storage"

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename(raw_name: str) -> str:
    """Extract safe basename and strip potentially dangerous path or control characters."""
    base = Path(raw_name or "file").name
    if ".." in base or "/" in base or "\\" in base:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename. Path traversal characters not allowed.",
        )
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        cleaned = "upload"
    return cleaned[:150]


class StorageService:
    """Unified file storage abstraction supporting local disk (dev) and Supabase Storage (prod)."""

    @staticmethod
    def _backend() -> str:
        return STORAGE_BACKEND

    @staticmethod
    def _local_dir(category: str) -> Path:
        target = LOCAL_STORAGE_ROOT / category
        target.mkdir(parents=True, exist_ok=True)
        return target

    @staticmethod
    def _ensure_supabase_configured() -> None:
        if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY or not SUPABASE_STORAGE_BUCKET:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Persistent cloud storage is not configured. "
                    "Set SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, and SUPABASE_STORAGE_BUCKET."
                ),
            )

    @staticmethod
    def _supabase_headers(content_type: Optional[str] = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    @classmethod
    def _object_key(cls, category: str, filename: str) -> str:
        safe = Path(filename).name
        if safe != filename or ".." in safe or "/" in safe or "\\" in safe:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid file path.",
            )
        return f"{category}/{safe}"

    @classmethod
    async def upload_bytes(
        cls,
        category: str,
        filename: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Persist bytes under category ('avatars' or 'resources') and return stored filename."""
        key = cls._object_key(category, filename)
        backend = cls._backend()

        if backend == "supabase":
            cls._ensure_supabase_configured()
            url = f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_STORAGE_BUCKET}/{quote(key)}"
            headers = cls._supabase_headers(content_type)
            headers["x-upsert"] = "true"
            try:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    resp = await client.post(url, content=data, headers=headers)
            except httpx.HTTPError as exc:
                logger.error(f"Supabase upload network error for {key}: {exc}")
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Cloud storage service unavailable during upload.",
                )
            if resp.status_code >= 400:
                logger.error(f"Supabase upload failed ({resp.status_code}) for {key}: {resp.text}")
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Failed to store file in cloud storage.",
                )
            return Path(filename).name

        if IS_VERCEL:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Local filesystem storage is ephemeral/read-only on Vercel. "
                    "Configure Supabase Storage environment variables for production uploads."
                ),
            )

        target_dir = cls._local_dir(category)
        file_path = (target_dir / Path(filename).name).resolve()
        if not file_path.is_relative_to(target_dir.resolve()):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid file path.")
        file_path.write_bytes(data)
        return Path(filename).name

    @classmethod
    async def download_bytes(cls, category: str, filename: str) -> tuple[bytes, str]:
        """Retrieve file bytes and guessed MIME type from storage."""
        key = cls._object_key(category, filename)
        backend = cls._backend()
        mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"

        if backend == "supabase":
            cls._ensure_supabase_configured()
            url = f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_STORAGE_BUCKET}/{quote(key)}"
            try:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    resp = await client.get(url, headers=cls._supabase_headers())
            except httpx.HTTPError as exc:
                logger.error(f"Supabase download network error for {key}: {exc}")
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Cloud storage service unavailable during download.",
                )
            if resp.status_code == 404:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
            if resp.status_code >= 400:
                logger.error(f"Supabase download failed ({resp.status_code}) for {key}: {resp.text}")
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Failed to retrieve file from cloud storage.",
                )
            return resp.content, resp.headers.get("content-type", mime_type)

        target_dir = LOCAL_STORAGE_ROOT / category
        if not target_dir.exists():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
        file_path = (target_dir / Path(filename).name).resolve()
        if not file_path.is_relative_to(target_dir.resolve()):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied or invalid file path")
        if not file_path.exists():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
        return file_path.read_bytes(), mime_type

    @classmethod
    async def delete_file(cls, category: str, filename: str) -> None:
        """Delete file from configured storage backend (best-effort if already absent)."""
        if not filename:
            return
        key = cls._object_key(category, filename)
        backend = cls._backend()

        if backend == "supabase":
            if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
                return
            url = f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_STORAGE_BUCKET}/{quote(key)}"
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.delete(url, headers=cls._supabase_headers())
                if resp.status_code >= 400 and resp.status_code != 404:
                    logger.warning(f"Supabase delete warning ({resp.status_code}) for {key}: {resp.text}")
            except httpx.HTTPError as exc:
                logger.warning(f"Supabase delete network warning for {key}: {exc}")
            return

        target_dir = LOCAL_STORAGE_ROOT / category
        if not target_dir.exists():
            return
        file_path = (target_dir / Path(filename).name).resolve()
        if file_path.is_relative_to(target_dir.resolve()) and file_path.exists():
            try:
                file_path.unlink()
            except Exception as e:
                logger.error(f"Error deleting local file {file_path}: {e}")

    @staticmethod
    def generate_unique_filename(user_id: int, original_filename: str, prefix: str = "") -> str:
        safe = sanitize_filename(original_filename)
        rand_hex = os.urandom(4).hex()
        if prefix:
            return f"{prefix}_{user_id}_{int(rand_hex, 16)}_{safe}"
        return f"{user_id}_{int(rand_hex, 16)}_{safe}"
