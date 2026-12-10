# Jiravo MVP — Product Requirements

**Goal:** Replace Jira’s core project and task workflow with a simple, AI-assisted app any employee can use. **MVP timebox:** 25 minutes; prioritize one usable vertical slice over production completeness.

## Must-have features

- **Projects:** Create and remove projects. Each project opens its own isolated task board; tasks never appear on another project’s board.
- **Board:** Four status columns — To Do, In Progress, QA, Released. Create tasks and move them between statuses (simple status selector or drag-and-drop).
- **Tasks:** Each task is a separate, spaced row/card with title/problem, description, priority, issue date, due date, assignee, and “assigned to”/reporter. Expand/collapse task details. Delete a task.
- **Subtasks:** Add, edit, and delete short subtasks under a parent task; show each as a one- or two-line item with a check/uncheck control.
- **AI draft:** Button beside the title. Given a rough problem, ask Groq to return a concise title, clear description, and logically ordered, actionable subtasks. Let the user review/edit before saving; AI output must not save or overwrite data on its own. If AI is unavailable, task creation still works manually.
- **Usability:** Responsive, low-clutter HTML/Tailwind/JS interface; clear labels, sensible defaults, and confirmation before project/task deletion.

## Data model (Supabase Postgres)

- **projects:** `id` (UUID PK), `name`, `created_by`, `created_at`.
- **tasks:** `id` (UUID PK), `project_id` (FK → projects, cascade delete), `title`, `description`, `priority`, `status`, `issue_date`, `due_date`, `assignee`, `assigned_to` (creator/reporter), `created_at`, `updated_at`.
- **subtasks:** `id` (UUID PK), `task_id` (FK → tasks, cascade delete), `title`, `is_done` (boolean default false), `position` (integer).

Use Supabase-managed Postgres and parameterized SQL via `psycopg2-binary`. Add indexes on `tasks.project_id` and `subtasks.task_id`. For the timeboxed MVP, use a single trusted database connection/server-side access; authentication, roles, and tenant isolation are post-MVP requirements before broad company rollout.

## AI flow

1. User enters a rough problem/title and clicks **AI draft**.
2. FastAPI sends the input to Groq using a server-side API key and requests strict JSON: `{title, description, subtasks: string[]}`. Prompt for a concise summary and small, ordered, actionable steps; never request or include secrets or unrelated employee data.
3. Validate the response shape and cap subtask count/length; return it to the browser for review and editing. User explicitly saves through normal task endpoints. Show a recoverable error and retain the original input if generation fails.

## Stack and delivery constraints

FastAPI backend; HTML + Tailwind + vanilla JavaScript frontend; Supabase Postgres accessed with `psycopg2-binary`; Groq API for drafts; Vercel deployment. Keep a flat `requirements.txt`, one project `.venv`, and no `pyproject.toml`. Store database and Groq credentials in environment variables, never in browser code or source control. Confirm Vercel’s Python/FastAPI deployment configuration during build.

## 3 quick build steps

1. **Foundation (5 min):** Create flat `requirements.txt`, FastAPI app, environment configuration, and Supabase tables/indexes; verify a database connection.
2. **Core workflow (12 min):** Build project list/create/delete and isolated four-column board; implement task CRUD, status updates, expandable details, and checked subtasks.
3. **AI + ship (8 min):** Add Groq draft endpoint and review UI, polish spacing/responsive layout and deletion confirmation, then configure Vercel env vars and deploy a smoke-tested MVP.

**MVP acceptance:** A user can create two projects, see separate boards, create/edit/move/delete a task with checked subtasks, and use AI to draft editable task content without blocking manual entry.  
