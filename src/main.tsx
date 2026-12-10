import { useEffect, useRef, useState, type DragEvent, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";

type Project = { id: string; name: string; created_by: string; created_at: string };
type Subtask = { id: string; title: string; is_done: boolean };
type Task = {
  id: string;
  project_id: string;
  title: string;
  description: string;
  priority: string;
  status: string;
  issue_date: string | null;
  due_date: string | null;
  assignee: string;
  assigned_to: string;
  subtasks: Subtask[];
};
type Draft = { title: string; description: string; subtasks: string[]; generated: boolean; message: string };
type User = { id: string; email: string; role: "admin" | "member" };
type TaskForm = {
  title: string;
  description: string;
  priority: string;
  issue_date: string;
  due_date: string;
  assignee: string;
  assigned_to: string;
  subtasks: string[];
};

const statuses = ["To Do", "In Progress", "QA", "Released"] as const;
const priorities = ["Low", "Medium", "High", "Urgent"] as const;
const blankTask = (): TaskForm => ({
  title: "", description: "", priority: "Medium", issue_date: new Date().toISOString().slice(0, 10),
  due_date: "", assignee: "", assigned_to: "", subtasks: [""],
});

async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const token = sessionStorage.getItem("jiravo_access_token");
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}), ...options.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: string };
    throw new Error(body.detail || `Request failed (${response.status})`);
  }
  return response.status === 204 ? null as T : response.json() as Promise<T>;
}

