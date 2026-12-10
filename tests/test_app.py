from pathlib import Path
import re

from fastapi.testclient import TestClient
import pytest

import app as app_module
from api.index import app as vercel_app
from ai import TaskDraft, groq_base_url

client = TestClient(app_module.app)


@pytest.fixture(autouse=True)
def authenticated_test_user():
    app_module.app.dependency_overrides[app_module.get_current_user] = lambda: app_module.AuthUser(
        id="test-user", email="test@example.com", role="admin"
    )
    yield
    app_module.app.dependency_overrides.pop(app_module.get_current_user, None)


def test_vercel_entrypoint_exports_fastapi_app():
    assert vercel_app is app_module.app


def test_home_and_static_ui_routes():
    home = client.get("/")
    assert home.status_code == 200
    assert 'id="root"' in home.text
    assert "/assets/" in home.text
    bundle = re.search(r'src="(/assets/[^\"]+\.js)"', home.text)
    stylesheet = re.search(r'href="(/assets/[^\"]+\.css)"', home.text)
    assert bundle and client.get(bundle.group(1)).status_code == 200
    assert stylesheet and client.get(stylesheet.group(1)).status_code == 200
    legacy_page = client.get("/static/index.html")
    assert legacy_page.status_code == 200
    assert 'id="root"' in legacy_page.text
    frontend = (Path(__file__).resolve().parents[1] / "src" / "main.tsx").read_text(encoding="utf-8")
    assert "onDragStart" in frontend and "onDrop" in frontend
    assert "Edit task" in frontend


def test_health_without_database_configuration(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(app_module, "check_ai_health", lambda: "not_configured")
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "degraded", "database": "not_configured", "ai": "not_configured"}


def test_api_requires_auth_without_session():
    app_module.app.dependency_overrides.pop(app_module.get_current_user, None)
    try:
        response = client.get("/api/projects")
        assert response.status_code == 401
    finally:
        app_module.app.dependency_overrides[app_module.get_current_user] = lambda: app_module.AuthUser(
            id="test-user", email="test@example.com", role="admin"
        )


def test_ai_route_manual_fallback_when_unconfigured(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    response = client.post("/api/ai/draft", json={"problem": "  Fix   broken sign in  "})
    assert response.status_code == 200
    assert response.json() == {
        "title": "Fix broken sign in",
        "description": "",
        "subtasks": [],
        "generated": False,
        "fallback": True,
        "message": "AI unavailable; manual draft ready to edit.",
    }


def test_ai_route_falls_back_on_provider_error(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_MODEL", "test-model")

    def fail(_problem):
        return TaskDraft(title="Original issue", description="", subtasks=[]), False, "Groq request failed."

    monkeypatch.setattr(app_module, "draft_task", fail)
    response = client.post("/api/ai/draft", json={"problem": "Original issue"})
    assert response.status_code == 200
    assert response.json()["fallback"] is True
    assert response.json()["title"] == "Original issue"


def test_ai_masks_common_pii_before_groq(monkeypatch):
    from ai import mask_pii
    sample = "Contact jane.doe@example.com at 415-555-0198 or SSN 123-45-6789"
    masked = mask_pii(sample)
    assert "jane.doe@example.com" not in masked
    assert "415-555-0198" not in masked
    assert "123-45-6789" not in masked
    assert "[EMAIL]" in masked and "[PHONE]" in masked and "[SSN]" in masked


def test_ai_draft_rejects_empty_problem():
    response = client.post("/api/ai/draft", json={"problem": " "})
    assert response.status_code == 422


def test_groq_base_url_removes_sdk_endpoint_suffix(monkeypatch):
    monkeypatch.setenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1/")
    assert groq_base_url() == "https://api.groq.com"


def test_projects_tasks_status_subtasks_and_isolation():
    first = client.post("/api/projects", json={"name": "Jiravo test project"})
    assert first.status_code == 201
    first_project = first.json()
    second = client.post("/api/projects", json={"name": "Jiravo isolated project"})
    assert second.status_code == 201
    second_project = second.json()
    try:
        request_key = "test-task-create-once"
        created = client.post(f"/api/projects/{first_project['id']}/tasks", headers={"Idempotency-Key": request_key}, json={
            "title": "Wire task creation", "description": "Create and move tasks",
            "priority": "High", "subtasks": ["Add route", "Render board"],
        })
        assert created.status_code == 201
        task = created.json()
        duplicate = client.post(f"/api/projects/{first_project['id']}/tasks", headers={"Idempotency-Key": request_key}, json={
            "title": "Wire task creation", "description": "Create and move tasks",
            "priority": "High", "subtasks": ["Add route", "Render board"],
        })
        assert duplicate.status_code == 201
        assert duplicate.json()["id"] == task["id"]
        assert len(client.get(f"/api/projects/{first_project['id']}/tasks").json()) == 1
        assert len(task["subtasks"]) == 2
        assert client.get(f"/api/projects/{second_project['id']}/tasks").json() == []

        moved = client.patch(f"/api/tasks/{task['id']}", json={"status": "QA"})
        assert moved.status_code == 200
        assert moved.json()["status"] == "QA"
        edited = client.patch(f"/api/tasks/{task['id']}", json={
            "title": "Updated task title", "description": "Updated details",
            "assignee": "developer@example.com", "subtasks": ["Updated first step"],
        })
        assert edited.status_code == 200
        assert edited.json()["title"] == "Updated task title"
        assert edited.json()["status"] == "QA"
        # Editing intentionally replaces the subtask rows, so fetch its new ID.
        current = client.get(f"/api/projects/{first_project['id']}/tasks").json()[0]
        assert current["subtasks"][0]["title"] == "Updated first step"
        toggled = client.patch(f"/api/subtasks/{current['subtasks'][0]['id']}", json={"is_done": True})
        assert toggled.status_code == 200 and toggled.json()["is_done"] is True
        assert client.get(f"/api/projects/{first_project['id']}/tasks").json()[0]["status"] == "QA"
        assert client.delete(f"/api/tasks/{task['id']}").status_code == 204
    finally:
        client.delete(f"/api/projects/{first_project['id']}")
        client.delete(f"/api/projects/{second_project['id']}")
