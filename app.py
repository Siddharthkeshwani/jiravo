"""Minimal Jiravo foundation: FastAPI, Supabase Postgres, and a static UI."""

import os
from pathlib import Path
from uuid import uuid4
from datetime import date

import psycopg2
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, ConfigDict

from ai import draft_task

ROOT = Path(__file__).resolve().parent
FRONTEND_DIST = ROOT / "dist"
FRONTEND_ASSETS = FRONTEND_DIST / "assets"
LEGACY_STATIC = ROOT / "static"
load_dotenv(ROOT / ".env")

app = FastAPI(title="Jiravo", version="0.1.0")


class DraftRequest(BaseModel):
    problem: str = Field(min_length=1, max_length=4000)

    @field_validator("problem")
    @classmethod
    def problem_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Problem must not be blank")
        return value


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def name_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Project name must not be blank")
        return value.strip()


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)
    priority: str = "Medium"
    issue_date: date | None = None
    due_date: date | None = None
    assignee: str = ""
    assigned_to: str = ""
    subtasks: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Task title must not be blank")
        return value.strip()


class TaskUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=4000)
    priority: str | None = None
    issue_date: date | None = None
    due_date: date | None = None
    assignee: str | None = Field(default=None, max_length=160)
    assigned_to: str | None = Field(default=None, max_length=160)
    subtasks: list[str] | None = Field(default=None, max_length=20)

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Task title must not be blank")
        return value.strip() if value is not None else None


class SubtaskUpdate(BaseModel):
    is_done: bool


STATUSES = ("To Do", "In Progress", "QA", "Released")
PRIORITIES = ("Low", "Medium", "High", "Urgent")


def connect_db():
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise HTTPException(status_code=503, detail="DATABASE_URL is not configured")
    return psycopg2.connect(database_url, connect_timeout=5)


def ensure_schema(conn):
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id UUID PRIMARY KEY,
                name TEXT NOT NULL,
                created_by TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id UUID PRIMARY KEY,
                project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT 'Medium',
                status TEXT NOT NULL DEFAULT 'To Do',
                issue_date DATE,
                due_date DATE,
                assignee TEXT NOT NULL DEFAULT '',
                assigned_to TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS subtasks (
                id UUID PRIMARY KEY,
                task_id UUID NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                is_done BOOLEAN NOT NULL DEFAULT FALSE,
                position INTEGER NOT NULL DEFAULT 0
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tasks_project_id ON tasks(project_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_subtasks_task_id ON subtasks(task_id)")


def fetchall_dict(cur):
    columns = [item[0] for item in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


@app.get("/")
@app.get("/static/index.html", include_in_schema=False)
def index():
    built_index = FRONTEND_DIST / "index.html"
    if not built_index.is_file():
        raise HTTPException(status_code=503, detail="Frontend build is missing; run npm run build")
    return FileResponse(built_index)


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


@app.get("/api/projects")
def list_projects():
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT id, name, created_by, created_at FROM projects ORDER BY created_at, name")
            return fetchall_dict(cur)


@app.post("/api/projects", status_code=201)
def create_project(project: ProjectCreate):
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO projects (id, name) VALUES (%s, %s) RETURNING id, name, created_by, created_at",
                (str(uuid4()), project.name),
            )
            return fetchall_dict(cur)[0]


@app.delete("/api/projects/{project_id}", status_code=204)
def delete_project(project_id: str):
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM projects WHERE id = %s", (project_id,))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Project not found")
    return Response(status_code=204)


@app.get("/api/projects/{project_id}/tasks")
def list_tasks(project_id: str):
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("""
                SELECT t.id, t.project_id, t.title, t.description, t.priority, t.status,
                       t.issue_date, t.due_date, t.assignee, t.assigned_to, t.created_at,
                       COALESCE(json_agg(json_build_object(
                           'id', s.id, 'title', s.title, 'is_done', s.is_done
                       ) ORDER BY s.position) FILTER (WHERE s.id IS NOT NULL), '[]'::json) AS subtasks
                FROM tasks t LEFT JOIN subtasks s ON s.task_id = t.id
                WHERE t.project_id = %s
                GROUP BY t.id ORDER BY t.created_at DESC
            """, (project_id,))
            return fetchall_dict(cur)


@app.post("/api/projects/{project_id}/tasks", status_code=201)
def create_task(project_id: str, task: TaskCreate):
    if task.priority not in PRIORITIES:
        raise HTTPException(status_code=422, detail="Invalid priority")
    with connect_db() as conn:
        ensure_schema(conn)
        task_id = str(uuid4())
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM projects WHERE id = %s", (project_id,))
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="Project not found")
            cur.execute("""
                INSERT INTO tasks (id, project_id, title, description, priority, issue_date,
                                   due_date, assignee, assigned_to)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, project_id, title, description, priority, status, issue_date,
                          due_date, assignee, assigned_to, created_at
            """, (task_id, project_id, task.title.strip(), task.description, task.priority,
                  task.issue_date, task.due_date, task.assignee, task.assigned_to))
            created = fetchall_dict(cur)[0]
            for position, title in enumerate(task.subtasks):
                if title.strip():
                    cur.execute("INSERT INTO subtasks (id, task_id, title, position) VALUES (%s, %s, %s, %s)",
                                (str(uuid4()), task_id, title.strip()[:240], position))
            cur.execute("""
                SELECT id, title, is_done FROM subtasks WHERE task_id = %s ORDER BY position
            """, (task_id,))
            created["subtasks"] = fetchall_dict(cur)
            return created


