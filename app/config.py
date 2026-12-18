import os
import sys
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

_is_testing = "pytest" in sys.modules or os.getenv("TESTING", "").strip().lower() == "true"

# -----------------------------------
# ENVIRONMENT
# -----------------------------------
IS_VERCEL = os.getenv("VERCEL") == "1" or bool(os.getenv("VERCEL_ENV"))
ENVIRONMENT = os.getenv(
    "ENVIRONMENT",
    "production" if IS_VERCEL else "development",
).strip().lower()

# Public base URL of the site (used for password reset emails and HTTPS cookie detection).
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://127.0.0.1:8000").strip().rstrip("/")
if IS_VERCEL and os.getenv("VERCEL_URL") and APP_BASE_URL == "http://127.0.0.1:8000":
    APP_BASE_URL = f"https://{os.getenv('VERCEL_URL').strip().rstrip('/')}"

IS_PRODUCTION = (
    ENVIRONMENT == "production"
    or IS_VERCEL
    or APP_BASE_URL.lower().startswith("https://")
)

# -----------------------------------
# SECURITY
# -----------------------------------
_INSECURE_SECRET_KEYS = {
    "sems-secret-key-change-me-in-production",
    "your-secure-random-secret-key-here",
    "your-secure-random-secret-key",
    "replace-with-random-64-char-hex-string",
    "changeme",
    "secret",
}

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY or SECRET_KEY.strip().lower() in _INSECURE_SECRET_KEYS:
    raise ValueError("SECRET_KEY must be configured and cannot be a placeholder/default value.")

if len(SECRET_KEY) < 32 and not _is_testing:
    raise ValueError(
        "SECRET_KEY is too short (minimum 32 characters). "
        "Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\""
    )

COOKIE_SECURE = IS_PRODUCTION and not _is_testing

# -----------------------------------
# DATABASE
# -----------------------------------
# Empty in local development -> defaults to SQLite (data/database.db).
# Required in production/Vercel -> PostgreSQL URL (e.g., Neon or Supabase).
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if IS_VERCEL and not DATABASE_URL and not _is_testing:
    raise ValueError(
        "DATABASE_URL must be configured when running on Vercel (PostgreSQL connection string)."
    )

# -----------------------------------
# STORAGE (Local vs Supabase Storage)
# -----------------------------------
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
SUPABASE_STORAGE_BUCKET = os.getenv("SUPABASE_STORAGE_BUCKET", "sems-storage").strip()

_default_storage_backend = (
    "supabase" if (SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY) else "local"
)
STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", _default_storage_backend).strip().lower()

# -----------------------------------
# LLM (Groq / OpenAI-compatible)
# -----------------------------------
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip() or None
LLM_MODEL = os.getenv("LLM_MODEL", "llama-3.3-70b").strip()
LLM_API_URL = os.getenv("LLM_API_URL", "https://api.groq.com/openai/v1").strip().rstrip("/")

# -----------------------------------
# CORS / PUBLIC URL
# -----------------------------------
_raw_cors = os.getenv("CORS_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000")
CORS_ORIGINS = [orig.strip() for orig in _raw_cors.split(",") if orig.strip()]
if APP_BASE_URL and APP_BASE_URL not in CORS_ORIGINS:
    CORS_ORIGINS.append(APP_BASE_URL)
if os.getenv("VERCEL_URL"):
    _vercel_origin = f"https://{os.getenv('VERCEL_URL').strip().rstrip('/')}"
    if _vercel_origin not in CORS_ORIGINS:
        CORS_ORIGINS.append(_vercel_origin)

# -----------------------------------
# EMAIL (password reset)
# Priority: Brevo HTTPS API  ->  SMTP  ->  print link to console (dev only)
# -----------------------------------
EMAIL_FROM = os.getenv("EMAIL_FROM", "").strip()
EMAIL_FROM_NAME = os.getenv("EMAIL_FROM_NAME", "SEMS").strip()

BREVO_API_KEY = os.getenv("BREVO_API_KEY", "").strip()

SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip()

# How long a reset link stays valid (seconds)
PASSWORD_RESET_EXPIRY_SECONDS = int(os.getenv("PASSWORD_RESET_EXPIRY_SECONDS", "3600"))
