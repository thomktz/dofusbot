import { useEffect, useState, type FormEvent } from "react";

type Todo = { id: string; title: string; notes: string; done: boolean };
type TodoDraft = Pick<Todo, "title" | "notes" | "done">;
const blank: TodoDraft = { title: "", notes: "", done: false };
const endpoint = "/api/todos";

async function loadTodos(url = endpoint, options?: RequestInit): Promise<Todo[]> {
  const response = await fetch(url, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
  }
  return response.json();
}

export function TodoPanel() {
  const [items, setItems] = useState<Todo[] | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState<TodoDraft>(blank);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  function refresh(signal?: AbortSignal) {
    setError("");
    void loadTodos(endpoint, { signal }).then(setItems).catch(reason => {
      if (!signal?.aborted) setError(`Could not load todos. ${reason.message}`);
    });
  }

  useEffect(() => {
    const controller = new AbortController();
    refresh(controller.signal);
    return () => controller.abort();
  }, []);

  async function save(values: TodoDraft, id?: string) {
    setBusy(true);
    setError("");
    try {
      const updated = await loadTodos(id ? `${endpoint}/${encodeURIComponent(id)}` : endpoint, {
        method: id ? "PUT" : "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(values),
      });
      setItems(updated);
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not save the todo.");
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!busy && draft.title.trim() && await save(draft, editing ?? undefined)) {
      setDraft(blank);
      setEditing(null);
    }
  }

  const ordered = items ? [...items.filter(item => !item.done), ...items.filter(item => item.done)] : [];
  return (
    <section className="todo-panel" aria-labelledby="todo-heading">
      <header className="todo-header">
        <h2 id="todo-heading">Todo</h2>
        {items && <span className="dim small">{items.filter(item => !item.done).length} open</span>}
      </header>
      {error && <div className="todo-error" role="alert">{error}{!items && <button className="btn small" onClick={() => refresh()}>Retry</button>}</div>}
      {!items && !error && <p className="dim" role="status">Loading todos…</p>}
      {items && <>
        <form className="todo-form" onSubmit={submit}>
          <label htmlFor="todo-title">{editing ? "Edit todo" : "New todo"}</label>
          <input id="todo-title" value={draft.title} maxLength={200} required
            onChange={event => setDraft({ ...draft, title: event.target.value })} />
          <label htmlFor="todo-notes">Notes</label>
          <textarea id="todo-notes" value={draft.notes} maxLength={4000} rows={2}
            onChange={event => setDraft({ ...draft, notes: event.target.value })} />
          <div className="todo-actions">
            {editing && <button type="button" className="btn" disabled={busy} onClick={() => { setEditing(null); setDraft(blank); }}>Cancel</button>}
            <button type="submit" className="btn accent" disabled={busy || !draft.title.trim()}>{editing ? "Save changes" : "Add todo"}</button>
          </div>
        </form>
        <ul className="todo-list">
          {ordered.map(item => (
            <li className={item.done ? "todo-done" : ""} key={item.id}>
              <input type="checkbox" checked={item.done} disabled={busy || editing === item.id}
                aria-label={`Mark ${item.title} ${item.done ? "open" : "done"}`}
                onChange={event => void save({ ...item, done: event.target.checked }, item.id)} />
              <div><strong>{item.title}</strong>{item.notes && <p>{item.notes}</p>}</div>
              <button className="btn small" disabled={busy} onClick={() => { setEditing(item.id); setDraft(item); }}>Edit</button>
            </li>
          ))}
        </ul>
        {items.length === 0 && <p className="dim">No todos yet.</p>}
      </>}
    </section>
  );
}
