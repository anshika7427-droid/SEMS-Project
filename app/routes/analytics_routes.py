from datetime import datetime, timezone
import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_engine import get_ai_recommendations
from app.analytics import get_user_analytics
from app.auth import User, get_current_user
from app.database import get_db
from app.models import StudySession, Subject
from app.schemas import StudySessionCreate

router = APIRouter()
logger = logging.getLogger("analytics_routes")


def _to_naive_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.utcnow()
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


@router.get("/")
async def analytics_home():
    return {"message": "Analytics route working"}


@router.get("/summary")
async def get_summary(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        analytics = await get_user_analytics(current_user.id, db)
        ai_recs = await get_ai_recommendations(current_user.id, db)
        return {**analytics, **ai_recs}
    except Exception as e:
        logger.error(f"Error retrieving analytics summary: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve analytics summary",
        )


@router.post("/log-session")
async def log_session(
    session: StudySessionCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        if session.subject_id is not None:
            sub_res = await db.execute(
                select(Subject).where(
                    Subject.id == session.subject_id,
                    Subject.user_id == current_user.id,
                )
            )
            if not sub_res.scalars().first():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Subject not found or does not belong to the user",
                )

        new_session = StudySession(
            user_id=current_user.id,
            subject_id=session.subject_id,
            duration_minutes=session.duration_minutes,
            completed_at=_to_naive_utc(session.completed_at),
            session_type=session.session_type,
        )
        db.add(new_session)
        await db.commit()
        await db.refresh(new_session)

        logger.info(
            f"Log study session success. User ID: {current_user.id}, Duration: {session.duration_minutes}"
        )
        return {
            "message": "Study session logged successfully",
            "session_id": new_session.id,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error logging study session: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to log study session",
        )
