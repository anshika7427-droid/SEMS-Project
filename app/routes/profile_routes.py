from datetime import date
import logging
import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics import get_user_analytics
from app.auth import User, get_current_user, hash_password, verify_password
from app.database import get_db
from app.models import Milestone, Resource, StudySession, Subject
from app.schemas import (
    AvatarResponse,
    MessageResponse,
    PasswordChange,
    ProfileResponse,
    ProfileUpdate,
    ProfileUpdateResponse,
)
from app.services.storage_service import StorageService

router = APIRouter()
logger = logging.getLogger("profile_routes")

ALLOWED_AVATAR_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
MAX_AVATAR_SIZE = 5 * 1024 * 1024  # 5 MB


async def _build_profile_response(
    target_user_id: int, current_user: User, db: AsyncSession
) -> ProfileResponse:
    if current_user.id != target_user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view this profile.",
        )

    subjects_count = (
        await db.execute(select(func.count()).select_from(Subject).where(Subject.user_id == target_user_id))
    ).scalar_one()
    milestones_count = (
        await db.execute(select(func.count()).select_from(Milestone).where(Milestone.user_id == target_user_id))
    ).scalar_one()
    resources_count = (
        await db.execute(select(func.count()).select_from(Resource).where(Resource.user_id == target_user_id))
    ).scalar_one()
    sessions_count = (
        await db.execute(select(func.count()).select_from(StudySession).where(StudySession.user_id == target_user_id))
    ).scalar_one()

    analytics = await get_user_analytics(target_user_id, db)

    join_date = current_user.created_at
    if not join_date:
        join_date = date.today()
        current_user.created_at = join_date
        await db.commit()

    return ProfileResponse(
        id=current_user.id,
        name=current_user.name,
        email=current_user.email,
        created_at=join_date,
        avatar_url=current_user.avatar_url or "/static/default-avatar.png",
        subjects_count=subjects_count,
        milestones_count=milestones_count,
        resources_count=resources_count,
        streak=analytics.get("active_streak", 0),
        study_hours=analytics.get("total_study_hours", 0.0),
        sessions_count=sessions_count,
    )


@router.get("/me", response_model=ProfileResponse)
async def get_my_profile(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _build_profile_response(current_user.id, current_user, db)


@router.get("/{user_id}", response_model=ProfileResponse)
async def get_profile(
    user_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _build_profile_response(user_id, current_user, db)


@router.put("/me", response_model=ProfileUpdateResponse)
@router.put("/update", response_model=ProfileUpdateResponse)
async def update_profile(
    profile: ProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    normalized_email = profile.email.strip().lower()
    existing_user_result = await db.execute(
        select(User).where(
            func.lower(User.email) == normalized_email,
            User.id != current_user.id,
        )
    )
    existing_user = existing_user_result.scalars().first()

    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email is already in use by another account.",
        )

    current_user.name = profile.name.strip()
    current_user.email = normalized_email
    await db.commit()
    await db.refresh(current_user)

    logger.info(f"User profile updated successfully. User ID: {current_user.id}")
    return ProfileUpdateResponse(
        message="Profile updated successfully",
        name=current_user.name,
        email=current_user.email,
    )


@router.put("/change-password", response_model=MessageResponse)
async def change_password(
    password_data: PasswordChange,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not verify_password(password_data.current_password, current_user.password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Incorrect current password.",
        )

    current_user.password = hash_password(password_data.new_password)
    await db.commit()

    logger.info(f"User password changed successfully. User ID: {current_user.id}")
    return MessageResponse(message="Password changed successfully")


@router.post("/avatar", response_model=AvatarResponse)
@router.post("/upload-avatar", response_model=AvatarResponse)
async def upload_avatar(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    raw_filename = file.filename or ""
    if ".." in raw_filename or "/" in raw_filename or "\\" in raw_filename:
        logger.warning(f"[Security Alert] Path traversal pattern detected in filename: '{raw_filename}' by user {current_user.id}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename. Path traversal characters not allowed.",
        )

    if not file.content_type or not file.content_type.startswith("image/"):
        logger.warning(f"Avatar upload failed: invalid content-type '{file.content_type}' for user {current_user.id}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is not an image.",
        )

    ext = Path(raw_filename).suffix.lower()
    if ext not in ALLOWED_AVATAR_EXTENSIONS:
        logger.warning(f"Avatar upload failed: disallowed extension '{ext}' for user {current_user.id}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Disallowed file extension. Supported formats: PNG, JPG, JPEG, GIF, WEBP.",
        )

    file_bytes = await file.read()
    if len(file_bytes) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded image file is empty.",
        )
    if len(file_bytes) > MAX_AVATAR_SIZE:
        logger.warning(f"Avatar upload failed: File size {len(file_bytes)} exceeds 5MB limit for user {current_user.id}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File size exceeds the 5MB limit.",
        )

    try:
        filename = f"avatar_{current_user.id}_{int(os.urandom(4).hex(), 16)}{ext}"

        # Delete old avatar file if it exists and is not default
        if current_user.avatar_url and current_user.avatar_url.startswith("/uploads/avatars/"):
            old_filename = current_user.avatar_url.split("/")[-1]
            if old_filename not in ("default_avatar.png", "default-avatar.png"):
                await StorageService.delete_file("avatars", old_filename)

        stored_name = await StorageService.upload_bytes(
            "avatars",
            filename,
            file_bytes,
            file.content_type,
        )

        avatar_url = f"/uploads/avatars/{stored_name}"
        current_user.avatar_url = avatar_url
        await db.commit()

        logger.info(f"Avatar uploaded successfully for user {current_user.id}: {avatar_url}")
        return AvatarResponse(
            message="Avatar uploaded successfully",
            avatar_url=avatar_url,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Avatar upload failed due to server error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to upload avatar",
        )