@app.patch("/api/tasks/{task_id}")
def move_task(task_id: str, update: TaskUpdate):
    changes = update.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="Provide at least one task field")
    if "status" in changes and changes["status"] not in STATUSES:
        raise HTTPException(status_code=422, detail="Invalid task status")
    if "priority" in changes and changes["priority"] not in PRIORITIES:
        raise HTTPException(status_code=422, detail="Invalid task priority")
    if "title" in changes and not changes["title"]:
        raise HTTPException(status_code=422, detail="Task title must not be blank")
    subtask_titles = changes.pop("subtasks", None)
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            if changes:
                assignments = ", ".join(f"{field} = %s" for field in changes)
                cur.execute(
                    f"UPDATE tasks SET {assignments}, updated_at = NOW() WHERE id = %s "
                    "RETURNING id, title, description, priority, status, issue_date, due_date, assignee, assigned_to",
                    (*changes.values(), task_id),
                )
            else:
                cur.execute(
                    "SELECT id, title, description, priority, status, issue_date, due_date, assignee, assigned_to "
                    "FROM tasks WHERE id = %s",
                    (task_id,),
                )
            result = fetchall_dict(cur)
            if not result:
                raise HTTPException(status_code=404, detail="Task not found")
            if subtask_titles is not None:
                cur.execute("DELETE FROM subtasks WHERE task_id = %s", (task_id,))
                for position, title in enumerate(subtask_titles):
                    if title.strip():
                        cur.execute(
                            "INSERT INTO subtasks (id, task_id, title, position) VALUES (%s, %s, %s, %s)",
                            (str(uuid4()), task_id, title.strip()[:240], position),
                        )
            return result[0]


@app.delete("/api/tasks/{task_id}", status_code=204)
def delete_task(task_id: str):
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tasks WHERE id = %s", (task_id,))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Task not found")
    return Response(status_code=204)


@app.patch("/api/subtasks/{subtask_id}")
def update_subtask(subtask_id: str, update: SubtaskUpdate):
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("UPDATE subtasks SET is_done = %s WHERE id = %s RETURNING id, is_done",
                        (update.is_done, subtask_id))
            result = fetchall_dict(cur)
            if not result:
                raise HTTPException(status_code=404, detail="Subtask not found")
            return result[0]


@app.post("/api/ai/draft")
def ai_draft(request: DraftRequest):
    draft, generated, failure_reason = draft_task(request.problem)
    return {
        **draft.model_dump(),
        "generated": generated,
        "fallback": not generated,
        "message": "AI draft ready to review." if generated else failure_reason,
    }


# Keep existing static URLs available while serving Vite's hashed React bundle.
app.mount("/static", StaticFiles(directory=LEGACY_STATIC, check_dir=False), name="static")
app.mount("/assets", StaticFiles(directory=FRONTEND_ASSETS, check_dir=False), name="assets")
