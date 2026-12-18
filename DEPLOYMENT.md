# SEMS Production Deployment Guide (Vercel + PostgreSQL + Supabase Storage)

This guide covers everything required to deploy **SEMS (Student Efficiency Management System)** to **Vercel** with persistent **PostgreSQL** (Neon or Supabase) and persistent **Supabase Storage**, while keeping local SQLite development working smoothly.

---

## 1. Vercel Project Configuration

1. Log in to [Vercel](https://vercel.com) and click **Add New → Project**.
2. Import your GitHub repository (`SEMS-Project`).
3. Configure **Build & Deployment Settings**:
   - **Framework Preset**: `Other` (or `FastAPI` if auto-detected)
   - **Root Directory**: `./` (the repository root — where `app/`, `frontend/`, `pyproject.toml`, `requirements.txt`, and `vercel.json` live)
   - **Production Branch**: `main`
   - **Build Command**: leave empty (Vercel installs Python dependencies automatically from `pyproject.toml` / `requirements.txt`)
   - **Output Directory**: leave empty

### How Vercel Entrypoint & Dependencies Work
- `vercel.json` routes all requests (`/(.*)`) to `/app/main.py` and sets `maxDuration: 60` seconds for AI schedule generation while excluding `tests/**`, `data/**`, `storage/**`, `screenshots/**`, `venv/**`, and `node_modules/**` from the serverless bundle.
- `pyproject.toml` declares all production runtime dependencies under `[project].dependencies` (matching `requirements.txt`), ensuring Vercel's Python builder (`uv` / `@vercel/python`) always installs `fastapi` and all required packages.
- Development/testing tools live separately in `requirements-dev.txt`.

---

## 2. Environment Variables Checklist

Add these environment variables in **Vercel Dashboard → Project → Settings → Environment Variables** (select **Production**, and **Preview** if using preview deployments).

### Required in Production
| Variable | Value / Example | Notes |
|---|---|---|
| `SECRET_KEY` | *(64-char random hex)* | Generate with `python -c "import secrets; print(secrets.token_hex(32))"`. **Never commit or reuse placeholders.** |
| `ENVIRONMENT` | `production` | Enables secure HTTPS cookies (`SameSite=Lax; Secure`). |
| `DATABASE_URL` | `postgresql+asyncpg://USER:PASSWORD@HOST/DBNAME?sslmode=require` | Managed PostgreSQL URL from Neon or Supabase. |
| `APP_BASE_URL` | `https://your-app.vercel.app` | Used in password-reset email links and CORS. |
| `CORS_ORIGINS` | `https://your-app.vercel.app` | Comma-separated allowed origins (include custom domain if any). |

### Persistent File Storage (Supabase Storage — Recommended for Uploads)
| Variable | Value / Example | Notes |
|---|---|---|
| `STORAGE_BACKEND` | `supabase` | Automatically used when Supabase credentials are present; use `local` locally. |
| `SUPABASE_URL` | `https://YOUR_PROJECT_REF.supabase.co` | Project URL from Supabase Dashboard → Project Settings → API. |
| `SUPABASE_SERVICE_ROLE_KEY` | `eyJ...` | Service Role key (keep secret, server-side only!). |
| `SUPABASE_STORAGE_BUCKET` | `sems-storage` | Private bucket name created in Supabase Storage. |

### AI Smart Scheduler (Optional — Graceful Fallback When Unset)
| Variable | Value / Example | Notes |
|---|---|---|
| `LLM_API_KEY` | `gsk_...` | Groq API key. If omitted or rate-limited, SEMS falls back automatically to the deterministic rule-based scheduler. |
| `LLM_MODEL` | `llama-3.3-70b-versatile` | Groq model identifier. |
| `LLM_API_URL` | `https://api.groq.com/openai/v1` | OpenAI-compatible inference base URL. |

### Password-Reset Email (Optional)
| Variable | Value / Example | Notes |
|---|---|---|
| `EMAIL_FROM` | `you@yourdomain.com` | Verified sender email address in Brevo. |
| `EMAIL_FROM_NAME` | `SEMS` | Display name on outgoing emails. |
| `BREVO_API_KEY` | `xkeysib-...` | Recommended for Vercel (works over HTTPS; serverless blocks raw SMTP ports). |
| `PASSWORD_RESET_EXPIRY_SECONDS` | `3600` | Reset link validity in seconds (default 1 hour). |

---

## 3. Provision PostgreSQL (Neon or Supabase)

### Option A: Neon (Recommended for Serverless)
1. Create a free project on [Neon](https://neon.tech).
2. Copy the **Connection String** (prefer the **Pooled** connection string for Vercel serverless):
   ```text
   postgresql://USER:PASSWORD@ep-xxxx-pooler.region.aws.neon.tech/neondb?sslmode=require
   ```
3. SEMS automatically normalizes `postgres://` or `postgresql://` to `postgresql+asyncpg://` and handles `sslmode=require` and `NullPool` for serverless.

### Option B: Supabase PostgreSQL
1. Create a project on [Supabase](https://supabase.com).
2. Go to **Project Settings → Database → Connection String**.
3. Use the **Transaction pooler** (port `6543`) for `DATABASE_URL` on Vercel (`statement_cache_size=0` is already configured in `app/database.py` for PgBouncer compatibility). Use the **Direct / Session** connection if needed when running `alembic upgrade head` from your local terminal.

---

## 4. Run Database Migrations & Move Existing SQLite Data

> **Important:** SEMS does **NOT** run Alembic migrations on every serverless cold start. Always run migrations explicitly from your local terminal or CI before deploying schema changes.

### Step 1: Set `DATABASE_URL` locally in your shell (without modifying `.env` SQLite dev if preferred)
```powershell
# PowerShell (Windows)
$env:SECRET_KEY = "temporary-or-your-real-32-char-secret-key"
$env:DATABASE_URL = "postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require"
```
```bash
# macOS / Linux
export SECRET_KEY="temporary-or-your-real-32-char-secret-key"
export DATABASE_URL="postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require"
```

### Step 2: Create Tables & Indexes on PostgreSQL via Alembic
```bash
alembic upgrade head
```
This runs every migration from initial schema to `head` cleanly on PostgreSQL without touching your local `data/database.db`.

### Step 3: Copy Existing Local SQLite Records to PostgreSQL (Zero Data Loss)
Your existing local accounts, subjects, tasks, milestones, resources, schedules, study sessions, and notifications in `data/database.db` can be copied safely to PostgreSQL:

```bash
# 1. Dry-run first to inspect row counts without writing
python scripts/migrate_sqlite_to_postgres.py --dry-run

# 2. Execute the migration
python scripts/migrate_sqlite_to_postgres.py
```

The migration script:
- Reads `data/database.db` in read-only fashion (never deletes or modifies SQLite).
- Aborts safely if target PostgreSQL tables already contain rows.
- Copies all tables in foreign-key dependency order preserving primary keys.
- Resets PostgreSQL `SERIAL` sequences so new records increment cleanly.

> **Note:** Clear `$env:DATABASE_URL` (or open a fresh terminal) afterward to continue developing locally against SQLite.

---

## 5. Configure Persistent File Storage (Supabase Storage)

Vercel serverless filesystems are read-only (`/var/task`) and ephemeral (`/tmp`). Configure Supabase Storage for avatars and study resources:

1. In your [Supabase](https://supabase.com) project, go to **Storage → Buckets → New Bucket**.
2. Name the bucket **`sems-storage`** (or match `SUPABASE_STORAGE_BUCKET`).
3. Keep the bucket **Private** (uncheck *Public bucket*). SEMS verifies ownership server-side on `/api/resources/download/{id}` and serves avatars via `/uploads/avatars/{filename}`.
4. Copy **Project URL** (`SUPABASE_URL`) and **service_role** key (`SUPABASE_SERVICE_ROLE_KEY`) from **Project Settings → API** into Vercel Environment Variables, and set `STORAGE_BACKEND=supabase`.

*(Optional)* If you have existing local files in `storage/avatars/` or `storage/resources/`, upload them to the `avatars/` and `resources/` folders inside the `sems-storage` bucket preserving the exact filenames stored in the database.

> **Note on Upload Sizes on Vercel:** Vercel Serverless Functions enforce a **4.5 MB** request/response payload limit (`FUNCTION_PAYLOAD_TOO_LARGE`). Keep uploaded avatars and study resource PDFs under ~4 MB when deploying on Vercel serverless.

---

## 6. Deploy & Verify Production

1. Commit and push your changes to `main` on GitHub (Vercel will trigger an automatic deployment), or deploy via CLI:
   ```bash
   npx vercel --prod
   ```
2. **Verify Deployment**:
   - **Health Check**: Visit `https://your-app.vercel.app/health`.
     Expected JSON (HTTP `200`):
     ```json
     {
       "status": "healthy",
       "database_connected": true,
       "schema_ready": true,
       "llm_configured": true,
       "storage_backend": "supabase",
       "project": "AI-Based Education Recommendation System"
     }
     ```
     *(If `LLM_API_KEY` is omitted, `status` is `"degraded"` and the deterministic scheduler runs automatically.)*
   - **Authentication**: Register a new account, log in, refresh `/dashboard` (verifies session cookie persistence), and log out.
   - **Multi-User Isolation**: Log in with two separate accounts in different browsers/incognito windows and verify each student sees only their own subjects, tasks, milestones, resources, schedules, and analytics.
   - **Smart Scheduler**: Add subjects/milestones and click **Generate AI Study Plan**.
   - **Uploads**: Upload a PDF resource on `/resources` and download it; upload an avatar on `/profile`.

---

## 7. Troubleshooting Vercel Runtime Logs

Open **Vercel Dashboard → Project → Deployments → [Deployment] → Logs** (or run `vercel logs <url>`):

- **`ModuleNotFoundError: No module named 'fastapi'`**:
  - Verify Vercel **Root Directory** is `./` (repo root) and both `pyproject.toml` (`[project].dependencies`) and `requirements.txt` are committed on the deployed branch. Redeploy without build cache if upgrading from an older commit.
- **`503` on `/health` (`database_connected: false` or `schema_ready: false`)**:
  - Confirm `DATABASE_URL` is set in Vercel Environment Variables and includes `?sslmode=require`.
  - Confirm you ran `alembic upgrade head` against your PostgreSQL database.
- **Session / Login resets immediately on redirect to `/dashboard`**:
  - Verify `ENVIRONMENT=production` (or `APP_BASE_URL=https://...`) is set consistently, `SECRET_KEY` is set (and identical across serverless instances), and you are accessing via `https://`.
- **File uploads return `503 Persistent cloud storage is not configured`**:
  - Ensure `STORAGE_BACKEND=supabase`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, and `SUPABASE_STORAGE_BUCKET` are set in Vercel Environment Variables.
- **AI Scheduler falls back to rule-based schedule**:
  - Check `LLM_API_KEY` and `LLM_MODEL` (e.g. `llama-3.3-70b-versatile`) in Vercel logs for Groq `401` (invalid key) or `429` (rate limit). The fallback scheduler guarantees uninterrupted schedule generation.