function App() {
  const [user, setUser] = useState<User | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [notice, setNotice] = useState("");
  const [noticeIsError, setNoticeIsError] = useState(false);
  const [modalOpen, setModalOpen] = useState(false);
  const [editingTaskId, setEditingTaskId] = useState<string | null>(null);
  const [form, setForm] = useState<TaskForm>(blankTask);
  const [draftMessage, setDraftMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const projectSubmitting = useRef(false);
  const taskSubmitting = useRef(false);
  const taskRequestKey = useRef("");

  useEffect(() => {
    const token = sessionStorage.getItem("jiravo_access_token");
    if (!token) { setAuthChecked(true); return; }
    api<User>("/api/auth/me").then(setUser).catch(() => sessionStorage.removeItem("jiravo_access_token")).finally(() => setAuthChecked(true));
  }, []);

  const currentProject = projects.find((project) => project.id === projectId) ?? null;

  async function loadProjects(preferredId?: string) {
    const list = await api<Project[]>("/api/projects");
    setProjects(list);
    setProjectId((current) => {
      if (preferredId && list.some((project) => project.id === preferredId)) return preferredId;
      if (current && list.some((project) => project.id === current)) return current;
      return list[0]?.id ?? null;
    });
  }

  async function loadTasks(forProjectId = projectId) {
    if (!forProjectId) { setTasks([]); return; }
    setTasks(await api<Task[]>(`/api/projects/${forProjectId}/tasks`));
  }

  useEffect(() => { if (user) loadProjects().catch((error: Error) => reportError(error)); }, [user]);
  useEffect(() => {
    if (!projectId) { setTasks([]); return; }
    let active = true;
    api<Task[]>(`/api/projects/${projectId}/tasks`)
      .then((items) => { if (active) setTasks(items); })
      .catch((error: Error) => { if (active) reportError(error); });
    return () => { active = false; };
  }, [projectId]);

  function reportError(error: Error) {
    setNotice(error.message || "Something went wrong.");
    setNoticeIsError(true);
  }
  function reportMessage(message: string) {
    setNotice(message);
    setNoticeIsError(false);
  }
  function updateForm<K extends keyof TaskForm>(field: K, value: TaskForm[K]) {
    setForm((current) => ({ ...current, [field]: value }));
  }

  async function createProject() {
    if (projectSubmitting.current) return;
    const name = window.prompt("Project name")?.trim();
    if (!name) return;
    projectSubmitting.current = true;
    try {
      const project = await api<Project>("/api/projects", { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: JSON.stringify({ name }) });
      await loadProjects(project.id);
      reportMessage("Project created.");
    } catch (error) { reportError(error as Error); } finally { projectSubmitting.current = false; }
  }

  async function deleteProject() {
    if (!currentProject || !window.confirm(`Delete “${currentProject.name}” and all its tasks?`)) return;
    try {
      await api<null>(`/api/projects/${currentProject.id}`, { method: "DELETE" });
      await loadProjects();
      reportMessage("Project deleted.");
    } catch (error) { reportError(error as Error); }
  }

  function openCreateTask() {
    taskRequestKey.current = crypto.randomUUID();
    setEditingTaskId(null);
    setForm(blankTask());
    setDraftMessage("");
    setModalOpen(true);
  }

  function openEditTask(task: Task) {
    setEditingTaskId(task.id);
    setForm({
      title: task.title,
      description: task.description || "",
      priority: task.priority,
      issue_date: task.issue_date || "",
      due_date: task.due_date || "",
      assignee: task.assignee || "",
      assigned_to: task.assigned_to || "",
      subtasks: task.subtasks.map((subtask) => subtask.title),
    });
    setDraftMessage("");
    setModalOpen(true);
  }

  async function generateDraft() {
    const problem = form.title.trim();
    if (!problem) { setDraftMessage("Enter a problem first."); return; }
    setDraftMessage("Preparing your draft…");
    try {
      const draft = await api<Draft>("/api/ai/draft", { method: "POST", body: JSON.stringify({ problem }) });
      setForm((current) => ({ ...current, title: draft.title, description: draft.description, subtasks: draft.subtasks }));
      setDraftMessage(draft.message);
    } catch (error) {
      setDraftMessage(`AI draft failed: ${(error as Error).message}. You can continue manually.`);
    }
  }

  async function saveTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!projectId || taskSubmitting.current) return;
    taskSubmitting.current = true;
    setSaving(true);
    const payload = {
      ...form,
      title: form.title.trim(),
      description: form.description.trim(),
      assignee: form.assignee.trim(),
      assigned_to: form.assigned_to.trim(),
      issue_date: form.issue_date || null,
      due_date: form.due_date || null,
      subtasks: form.subtasks.map((item) => item.trim()).filter(Boolean),
    };
    try {
      if (editingTaskId) {
        await api<Task>(`/api/tasks/${editingTaskId}`, { method: "PATCH", body: JSON.stringify(payload) });
        reportMessage("Task updated.");
      } else {
        await api<Task>(`/api/projects/${projectId}/tasks`, { method: "POST", headers: { "Idempotency-Key": taskRequestKey.current }, body: JSON.stringify(payload) });
        reportMessage("Task created.");
      }
      setModalOpen(false);
      setEditingTaskId(null);
      await loadTasks();
    } catch (error) {
      setDraftMessage((error as Error).message);
    } finally { taskSubmitting.current = false; setSaving(false); }
  }

  async function signOut() {
    try { await api<null>("/api/auth/signout", { method: "POST" }); } catch { /* Local session is still cleared. */ }
    sessionStorage.removeItem("jiravo_access_token");
    setUser(null); setProjects([]); setProjectId(null); setTasks([]);
  }

  if (!authChecked) return <main className="grid min-h-screen place-items-center text-sm text-slate-500">Checking session…</main>;
  if (!user) return <AuthScreen onAuthenticated={setUser} onMessage={reportMessage} onError={reportError} />;

  async function moveTask(taskId: string, status: string) {
    try {
      await api<Task>(`/api/tasks/${taskId}`, { method: "PATCH", body: JSON.stringify({ status }) });
      await loadTasks();
    } catch (error) { reportError(error as Error); }
  }

  async function deleteTask(task: Task) {
    if (!window.confirm(`Delete “${task.title}”?`)) return;
    try {
      await api<null>(`/api/tasks/${task.id}`, { method: "DELETE" });
      await loadTasks();
      reportMessage("Task deleted.");
    } catch (error) { reportError(error as Error); }
  }

  async function toggleSubtask(taskId: string, subtaskId: string, isDone: boolean) {
    try {
      await api<Subtask>(`/api/subtasks/${subtaskId}`, { method: "PATCH", body: JSON.stringify({ is_done: isDone }) });
      setTasks((current) => current.map((task) => task.id !== taskId ? task : {
        ...task,
        subtasks: task.subtasks.map((subtask) => subtask.id === subtaskId ? { ...subtask, is_done: isDone } : subtask),
      }));
    } catch (error) { reportError(error as Error); }
  }

  function dropOnStatus(event: DragEvent<HTMLDivElement>, status: string) {
    event.preventDefault();
    event.currentTarget.classList.remove("ring-2", "ring-indigo-300");
    const taskId = event.dataTransfer.getData("text/plain");
    if (taskId) void moveTask(taskId, status);
  }

  return (
    <div className="min-h-screen lg:grid lg:grid-cols-[248px_1fr]">
      <aside className="border-b border-slate-200 bg-white p-5 lg:min-h-screen lg:border-b-0 lg:border-r">
        <a href="/" className="flex items-center gap-3 text-lg font-bold tracking-tight"><span className="grid h-9 w-9 place-items-center rounded-xl bg-indigo-600 text-white">J</span>Jiravo</a>
        <div className="mt-10 flex items-center justify-between"><h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Projects</h2><button type="button" onClick={() => void createProject()} aria-label="Create project" className="rounded-lg px-2 py-1 text-xl text-slate-500 hover:bg-slate-100">+</button></div>
        <nav className="mt-3 space-y-1" aria-label="Projects">
          {projects.map((project) => <button key={project.id} type="button" onClick={() => setProjectId(project.id)} className={`w-full rounded-lg px-3 py-2.5 text-left text-sm ${project.id === projectId ? "bg-indigo-50 font-semibold text-indigo-700" : "text-slate-600 hover:bg-slate-50"}`}>{project.name}</button>)}
        </nav>
        <div className="mt-10 rounded-xl border border-slate-200 bg-slate-50 p-4"><p className="text-sm font-semibold">A clear place for work</p><p className="mt-1 text-xs leading-5 text-slate-500">Every project has its own task board.</p></div>
        <div className="mt-6 border-t border-slate-100 pt-5"><p className="truncate text-xs text-slate-500">{user.email} · {user.role}</p><button type="button" onClick={() => void signOut()} className="mt-3 text-xs font-medium text-indigo-700">Sign out</button></div>
      </aside>

      <main className="min-w-0 p-5 sm:p-8">
        <header className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div><p className="text-sm text-slate-500">Projects <span className="mx-1">/</span> {currentProject?.name || "Select a project"}</p><div className="mt-1 flex items-center gap-3"><h1 className="text-2xl font-bold tracking-tight">{currentProject?.name || "Your projects"}</h1>{currentProject && <button type="button" onClick={() => void deleteProject()} className="rounded-md px-2 py-1 text-xs font-medium text-rose-600 hover:bg-rose-50">Delete project</button>}</div><p className="mt-1 text-sm text-slate-500">Create tasks, move work forward, and keep details together.</p></div>
          <button type="button" onClick={openCreateTask} disabled={!currentProject} className="rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50">+ New task</button>
        </header>
        <p role="status" className={`mt-5 min-h-5 text-sm ${noticeIsError ? "text-rose-600" : "text-slate-600"}`}>{notice}</p>
        {!currentProject ? <p className="mt-3 rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center text-sm text-slate-500">Create a project to get started.</p> : (
          <section className="mt-3 grid gap-4 sm:grid-cols-2 xl:grid-cols-4" aria-label="Task board">
            {statuses.map((status) => {
              const columnTasks = tasks.filter((task) => task.status === status);
              return <div key={status} data-status={status} onDragOver={(event) => { event.preventDefault(); event.currentTarget.classList.add("ring-2", "ring-indigo-300"); }} onDragLeave={(event) => event.currentTarget.classList.remove("ring-2", "ring-indigo-300")} onDrop={(event) => dropOnStatus(event, status)} className="min-w-0 rounded-xl border border-slate-200 bg-slate-100/70 p-3">
                <div className="mb-3 flex items-center justify-between px-1"><h2 className="text-sm font-semibold">{status}</h2><span className="rounded-full bg-white px-2 py-0.5 text-xs text-slate-500">{columnTasks.length}</span></div>
                {columnTasks.length === 0 && <p className="rounded-lg border border-dashed border-slate-300 bg-white/60 p-4 text-center text-xs text-slate-400">No tasks yet</p>}
                {columnTasks.map((task) => <TaskCard key={task.id} task={task} onMove={(next) => void moveTask(task.id, next)} onEdit={() => openEditTask(task)} onDelete={() => void deleteTask(task)} onToggleSubtask={(subtaskId, isDone) => void toggleSubtask(task.id, subtaskId, isDone)} />)}
              </div>;
            })}
          </section>
        )}
        <footer className="mt-8 text-center text-xs text-slate-400">Jiravo workspace</footer>
      </main>

      {modalOpen && <div className="fixed inset-0 z-50 grid place-items-center overflow-y-auto bg-slate-900/30 p-4" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setModalOpen(false); }}>
        <section role="dialog" aria-modal="true" aria-labelledby="task-dialog-title" className="my-auto w-full max-w-[650px] rounded-2xl border border-slate-200 bg-white shadow-2xl">
          <form onSubmit={(event) => void saveTask(event)} className="space-y-4 p-6">
            <div className="flex items-start justify-between"><div><h2 id="task-dialog-title" className="text-lg font-bold">{editingTaskId ? "Edit task" : "New task"}</h2><p className="mt-1 text-sm text-slate-500">Add details manually or draft them with AI.</p></div><button type="button" aria-label="Close" onClick={() => setModalOpen(false)} className="rounded-lg px-2 text-xl text-slate-400 hover:bg-slate-100">×</button></div>
            <label className="block text-sm font-medium">Title / problem<div className="mt-1 flex gap-2"><input required maxLength={160} value={form.title} onChange={(event) => updateForm("title", event.target.value)} className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm" placeholder="What needs to be done?"/><button type="button" onClick={() => void generateDraft()} className="shrink-0 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-2 text-sm font-semibold text-indigo-700 hover:bg-indigo-100">AI draft</button></div></label>
            <label className="block text-sm font-medium">Description<textarea rows={3} maxLength={4000} value={form.description} onChange={(event) => updateForm("description", event.target.value)} className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" placeholder="Helpful context..."/></label>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="text-sm font-medium">Priority<select value={form.priority} onChange={(event) => updateForm("priority", event.target.value)} className="mt-1 block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm">{priorities.map((priority) => <option key={priority}>{priority}</option>)}</select></label>
              <label className="text-sm font-medium">Issue date<input type="date" value={form.issue_date} onChange={(event) => updateForm("issue_date", event.target.value)} className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"/></label>
              <label className="text-sm font-medium">Due date<input type="date" value={form.due_date} onChange={(event) => updateForm("due_date", event.target.value)} className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"/></label>
              <label className="text-sm font-medium">Assignee<input maxLength={160} value={form.assignee} onChange={(event) => updateForm("assignee", event.target.value)} className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" placeholder="Name or email"/></label>
              <label className="text-sm font-medium">Assigned by<input maxLength={160} value={form.assigned_to} onChange={(event) => updateForm("assigned_to", event.target.value)} className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" placeholder="Creator / reporter"/></label>
            </div>
            <div><div className="flex items-center justify-between"><p className="text-sm font-medium">Subtasks</p><button type="button" onClick={() => updateForm("subtasks", [...form.subtasks, ""])} className="text-sm font-semibold text-indigo-700">+ Add step</button></div><div className="mt-2 space-y-2">{form.subtasks.map((subtask, index) => <div key={index} className="flex gap-2"><input maxLength={240} value={subtask} onChange={(event) => updateForm("subtasks", form.subtasks.map((item, i) => i === index ? event.target.value : item))} className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm" placeholder="Short actionable step"/><button type="button" aria-label="Remove subtask" onClick={() => updateForm("subtasks", form.subtasks.filter((_, i) => i !== index))} className="rounded-lg px-3 text-slate-400 hover:bg-slate-100">×</button></div>)}</div></div>
            <p role="status" className="min-h-5 text-sm text-slate-500">{draftMessage}</p>
            <div className="flex justify-end gap-2 border-t border-slate-100 pt-4"><button type="button" onClick={() => setModalOpen(false)} className="rounded-lg px-4 py-2 text-sm font-semibold text-slate-600 hover:bg-slate-100">Cancel</button><button type="submit" disabled={saving} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-60">{saving ? "Saving…" : editingTaskId ? "Save changes" : "Create task"}</button></div>
          </form>
        </section>
      </div>}
    </div>
  );
}

