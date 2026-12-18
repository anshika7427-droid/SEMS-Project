from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import re
import sys

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.sessions import SessionMiddleware
from starlette_csrf import CSRFMiddleware

from app.config import (
    COOKIE_SECURE,
    CORS_ORIGINS,
    LLM_API_KEY,
    SECRET_KEY,
    STORAGE_BACKEND,
)
from app.database import engine, get_db
from app.routes import milestone_routes
from app.routes.analytics_routes import router as analytics_router
from app.routes.auth_routes import router as auth_router
from app.routes.notification_routes import router as notification_router
from app.routes.profile_routes import ALLOWED_AVATAR_EXTENSIONS, router as profile_router
from app.routes.resource_routes import router as resource_router
from app.routes.schedule_routes import router as schedule_router
from app.routes.study_session_routes import router as study_session_router
from app.routes.subject_routes import router as subject_router
from app.routes.task_routes import router as task_router
from app.routes.user_routes import router as user_router
from app.services.storage_service import StorageService
from app.utils.limiter import limiter

logger = logging.getLogger("main")
is_testing = "pytest" in sys.modules or os.getenv("TESTING", "").strip().lower() == "true"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Check database connectivity and schema readiness without running migrations on cold starts.
    app.state.db_connected = False
    app.state.schema_ready = False
    if not is_testing:
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
                app.state.db_connected = True
                await conn.execute(text("SELECT 1 FROM users LIMIT 1"))
                await conn.execute(text("SELECT 1 FROM schedule_analyses LIMIT 1"))
                app.state.schema_ready = True
            logger.info("Database connection and schema verified.")
        except Exception as e:
            logger.critical(
                "Database connectivity or schema check failed at startup. "
                "Ensure DATABASE_URL is valid and 'alembic upgrade head' has been applied: %s",
                e,
            )

    if not LLM_API_KEY:
        logger.info("LLM_API_KEY is not configured; smart scheduler will use the deterministic fallback engine.")
    yield


app = FastAPI(
    title="AI-Based Education Recommendation System",
    description="Modern AI Student Productivity Platform",
    version="1.0.0",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


class AppCSRFMiddleware(CSRFMiddleware):
    async def __call__(self, scope, receive, send) -> None:
        if "pytest" in sys.modules or os.getenv("TESTING", "").strip().lower() == "true":
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    session_cookie="session",
    max_age=14 * 24 * 3600,  # 14 days
    same_site="lax",
    https_only=COOKIE_SECURE,
)

app.add_middleware(
    AppCSRFMiddleware,
    secret=SECRET_KEY,
    exempt_urls=[
        re.compile(r"^/api/auth/login$"),
        re.compile(r"^/api/auth/register$"),
        re.compile(r"^/api/auth/signup$"),
        re.compile(r"^/api/auth/forgot-password$"),
        re.compile(r"^/api/auth/reset-password$"),
    ],
    cookie_name="csrftoken",
    cookie_secure=COOKIE_SECURE,
    cookie_samesite="lax",
    header_name="X-CSRFToken",
)

# -----------------------------------
# CORS CONFIG
# -----------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# -----------------------------------
# FRONTEND STATIC FILES
# -----------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
frontend_path = BASE_DIR / "frontend"

app.mount(
    "/static",
    StaticFiles(directory=frontend_path),
    name="static",
)


@app.get("/uploads/avatars/{filename}")
async def serve_avatar(filename: str, request: Request):
    """Serve user avatars from the configured storage backend (local or Supabase)."""
    session_user_id = request.session.get("user_id")
    if not session_user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    if ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid filename")
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_AVATAR_EXTENSIONS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Avatar not found")

    if filename.startswith("avatar_"):
        parts = filename.split("_", 2)
        if len(parts) >= 2 and parts[1].isdigit() and int(parts[1]) != int(session_user_id):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Unauthorized access to avatar")

    data, mime_type = await StorageService.download_bytes("avatars", filename)
    return Response(
        content=data,
        media_type=mime_type,
        headers={"Cache-Control": "private, max-age=3600"},
    )


# -----------------------------------
# PAGE ROUTES
# -----------------------------------
@app.get("/")
async def landing_page():
    return FileResponse(frontend_path / "pages" / "index.html")


@app.get("/dashboard")
async def dashboard(request: Request):
    if not request.session.get("user_id"):
        return RedirectResponse(url="/")
    return FileResponse(frontend_path / "pages" / "dashboard.html")


@app.get("/smart_scheduler")
async def smart_scheduler(request: Request):
    if not request.session.get("user_id"):
        return RedirectResponse(url="/")
    return FileResponse(frontend_path / "pages" / "smart_scheduler.html")


@app.get("/resources")
async def resources_page(request: Request):
    if not request.session.get("user_id"):
        return RedirectResponse(url="/")
    return FileResponse(frontend_path / "pages" / "resources.html")


@app.get("/profile")
async def profile_page(request: Request):
    if not request.session.get("user_id"):
        return RedirectResponse(url="/")
    return FileResponse(frontend_path / "pages" / "profile.html")


@app.get("/reset-password")
async def reset_password_page():
    return FileResponse(frontend_path / "pages" / "reset_password.html")


@app.get("/about")
async def about_page():
    return FileResponse(frontend_path / "pages" / "about.html")


@app.get("/features")
async def features_page():
    return FileResponse(frontend_path / "pages" / "features.html")


@app.get("/contact")
async def contact_page():
    return FileResponse(frontend_path / "pages" / "contact.html")


# -----------------------------------
# API TEST & HEALTH ROUTES
# -----------------------------------
@app.get("/api")
async def api_test():
    return {"message": "FastAPI backend running successfully"}


@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    db_connected = False
    schema_ready = False
    try:
        await db.execute(text("SELECT 1"))
        db_connected = True
        await db.execute(text("SELECT 1 FROM users LIMIT 1"))
        await db.execute(text("SELECT 1 FROM schedule_analyses LIMIT 1"))
        schema_ready = True
    except Exception as e:
        logger.error(f"Health check failed: {e}")

    llm_configured = bool(LLM_API_KEY)

    if db_connected and schema_ready and llm_configured:
        server_status = "healthy"
    elif db_connected and schema_ready:
        server_status = "degraded"
    else:
        server_status = "unhealthy"

    payload = {
        "status": server_status,
        "database_connected": db_connected,
        "schema_ready": schema_ready,
        "llm_configured": llm_configured,
        "storage_backend": STORAGE_BACKEND,
        "project": "AI-Based Education Recommendation System",
    }
    status_code = status.HTTP_200_OK if (db_connected and schema_ready) else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(status_code=status_code, content=payload)


# -----------------------------------
# INCLUDE ROUTES
# -----------------------------------
app.include_router(auth_router, prefix="/api/auth", tags=["Authentication"])
app.include_router(user_router, prefix="/api/users", tags=["Users"])
app.include_router(task_router, prefix="/api/tasks", tags=["Tasks"])
app.include_router(analytics_router, prefix="/api/analytics", tags=["Analytics"])
app.include_router(resource_router, prefix="/api/resources", tags=["Resources"])
app.include_router(schedule_router, prefix="/api/schedule", tags=["Schedule"])
app.include_router(subject_router, prefix="/api/subjects", tags=["Subjects"])
app.include_router(milestone_routes.router, prefix="/api/milestones", tags=["Milestones"])
app.include_router(profile_router, prefix="/api/profile", tags=["Profile"])
app.include_router(notification_router, prefix="/api/notifications", tags=["Notifications"])
app.include_router(study_session_router, prefix="/api/study-sessions", tags=["Study Sessions"])
