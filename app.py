"""Minimal Jiravo foundation: FastAPI, Supabase Postgres, and a static UI."""

import os
import hashlib
import json
import time
from pathlib import Path
from uuid import uuid4
from datetime import date

import httpx
import psycopg2
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, ConfigDict

from ai import check_ai_health, draft_task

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


class AuthCredentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        value = value.strip().lower()
        if value.count("@") != 1 or "." not in value.rsplit("@", 1)[-1] or any(ch.isspace() for ch in value):
            raise ValueError("Enter a valid email address")
        return value


class AuthUser(BaseModel):
    id: str
    email: str
    role: str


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
        cur.execute("""
            CREATE TABLE IF NOT EXISTS jiravo_user_profiles (
                user_id TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'member')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS jiravo_rate_limits (
                user_key TEXT NOT NULL,
                window_id BIGINT NOT NULL,
                request_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_key, window_id)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS jiravo_idempotency (
                user_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                request_key TEXT NOT NULL,
                response JSONB,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (user_id, operation, request_key)
            )
        """)


def fetchall_dict(cur):
    columns = [item[0] for item in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def _supabase_config() -> tuple[str, str]:
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = (os.getenv("SUPABASE_PUBLISHABLE_KEY") or os.getenv("SUPABASE_ANON_KEY") or "").strip()
    if not url or not key:
        raise HTTPException(status_code=503, detail="Supabase authentication is not configured")
    return url, key


def _supabase_request(method: str, path: str, *, payload: dict | None = None, access_token: str | None = None) -> dict:
    url, key = _supabase_config()
    headers = {"apikey": key, "Content-Type": "application/json"}
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    try:
        response = httpx.request(
            method, f"{url}/auth/v1/{path.lstrip('/')}", headers=headers, json=payload, timeout=8.0
        )
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail="Could not reach Supabase authentication") from exc
    if response.status_code >= 400:
        if response.status_code in (400, 401, 422):
            detail = "Supabase rejected the authentication request"
        else:
            detail = "Supabase authentication request failed"
        raise HTTPException(status_code=response.status_code if response.status_code < 500 else 502, detail=detail)
    if response.status_code == 204 or not response.content:
        return {}
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="Supabase returned an invalid response") from exc


def _check_rate_limit(conn, user_key: str, limit: int = 120) -> None:
    now = int(time.time())
    window_id = now // 60
    try:
        limit = max(1, int(os.getenv("API_RATE_LIMIT_PER_MINUTE", str(limit))))
    except ValueError:
        limit = 120
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO jiravo_rate_limits (user_key, window_id, request_count)
            VALUES (%s, %s, 1)
            ON CONFLICT (user_key, window_id) DO UPDATE
              SET request_count = jiravo_rate_limits.request_count + 1
              WHERE jiravo_rate_limits.request_count < %s
            RETURNING request_count
        """, (user_key, window_id, limit))
        if cur.fetchone() is None:
            raise HTTPException(status_code=429, detail="Rate limit exceeded; retry in the next minute")
        if window_id % 60 == 0:
            cur.execute("DELETE FROM jiravo_rate_limits WHERE window_id < %s", (window_id - 2,))


def _assign_role(conn, user_id: str, email: str) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT role FROM jiravo_user_profiles WHERE user_id = %s", (user_id,))
        existing = cur.fetchone()
        if existing:
            cur.execute("UPDATE jiravo_user_profiles SET email = %s WHERE user_id = %s", (email, user_id))
            return existing[0]
        # Serialize first-user checks so only one concurrent registration becomes admin.
        cur.execute("LOCK TABLE jiravo_user_profiles IN EXCLUSIVE MODE")
        cur.execute("SELECT role FROM jiravo_user_profiles WHERE user_id = %s", (user_id,))
        existing = cur.fetchone()
        if existing:
            cur.execute("UPDATE jiravo_user_profiles SET email = %s WHERE user_id = %s", (email, user_id))
            return existing[0]
        cur.execute("SELECT EXISTS(SELECT 1 FROM jiravo_user_profiles WHERE role = 'admin')")
        role = "member" if cur.fetchone()[0] else "admin"
        cur.execute("INSERT INTO jiravo_user_profiles (user_id, email, role) VALUES (%s, %s, %s)",
                    (user_id, email, role))
        return role


def _email_rate_key(email: str) -> str:
    digest = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()
    return f"auth-email:{digest}"


def _limit_auth_attempt(email: str) -> None:
    with connect_db() as conn:
        ensure_schema(conn)
        _check_rate_limit(conn, _email_rate_key(email), limit=10)


def _profile_for_user(user_id: str, email: str) -> AuthUser:
    with connect_db() as conn:
        ensure_schema(conn)
        role = _assign_role(conn, user_id, email)
        _check_rate_limit(conn, user_id)
    return AuthUser(id=user_id, email=email, role=role)


def get_current_user(request: Request) -> AuthUser:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="Sign in to continue")
    data = _supabase_request("GET", "/user", access_token=token.strip())
    user_id, email = data.get("id"), data.get("email")
    if not user_id or not email:
        raise HTTPException(status_code=401, detail="Invalid Supabase session")
    return _profile_for_user(str(user_id), str(email).lower())


def _idempotent_replay(conn, user_id: str, operation: str, request_key: str | None):
    if not request_key:
        return None
    if len(request_key) > 200:
        raise HTTPException(status_code=400, detail="Idempotency-Key is too long")
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO jiravo_idempotency (user_id, operation, request_key)
            VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING request_key
        """, (user_id, operation, request_key))
        if cur.fetchone():
            return None
        cur.execute("""
            SELECT response FROM jiravo_idempotency
            WHERE user_id = %s AND operation = %s AND request_key = %s
        """, (user_id, operation, request_key))
        row = cur.fetchone()
        if row and row[0] is not None:
            return row[0]
    raise HTTPException(status_code=409, detail="A matching request is still processing")


