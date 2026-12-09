from fastapi.testclient import TestClient

import app as app_module
from ai import TaskDraft

client = TestClient(app_module.app)


def test_home_and_static_ui_routes():
    home = client.get("/")
    assert home.status_code == 200
    assert "Jiravo" in home.text
    assert client.get("/static/index.html").status_code == 200


def test_health_without_database_configuration(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "not_configured"}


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
        return TaskDraft(title="Original issue", description="", subtasks=[]), False

    monkeypatch.setattr(app_module, "draft_task", fail)
    response = client.post("/api/ai/draft", json={"problem": "Original issue"})
    assert response.status_code == 200
    assert response.json()["fallback"] is True
    assert response.json()["title"] == "Original issue"


def test_ai_draft_rejects_empty_problem():
    response = client.post("/api/ai/draft", json={"problem": " "})
    assert response.status_code == 422
