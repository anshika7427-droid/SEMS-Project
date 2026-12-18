from fastapi import APIRouter, BackgroundTasks, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
import logging

from app.database import get_db
from app.models import User
from app.schemas import (
    UserCreate, UserLogin, MessageResponse, LoginResponse, AuthStatusResponse,
    ForgotPasswordRequest, ResetPasswordRequest
)
from app.auth import get_current_user
from app.services.auth_service import AuthService
from app.services.email_service import send_password_reset_email
from app.config import APP_BASE_URL
from app.utils.limiter import limiter

router = APIRouter()
logger = logging.getLogger("auth_routes")

# SIGNUP / REGISTER
@router.post("/register", response_model=MessageResponse)
@router.post("/signup", response_model=MessageResponse)
@limiter.limit("5/minute")
async def register(request: Request, user: UserCreate, db: AsyncSession = Depends(get_db)):
    await AuthService.register(db, user)
    return MessageResponse(
        message="Account created successfully"
    )

# LOGIN
@router.post("/login", response_model=LoginResponse)
@limiter.limit("5/minute")
async def login(request: Request, user: UserLogin, db: AsyncSession = Depends(get_db)):
    db_user = await AuthService.login(db, user, request.session)
    from app.routes.notification_routes import generate_exam_notifications
    await generate_exam_notifications(db_user.id, db)
    return LoginResponse(
        message="Login successful",
        user_id=db_user.id,
        name=db_user.name,
        email=db_user.email
    )

# FORGOT PASSWORD (sends a reset link by email)
@router.post("/forgot-password", response_model=MessageResponse)
@limiter.limit("3/minute")
async def forgot_password(
    request: Request,
    payload: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db)
):
    result = await AuthService.request_password_reset(db, payload.email)
    if result:
        user, token = result
        reset_link = f"{APP_BASE_URL}/reset-password?token={token}"
        # Sent in the background so the response is instant and identical for known/unknown emails
        background_tasks.add_task(send_password_reset_email, user.email, user.name, reset_link)
    return MessageResponse(
        message="If an account exists for that email, a password reset link has been sent."
    )

# RESET PASSWORD (uses the token from the emailed link)
@router.post("/reset-password", response_model=MessageResponse)
@limiter.limit("10/minute")
async def reset_password(request: Request, payload: ResetPasswordRequest, db: AsyncSession = Depends(get_db)):
    await AuthService.reset_password(db, payload.token, payload.new_password)
    return MessageResponse(message="Password updated successfully. You can now log in.")

# LOGOUT
@router.post("/logout", response_model=MessageResponse)
def logout(request: Request):
    AuthService.logout(request.session)
    return MessageResponse(
        message="Logout successful"
    )

# GET CURRENT USER / STATUS
@router.get("/status", response_model=AuthStatusResponse)
@router.get("/me", response_model=AuthStatusResponse)
def get_status(current_user: User = Depends(get_current_user)):
    return AuthStatusResponse(
        id=current_user.id,
        name=current_user.name,
        email=current_user.email
    )