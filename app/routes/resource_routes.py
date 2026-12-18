from datetime import date
import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.auth import User, get_current_user
from app.database import get_db
from app.models import Resource, Subject
from app.services.storage_service import StorageService
from app.utils.helpers import pagination_params

router = APIRouter()
logger = logging.getLogger("resource_routes")

ALLOWED_EXTENSIONS = {"pdf", "docx", "pptx", "txt"}
BLOCKED_EXTENSIONS = {"exe", "bat", "js", "sh"}
MAX_RESOURCE_SIZE = 20 * 1024 * 1024  # 20MB


def _extract_original_filename(stored_name: str) -> str:
    parts = stored_name.split("_", 2)
    return parts[-1] if len(parts) >= 3 else stored_name


def _serialize_resource(r: Resource) -> dict:
    return {
        "id": r.id,
        "title": r.title,
        "file_path": f"/api/resources/download/{r.id}" if r.file_path else None,
        "file_name": _extract_original_filename(r.file_path) if r.file_path else None,
        "link": r.link,
        "upload_date": r.upload_date,
        "subject_id": r.subject_id,
        "subject_name": r.subject.name if r.subject else "Unknown",
    }


@router.get("/")
async def resource_home(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    pagination: dict = Depends(pagination_params),
):
    skip = pagination["skip"]
    limit = pagination["limit"]
    stmt = (
        select(Resource)
        .options(joinedload(Resource.subject))
        .where(Resource.user_id == current_user.id)
        .offset(skip)
        .limit(limit)
    )
    count_stmt = select(func.count(Resource.id)).where(Resource.user_id == current_user.id)

    total = (await db.execute(count_stmt)).scalar_one()
    resources = (await db.execute(stmt)).scalars().all()

    return {
        "message": "Resource route working",
        "resources": [_serialize_resource(r) for r in resources],
        "total": total,
    }


@router.post("/upload")
async def upload_resource(
    title: str = Form(...),
    subject_id: int = Form(...),
    link: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    cleaned_title = title.strip()
    if not cleaned_title:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Resource title cannot be empty.",
        )

    cleaned_link = link.strip() if link else None
    if cleaned_link and not cleaned_link.lower().startswith(("http://", "https://")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Resource link must start with http:// or https://",
        )

    # Verify subject belongs to user
    result = await db.execute(
        select(Subject).where(
            Subject.id == subject_id,
            Subject.user_id == current_user.id,
        )
    )
    subject = result.scalars().first()
    if not subject:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Subject not found or does not belong to the user",
        )

    saved_file_name = None
    if file and file.filename:
        filename_str = file.filename or ""
        if ".." in filename_str or "/" in filename_str or "\\" in filename_str:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid filename. Path traversal characters not allowed.",
            )

        ext = Path(filename_str).suffix.lstrip(".").lower()
        if ext in BLOCKED_EXTENSIONS or (ext and ext not in ALLOWED_EXTENSIONS) or not ext:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File type not allowed. Allowed types: {', '.join(sorted(ALLOWED_EXTENSIONS)).upper()}",
            )

        file_bytes = await file.read()
        if len(file_bytes) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file is empty.",
            )
        if len(file_bytes) > MAX_RESOURCE_SIZE:
            logger.warning(
                f"File upload rejected: '{file.filename}' (size {len(file_bytes)} bytes) exceeds the 20MB limit."
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File size exceeds the 20MB limit.",
            )

        filename = StorageService.generate_unique_filename(current_user.id, filename_str)
        saved_file_name = await StorageService.upload_bytes(
            "resources",
            filename,
            file_bytes,
            file.content_type or "application/octet-stream",
        )
        logger.info(f"File uploaded successfully: {saved_file_name} for user {current_user.id}")

    new_resource = Resource(
        title=cleaned_title,
        file_path=saved_file_name,
        link=cleaned_link,
        upload_date=date.today(),
        subject_id=subject_id,
        user_id=current_user.id,
    )

    db.add(new_resource)
    await db.commit()
    await db.refresh(new_resource)

    logger.info(f"Resource created in DB. ID: {new_resource.id}, User ID: {current_user.id}")
    return {
        "message": "Resource uploaded successfully",
        "resource_id": new_resource.id,
    }


@router.get("/all")
async def get_resources(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    pagination: dict = Depends(pagination_params),
):
    skip = pagination["skip"]
    limit = pagination["limit"]
    stmt = (
        select(Resource)
        .options(joinedload(Resource.subject))
        .where(Resource.user_id == current_user.id)
        .offset(skip)
        .limit(limit)
    )
    resources = (await db.execute(stmt)).scalars().all()
    return [_serialize_resource(r) for r in resources]


@router.get("/download/{resource_id}")
async def download_resource(
    resource_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Resource).where(
            Resource.id == resource_id,
            Resource.user_id == current_user.id,
        )
    )
    resource = result.scalars().first()

    if not resource or not resource.file_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resource file not found",
        )

    file_bytes, _ = await StorageService.download_bytes("resources", resource.file_path)
    original_filename = _extract_original_filename(resource.file_path).replace('"', "")

    return Response(
        content=file_bytes,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{original_filename}"'},
    )


@router.delete("/{resource_id}")
async def delete_resource(
    resource_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Resource).where(Resource.id == resource_id))
    resource = result.scalars().first()
    if not resource:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resource not found",
        )
    if resource.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Unauthorized access to this resource",
        )

    if resource.file_path:
        await StorageService.delete_file("resources", resource.file_path)

    await db.delete(resource)
    await db.commit()
    logger.info(f"Resource ID {resource_id} deleted successfully by user {current_user.id}")
    return {"message": "Resource deleted successfully"}