function AuthScreen({ onAuthenticated, onMessage, onError }: { onAuthenticated: (user: User) => void; onMessage: (message: string) => void; onError: (error: Error) => void }) {
  const [mode, setMode] = useState<"signin" | "signup">("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current) return;
    submitting.current = true; setBusy(true);
    try {
      const result = await api<{ user: User; access_token: string | null; requires_email_confirmation?: boolean; message?: string }>(`/api/auth/${mode}`, { method: "POST", body: JSON.stringify({ email, password }) });
      if (result.access_token) {
        sessionStorage.setItem("jiravo_access_token", result.access_token);
        onAuthenticated(result.user);
      } else onMessage(result.message || "Check your email to confirm your account, then sign in.");
    } catch (error) { onError(error as Error); }
    finally { submitting.current = false; setBusy(false); }
  }
  return <main className="grid min-h-screen place-items-center bg-slate-50 p-5"><section className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-7 shadow-sm"><a href="/" className="flex items-center gap-3 text-lg font-bold"><span className="grid h-9 w-9 place-items-center rounded-xl bg-indigo-600 text-white">J</span>Jiravo</a><h1 className="mt-7 text-xl font-bold">{mode === "signin" ? "Welcome back" : "Create your account"}</h1><p className="mt-1 text-sm text-slate-500">Sign in with your work email to open your workspace.</p><form onSubmit={(event) => void submit(event)} className="mt-5 space-y-4"><label className="block text-sm font-medium">Email<input type="email" required autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2" /></label><label className="block text-sm font-medium">Password<input type="password" required minLength={8} maxLength={128} autoComplete={mode === "signin" ? "current-password" : "new-password"} value={password} onChange={(event) => setPassword(event.target.value)} className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2" /></label><button disabled={busy} className="w-full rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-60">{busy ? "Please wait…" : mode === "signin" ? "Sign in" : "Sign up"}</button></form><button type="button" onClick={() => setMode(mode === "signin" ? "signup" : "signin")} className="mt-4 text-sm font-medium text-indigo-700">{mode === "signin" ? "New here? Create an account" : "Already have an account? Sign in"}</button></section></main>;
}

