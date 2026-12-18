from datetime import date, timedelta
import io
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from httpx import ASGITransport, AsyncClient
import pytest

from app.database import _normalize_async_database_url, get_db, get_sync_database_url
from app.main import app


async def _signup_and_login(client: AsyncClient, name: str, email: str, password: str):
    res_reg = await client.post(
        "/api/auth/signup",
        json={"name": name, "email": email, "password": password},
    )
    assert res_reg.status_code == 200
    res_login = await client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
    )
    assert res_login.status_code == 200
    return res_login.json()


async def test_multi_user_strict_data_isolation(db):
    """
    Verify two independent student accounts (User A and User B) have complete isolation
    across subjects, tasks, milestones, resources, schedules, study sessions, and analytics.
    """
    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        future = (date.today() + timedelta(days=10)).strftime("%Y-%m-%d")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client_a, \
                   AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client_b:

            user_a = await _signup_and_login(client_a, "Student A", "student_a@example.com", "PassA123!")
            user_b = await _signup_and_login(client_b, "Student B", "student_b@example.com", "PassB123!")

            # User A: Mathematics, Science, 5 tasks, 2 milestones
            sub_math = (await client_a.post("/api/subjects/create", json={"name": "Mathematics", "difficulty": "Hard"})).json()
            sub_sci = (await client_a.post("/api/subjects/create", json={"name": "Science", "difficulty": "Medium"})).json()

            a_task_ids = []
            for i in range(5):
                t_res = await client_a.post(
                    "/api/tasks/create",
                    json={
                        "title": f"A Task {i+1}",
                        "priority": "High",
                        "deadline": future,
                        "subject_id": sub_math["id"],
                        "user_id": user_b["user_id"],  # Attempted spoofed user_id must be ignored
                    },
                )
                assert t_res.status_code == 200
                a_task_ids.append(t_res.json()["task_id"])

            a_mil_1 = (await client_a.post("/api/milestones/create", json={
                "subject_id": sub_math["id"], "subject_name": "Mathematics", "exam_date": future, "title": "Math Exam"
            })).json()
            await client_a.post("/api/milestones/create", json={
                "subject_id": sub_sci["id"], "subject_name": "Science", "exam_date": future, "title": "Science Exam"
            })

            a_res = (await client_a.post(
                "/api/resources/upload",
                data={"title": "A Secret Notes", "subject_id": sub_math["id"]},
                files={"file": ("a_notes.pdf", io.BytesIO(b"%PDF-1.4 User A"), "application/pdf")},
            )).json()

            await client_a.post("/api/analytics/log-session", json={
                "subject_id": sub_math["id"],
                "duration_minutes": 90,
                "session_type": "Pomodoro",
                "completed_at": "2026-12-17T10:00:00Z",
            })
            await client_a.post("/api/schedule/generate")

            # User B: Physics, Chemistry, 3 tasks, 1 milestone
            sub_phys = (await client_b.post("/api/subjects/create", json={"name": "Physics", "difficulty": "Hard"})).json()
            await client_b.post("/api/subjects/create", json={"name": "Chemistry", "difficulty": "Easy"})

            for i in range(3):
                t_res = await client_b.post(
                    "/api/tasks/create",
                    json={
                        "title": f"B Task {i+1}",
                        "priority": "Medium",
                        "deadline": future,
                        "subject_id": sub_phys["id"],
                    },
                )
                assert t_res.status_code == 200

            await client_b.post("/api/milestones/create", json={
                "subject_id": sub_phys["id"], "subject_name": "Physics", "exam_date": future, "title": "Physics Exam"
            })
            await client_b.post("/api/schedule/generate")

            # Verify User A only sees User A's data
            a_subs = [s["name"] for s in (await client_a.get("/api/subjects")).json()["subjects"]]
            assert set(a_subs) == {"Mathematics", "Science"}
            assert (await client_a.get("/api/tasks")).json()["total"] == 5
            assert (await client_a.get("/api/milestones")).json()["total"] == 2
            assert len((await client_a.get("/api/resources/all")).json()) == 1
            a_sched_subs = {e["subject_name"] for e in (await client_a.get("/api/schedule/all")).json()}
            assert a_sched_subs.issubset({"Mathematics", "Science"})
            a_summary = (await client_a.get("/api/analytics/summary")).json()
            assert a_summary["total_tasks"] == 5
            assert a_summary["total_study_hours"] == 1.5

            # Verify User B only sees User B's data
            b_subs = [s["name"] for s in (await client_b.get("/api/subjects")).json()["subjects"]]
            assert set(b_subs) == {"Physics", "Chemistry"}
            assert (await client_b.get("/api/tasks")).json()["total"] == 3
            assert (await client_b.get("/api/milestones")).json()["total"] == 1
            assert len((await client_b.get("/api/resources/all")).json()) == 0
            b_sched_subs = {e["subject_name"] for e in (await client_b.get("/api/schedule/all")).json()}
            assert b_sched_subs.issubset({"Physics", "Chemistry"})
            b_summary = (await client_b.get("/api/analytics/summary")).json()
            assert b_summary["total_tasks"] == 3
            assert b_summary["total_study_hours"] == 0.0

            # Cross-account access attempts by User B against User A's IDs must fail
            assert (await client_b.get(f"/api/subjects/{sub_math['id']}")).status_code == 404
            assert (await client_b.put(f"/api/subjects/{sub_math['id']}", json={"name": "Hacked"})).status_code == 404
            assert (await client_b.delete(f"/api/subjects/{sub_math['id']}")).status_code == 403

            assert (await client_b.get(f"/api/tasks/{a_task_ids[0]}")).status_code == 404
            assert (await client_b.put(f"/api/tasks/{a_task_ids[0]}", json={"status": "Completed"})).status_code == 404
            assert (await client_b.put(f"/api/tasks/complete/{a_task_ids[0]}")).status_code == 404
            assert (await client_b.delete(f"/api/tasks/{a_task_ids[0]}")).status_code == 403

            assert (await client_b.get(f"/api/milestones/{a_mil_1['id']}")).status_code == 404
            assert (await client_b.put(f"/api/milestones/{a_mil_1['id']}", json={"completion_percentage": 99})).status_code == 404
            assert (await client_b.delete(f"/api/milestones/{a_mil_1['id']}")).status_code == 403

            assert (await client_b.get(f"/api/resources/download/{a_res['resource_id']}")).status_code == 404
            assert (await client_b.delete(f"/api/resources/{a_res['resource_id']}")).status_code == 403
            assert (await client_b.get(f"/api/profile/{user_a['user_id']}")).status_code == 403
            assert (await client_b.post("/api/analytics/log-session", json={
                "subject_id": sub_math["id"], "duration_minutes": 30, "session_type": "Pomodoro"
            })).status_code == 400

            # User B deleting all their own tasks must leave User A's 5 tasks intact
            del_b = await client_b.delete("/api/tasks/delete-all")
            assert del_b.status_code == 200
            assert (await client_b.get("/api/tasks")).json()["total"] == 0
            assert (await client_a.get("/api/tasks")).json()["total"] == 5

            # Clean up uploaded resource file
            await client_a.delete(f"/api/resources/{a_res['resource_id']}")
    finally:
        app.dependency_overrides.clear()


