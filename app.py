"""Minimal Jiravo foundation: FastAPI, Supabase Postgres, and a static UI."""

import os
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from ai import draft_task

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

app = FastAPI(title="Jiravo", version="0.1.0")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


class DraftRequest(BaseModel):
    problem: str = Field(min_length=1, max_length=4000)

    @field_validator("problem")
    @classmethod
    def problem_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Problem must not be blank")
        return value


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/health")
def health():
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        return {"status": "ok", "database": "not_configured"}
    try:
        with psycopg2.connect(database_url, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return {"status": "ok", "database": "connected"}
    except psycopg2.Error as exc:
        raise HTTPException(status_code=503, detail="Database connection failed") from exc


@app.post("/api/ai/draft")
def ai_draft(request: DraftRequest):
    draft, generated = draft_task(request.problem)
    return {
        **draft.model_dump(),
        "generated": generated,
        "fallback": not generated,
        "message": "AI draft ready to review." if generated else "AI unavailable; manual draft ready to edit.",
    }