def _save_idempotent_response(conn, user_id: str, operation: str, request_key: str | None, result: dict) -> None:
    if not request_key:
        return
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE jiravo_idempotency SET response = %s::jsonb
            WHERE user_id = %s AND operation = %s AND request_key = %s
        """, (json.dumps(result, default=str), user_id, operation, request_key))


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
    database_status = "not_configured"
    if not database_url:
        database_status = "not_configured"
    else:
        try:
            with psycopg2.connect(database_url, connect_timeout=3) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
            database_status = "connected"
        except psycopg2.Error:
            database_status = "unavailable"
    ai_status = check_ai_health()
    healthy = database_status == "connected" and ai_status == "connected"
    return {
        "status": "ok" if healthy else "degraded",
        "database": database_status,
        "ai": ai_status,
    }


@app.post("/api/auth/signup", status_code=201)
def auth_signup(credentials: AuthCredentials):
    _limit_auth_attempt(credentials.email)
    try:
        data = _supabase_request("POST", "/signup", payload={"email": credentials.email, "password": credentials.password})
    except HTTPException as exc:
        if exc.status_code in (400, 422):
            raise HTTPException(status_code=exc.status_code, detail="Could not create account; check email and password requirements") from exc
        raise
    session = data.get("session") or data
    user_data = session.get("user") or data.get("user") or data
    user_id = user_data.get("id")
    email = user_data.get("email") or credentials.email
    if not user_id:
        raise HTTPException(status_code=502, detail="Supabase did not return a user")
    user = _profile_for_user(str(user_id), str(email).lower())
    access_token = session.get("access_token")
    return {
        "user": user.model_dump(),
        "access_token": access_token,
        "refresh_token": session.get("refresh_token"),
        "requires_email_confirmation": not bool(access_token),
        "message": "Account created. Check your email to confirm." if not access_token else "Account created.",
    }


@app.post("/api/auth/signin")
def auth_signin(credentials: AuthCredentials):
    _limit_auth_attempt(credentials.email)
    try:
        data = _supabase_request(
            "POST", "/token?grant_type=password", payload={"email": credentials.email, "password": credentials.password}
        )
    except HTTPException as exc:
        if exc.status_code in (400, 401, 422):
            raise HTTPException(status_code=401, detail="Invalid email or password") from exc
        raise
    user_data = data.get("user") or {}
    user_id, email = user_data.get("id"), user_data.get("email") or credentials.email
    if not user_id or not data.get("access_token"):
        raise HTTPException(status_code=401, detail="Supabase did not return an active session")
    user = _profile_for_user(str(user_id), str(email).lower())
    return {"user": user.model_dump(), "access_token": data["access_token"], "refresh_token": data.get("refresh_token")}


@app.get("/api/auth/me")
def auth_me(user: AuthUser = Depends(get_current_user)):
    return user.model_dump()


@app.post("/api/auth/signout", status_code=204)
def auth_signout(request: Request, user: AuthUser = Depends(get_current_user)):
    authorization = request.headers.get("Authorization", "")
    _, _, token = authorization.partition(" ")
    _supabase_request("POST", "/logout", access_token=token.strip())
    return Response(status_code=204)


@app.get("/api/projects")
def list_projects(user: AuthUser = Depends(get_current_user)):
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT id, name, created_by, created_at FROM projects ORDER BY created_at, name")
            return fetchall_dict(cur)


@app.post("/api/projects", status_code=201)
def create_project(
    project: ProjectCreate,
    request_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: AuthUser = Depends(get_current_user),
):
    with connect_db() as conn:
        ensure_schema(conn)
        replay = _idempotent_replay(conn, user.id, "project-create", request_key)
        if replay is not None:
            return replay
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO projects (id, name, created_by) VALUES (%s, %s, %s) RETURNING id, name, created_by, created_at",
                (str(uuid4()), project.name, user.id),
            )
            created = fetchall_dict(cur)[0]
        _save_idempotent_response(conn, user.id, "project-create", request_key, created)
        return created


@app.delete("/api/projects/{project_id}", status_code=204)
def delete_project(project_id: str, user: AuthUser = Depends(get_current_user)):
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM projects WHERE id = %s", (project_id,))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Project not found")
    return Response(status_code=204)


@app.get("/api/projects/{project_id}/tasks")
def list_tasks(project_id: str, user: AuthUser = Depends(get_current_user)):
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
def create_task(
    project_id: str,
    task: TaskCreate,
    request_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: AuthUser = Depends(get_current_user),
):
    if task.priority not in PRIORITIES:
        raise HTTPException(status_code=422, detail="Invalid priority")
    with connect_db() as conn:
        ensure_schema(conn)
        operation = f"task-create:{project_id}"
        replay = _idempotent_replay(conn, user.id, operation, request_key)
        if replay is not None:
            return replay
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
        _save_idempotent_response(conn, user.id, operation, request_key, created)
        return created


@app.patch("/api/tasks/{task_id}")
def move_task(task_id: str, update: TaskUpdate, user: AuthUser = Depends(get_current_user)):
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
def delete_task(task_id: str, user: AuthUser = Depends(get_current_user)):
    with connect_db() as conn:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tasks WHERE id = %s", (task_id,))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Task not found")
    return Response(status_code=204)


@app.patch("/api/subtasks/{subtask_id}")
def update_subtask(subtask_id: str, update: SubtaskUpdate, user: AuthUser = Depends(get_current_user)):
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
def ai_draft(request: DraftRequest, user: AuthUser = Depends(get_current_user)):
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