async def test_route_fixes_profile_me_and_task_partial_update(client):
    await _signup_and_login(client, "Route User", "route@example.com", "RoutePass1!")

    # /api/profile/me must resolve without hitting /{user_id} int validation
    me_res = await client.get("/api/profile/me")
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "route@example.com"

    # Partial task update must preserve existing subject_id
    sub = (await client.post("/api/subjects/create", json={"name": "Biology", "difficulty": "Medium"})).json()
    future = (date.today() + timedelta(days=5)).strftime("%Y-%m-%d")
    task = (await client.post("/api/tasks/create", json={
        "title": "Read Ch 1", "priority": "Medium", "deadline": future, "subject_id": sub["id"]
    })).json()

    upd = await client.put(f"/api/tasks/{task['task_id']}", json={"status": "Completed"})
    assert upd.status_code == 200
    assert upd.json()["status"] == "Completed"
    assert upd.json()["subject_id"] == sub["id"]


async def test_avatar_upload_and_serve(client):
    await _signup_and_login(client, "Avatar User", "avatar@example.com", "AvatarPass1!")

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    up_res = await client.post(
        "/api/profile/upload-avatar",
        files={"file": ("me.png", io.BytesIO(png_bytes), "image/png")},
    )
    assert up_res.status_code == 200
    avatar_url = up_res.json()["avatar_url"]
    assert avatar_url.startswith("/uploads/avatars/")

    get_res = await client.get(avatar_url)
    assert get_res.status_code == 200
    assert get_res.content == png_bytes

    # Path traversal attempt must fail
    bad_res = await client.get("/uploads/avatars/..%2F..%2F.env")
    assert bad_res.status_code in (400, 404)

    # Clean up test avatar file
    from app.services.storage_service import StorageService
    await StorageService.delete_file("avatars", avatar_url.split("/")[-1])