type TaskCardProps = {
  task: Task;
  onMove: (status: string) => void;
  onEdit: () => void;
  onDelete: () => void;
  onToggleSubtask: (subtaskId: string, isDone: boolean) => void;
};

function TaskCard({ task, onMove, onEdit, onDelete, onToggleSubtask }: TaskCardProps) {
  const [expanded, setExpanded] = useState(false);
  return <article draggable onDragStart={(event) => { event.dataTransfer.setData("text/plain", task.id); event.dataTransfer.effectAllowed = "move"; }} className="mb-3 cursor-grab rounded-lg border border-slate-200 bg-white p-4 shadow-sm active:cursor-grabbing">
    <div className="flex items-start justify-between gap-2"><h3 className="text-sm font-semibold leading-5">{task.title}</h3><button type="button" aria-expanded={expanded} onClick={() => setExpanded((open) => !open)} className="shrink-0 rounded px-2 text-xs text-slate-500 hover:bg-slate-100">{expanded ? "Hide details" : "Show details"}</button></div>
    {task.description && <p className="mt-2 line-clamp-2 text-xs leading-5 text-slate-500">{task.description}</p>}
    <div className="mt-4 flex flex-wrap items-center justify-between gap-2"><span className="rounded-md bg-indigo-50 px-2 py-1 text-xs font-medium text-indigo-700">{task.priority}</span>{task.due_date && <span className="text-xs text-slate-500">Due {task.due_date}</span>}<select aria-label={`Move ${task.title}`} value={task.status} onChange={(event) => onMove(event.target.value)} className="max-w-32 rounded-md border border-slate-200 bg-white px-2 py-1 text-xs">{statuses.map((status) => <option key={status}>{status}</option>)}</select></div>
    {expanded && <div className="mt-3 border-t border-slate-100 pt-3">
      <p className="text-xs leading-5 text-slate-500">{[task.issue_date && `Issue date: ${task.issue_date}`, task.assignee && `Assignee: ${task.assignee}`, task.assigned_to && `Assigned by: ${task.assigned_to}`].filter(Boolean).join(" · ")}</p>
      {task.subtasks.length > 0 && <div className="mt-2 space-y-2">{task.subtasks.map((subtask) => <label key={subtask.id} className="flex items-start gap-2 text-xs leading-5 text-slate-600"><input type="checkbox" checked={subtask.is_done} onChange={(event) => onToggleSubtask(subtask.id, event.target.checked)} className="mt-1 accent-indigo-600"/><span className={subtask.is_done ? "text-slate-400 line-through" : ""}>{subtask.title}</span></label>)}</div>}
      <div className="mt-3 flex gap-4"><button type="button" onClick={onEdit} className="text-xs font-medium text-indigo-700 hover:text-indigo-900">Edit task</button><button type="button" onClick={onDelete} className="text-xs font-medium text-rose-600 hover:text-rose-800">Delete task</button></div>
    </div>}
  </article>;
}

createRoot(document.getElementById("root")!).render(<App />);