async def test_supabase_storage_backend_mocked(monkeypatch):
    from app.services import storage_service

    monkeypatch.setattr(storage_service, "STORAGE_BACKEND", "supabase")
    monkeypatch.setattr(storage_service, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(storage_service, "SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
    monkeypatch.setattr(storage_service, "SUPABASE_STORAGE_BUCKET", "sems-storage")

    mock_resp_ok = MagicMock(status_code=200, content=b"hello-pdf", headers={"content-type": "application/pdf"}, text="ok")
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.post.return_value = mock_resp_ok
    mock_client.get.return_value = mock_resp_ok
    mock_client.delete.return_value = mock_resp_ok

    with patch("app.services.storage_service.httpx.AsyncClient", return_value=mock_client):
        stored = await storage_service.StorageService.upload_bytes("resources", "1_123_doc.pdf", b"hello-pdf", "application/pdf")
        assert stored == "1_123_doc.pdf"
        data, ctype = await storage_service.StorageService.download_bytes("resources", "1_123_doc.pdf")
        assert data == b"hello-pdf"
        assert ctype == "application/pdf"
        await storage_service.StorageService.delete_file("resources", "1_123_doc.pdf")


async def test_health_and_deployment_artifacts(client):
    res = await client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["database_connected"] is True
    assert body["schema_ready"] is True
    assert body["status"] in ("healthy", "degraded")

    root = Path(__file__).resolve().parent.parent

    # Verify vercel.json is valid and targets app/main.py
    vercel_cfg = json.loads((root / "vercel.json").read_text(encoding="utf-8"))
    assert vercel_cfg["functions"]["app/main.py"]["maxDuration"] >= 30

    # Verify pyproject.toml declares fastapi in [project] dependencies
    pyproject_text = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert "[project]" in pyproject_text
    assert "fastapi" in pyproject_text

    # Verify frontend pages contain no hardcoded localhost or 127.0.0.1 URLs
    for html_file in (root / "frontend" / "pages").glob("*.html"):
        text = html_file.read_text(encoding="utf-8")
        assert "127.0.0.1:8000" not in text, f"Found 127.0.0.1:8000 in {html_file.name}"
        assert "localhost:8000" not in text, f"Found localhost:8000 in {html_file.name}"


def test_postgres_url_normalization():
    async_url, connect_args, is_sqlite = _normalize_async_database_url(
        "postgresql://user:pass@ep-cool.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require&pgbouncer=true"
    )
    assert not is_sqlite
    assert async_url.startswith("postgresql+asyncpg://")
    assert "sslmode=" not in async_url
    assert "channel_binding=" not in async_url
    assert "pgbouncer=" not in async_url
    assert connect_args["ssl"] == "require"
    assert connect_args["statement_cache_size"] == 0

    sync_url = get_sync_database_url("postgres://user:pass@host:5432/db?sslmode=require&pgbouncer=true")
    assert sync_url.startswith("postgresql+psycopg2://")
    assert "pgbouncer=" not in sync_url


async def test_avatar_unauthorized_access_blocked(db):
    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client_a, \
                   AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client_b, \
                   AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as anon_client:

            await _signup_and_login(client_a, "Avatar Owner", "av_owner@example.com", "Pass123!")
            await _signup_and_login(client_b, "Avatar Intruder", "av_other@example.com", "Pass123!")

            png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
            up_res = await client_a.post(
                "/api/profile/upload-avatar",
                files={"file": ("owner.png", io.BytesIO(png_bytes), "image/png")},
            )
            assert up_res.status_code == 200
            avatar_url = up_res.json()["avatar_url"]

            # Owner can access
            assert (await client_a.get(avatar_url)).status_code == 200
            # Unauthenticated request is blocked
            assert (await anon_client.get(avatar_url)).status_code == 401
            # Another user is blocked
            assert (await client_b.get(avatar_url)).status_code == 403
    finally:
        app.dependency_overrides.clear()


async def test_empty_resource_rejected_and_subject_delete_cleans_file(client):
    await _signup_and_login(client, "Cleanup User", "cleanup@example.com", "CleanPass1!")
    sub = (await client.post("/api/subjects/create", json={"name": "Algorithms", "difficulty": "Hard"})).json()

    # Empty file rejected
    empty_res = await client.post(
        "/api/resources/upload",
        data={"title": "Empty File", "subject_id": sub["id"]},
        files={"file": ("empty.pdf", io.BytesIO(b""), "application/pdf")},
    )
    assert empty_res.status_code == 400

    # Valid upload then delete parent subject -> stored file must also be removed
    up_res = await client.post(
        "/api/resources/upload",
        data={"title": "Algo Notes", "subject_id": sub["id"]},
        files={"file": ("algo.pdf", io.BytesIO(b"%PDF-1.4 algo"), "application/pdf")},
    )
    assert up_res.status_code == 200

    from app.services import storage_service
    resources_dir = storage_service.LOCAL_STORAGE_ROOT / "resources"
    assert len(list(resources_dir.glob("*_algo.pdf"))) == 1

    del_sub = await client.delete(f"/api/subjects/{sub['id']}")
    assert del_sub.status_code == 200
    assert len(list(resources_dir.glob("*_algo.pdf"))) == 0


async def test_ai_scheduler_fallback_on_429_and_unmatched_subjects(client, monkeypatch):
    await _signup_and_login(client, "Sched Fallback", "sched_fb@example.com", "SchedPass1!")
    await client.post("/api/subjects/create", json={"name": "Operating Systems", "difficulty": "Hard"})

    # 1. Provider 429 rate-limit fallback produces deterministic schedule
    async def mock_429(*args, **kwargs):
        raise RuntimeError("LLM provider rate limit exceeded (429).")

    monkeypatch.setattr("app.services.llm_service.LLM_API_KEY", "test-key")
    monkeypatch.setattr("app.services.llm_service.call_llm_api", mock_429)

    res_429 = await client.post("/api/schedule/generate-ai", json={"daily_quota": 4, "force_refresh": True})
    assert res_429.status_code == 200
    assert res_429.json()["is_ai"] is False
    assert res_429.json()["events_count"] > 0

    # 2. Unmatched subject names from LLM do not wipe schedule to 0; fallback runs
    unmatched_payload = {
        "schedule": [
            {
                "day": "Monday",
                "subject": "Completely Unrelated Subject",
                "hours": 2,
                "start_time": "09:00",
                "end_time": "11:00",
                "session_type": "Deep Focus",
                "reason": "Test",
            }
        ],
        "detailed_analysis": {
            "focus_title": "Test",
            "focus_description": "Test",
            "focus_blocks": [],
            "phases": [],
            "pro_tips": [],
            "subject_allocation_reasons": {},
            "time_slot_reasons": "",
            "milestone_reasons": "",
            "preference_reasons": "",
        },
        "quality_scoring": {"balance_score": 80, "burnout_risk": 20, "exam_readiness_score": 80},
    }
    monkeypatch.setattr("app.routes.schedule_routes.generate_ai_schedule", AsyncMock(return_value=unmatched_payload))
    res_unmatched = await client.post("/api/schedule/generate-ai", json={"daily_quota": 4, "force_refresh": True})
    assert res_unmatched.status_code == 200
    assert res_unmatched.json()["is_ai"] is False
    assert res_unmatched.json()["events_count"] > 0


async def test_csrf_middleware_enforces_token_when_active():
    from starlette_csrf import CSRFMiddleware
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    mini_app = FastAPI()

    @mini_app.get("/ping")
    async def ping():
        return JSONResponse({"ok": True})

    @mini_app.post("/mutate")
    async def mutate():
        return JSONResponse({"mutated": True})

    mini_app.add_middleware(
        CSRFMiddleware,
        secret="test-secret-key-for-pytest-only-32chars",
        cookie_name="csrftoken",
        header_name="X-CSRFToken",
    )

    async with AsyncClient(transport=ASGITransport(app=mini_app), base_url="http://test") as csrf_client:
        get_res = await csrf_client.get("/ping")
        assert get_res.status_code == 200
        csrf_token = csrf_client.cookies.get("csrftoken")
        assert csrf_token

        # Missing header -> 403
        blocked = await csrf_client.post("/mutate")
        assert blocked.status_code == 403

        # Matching X-CSRFToken header -> 200
        allowed = await csrf_client.post("/mutate", headers={"X-CSRFToken": csrf_token})
        assert allowed.status_code == 200

