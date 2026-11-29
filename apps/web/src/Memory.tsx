import { useCallback, useEffect, useState } from "react";
import { api, AuthError, type MemoryItem } from "./api";
import { errorText } from "./Chat";
import { IconDownload, IconEdit, IconPlus, IconSearch, IconTrash } from "./icons";
import { Mascot3D } from "./Mascot3D";

type Fields = { name: string; description: string; level: MemoryItem["level"]; content: string };
const BLANK: Fields = { name: "", description: "", level: 3, content: "" };

/** The facts, in the order given: name, level, description, content (opens on click). `editor(m)`, when it returns a form, replaces that item's body; `actions` adds per-item buttons. */
export function MemoryList({ items, actions, editor }: { items: MemoryItem[]; actions?: (m: MemoryItem) => React.ReactNode; editor?: (m: MemoryItem) => React.ReactNode }) {
  return (
    <ul className="mem-list">
      {items.map((m) => (
        <li key={m.name} className="mem">
          {editor?.(m) ?? <>
          <details>
            <summary>
              <span className="mem-title"><strong>{m.name}</strong> <span className="badge" title="How important (1-5)">Level {m.level}</span></span>
              {m.description && <span className="muted small mem-desc">{m.description}</span>}</summary>
            <p className="mem-text">{m.content}</p>
          </details>
          <div className="mem-meta muted small">
            <span className="mem-date">{m.updated}</span>
            {actions?.(m)}
          </div></>}
        </li>
      ))}
    </ul>
  );
}

/** Create (name editable) or edit (name fixed) one fact. */
function MemoryForm({ init, create, onSave, onCancel }: { init: Fields; create: boolean; onSave: (f: Fields) => void; onCancel: () => void }) {
  const [f, setF] = useState(init);
  const set = <K extends keyof Fields>(k: K, v: Fields[K]) => setF((p) => ({ ...p, [k]: v }));
  return (
    <form className="mem-form" onSubmit={(e) => { e.preventDefault(); onSave({ ...f, name: f.name.trim(), content: f.content.trim() }); }}
      onKeyDown={(e) => e.key === "Escape" && onCancel()}>
      {create && <input value={f.name} autoFocus onChange={(e) => set("name", e.target.value)} maxLength={60} pattern="[a-z0-9\-]+" title="a-z, 0-9 and -" placeholder="name, like preferred-tone (a-z, 0-9, -)" aria-label="Name" />}
      <input value={f.description} autoFocus={!create} onChange={(e) => set("description", e.target.value)} maxLength={200} placeholder="One line: what is this about?" aria-label="Description" />
      <label className="small muted mem-level">Level <select value={f.level} onChange={(e) => set("level", Number(e.target.value) as Fields["level"])} aria-label="Level">
        {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}</select></label>
      <textarea aria-label="Memory text" value={f.content} rows={3} maxLength={500} onChange={(e) => set("content", e.target.value)} placeholder="What Simp should remember…" />
      <div className="row">
        <button className="primary" disabled={!f.content.trim() || (create && !f.name.trim())}>{create ? "Add" : "Save"}</button>
        <button type="button" className="ghost" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

/** What the agent remembers: view, edit, delete, export. */
export function Memory({ onError, menuButton }: { onError: (e: unknown) => void; menuButton: React.ReactNode }) {
  const [items, setItems] = useState<MemoryItem[] | null>(null);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState("");  // name being edited
  const [confirm, setConfirm] = useState("");  // name whose delete was clicked once
  const [q, setQ] = useState("");  // search: name, description or content
  const [searching, setSearching] = useState(false);  // the search icon opens the field
  const [addOpen, setAddOpen] = useState(false);  // "New memory" opens the form
  const [confirmAll, setConfirmAll] = useState(false);
  const fail = useCallback((e: unknown) => { onError(e); if (!(e instanceof AuthError)) setError(errorText(e)); }, [onError]);
  const load = useCallback(() => api.memories().then((m) => { setItems(m); setError(""); }, fail), [fail]);
  useEffect(() => { load(); }, [load]);

  const add = async (f: Fields) => {
    try { await api.addMemory(f); setAddOpen(false); await load(); } catch (e) { fail(e); }
  };
  const save = async (name: string, f: Fields) => {
    try { await api.editMemory(name, { description: f.description, level: f.level, content: f.content }); setEditing(""); await load(); } catch (e) { fail(e); }
  };
  const remove = async (name: string) => {
    if (confirm !== name) return setConfirm(name);  // first click asks, second deletes (like session delete)
    setConfirm("");
    try { await api.deleteMemory(name); await load(); } catch (e) { fail(e); }
  };
  const removeAll = async () => {
    try { await api.deleteAllMemory(); setConfirmAll(false); await load(); } catch (e) { fail(e); }
  };
  const exportAll = async () => {
    try {
      const url = URL.createObjectURL(await api.exportMemories());
      Object.assign(document.createElement("a"), { href: url, download: "memories.json" }).click();
      URL.revokeObjectURL(url);
    } catch (e) { fail(e); }
  };
  const needle = q.trim().toLowerCase();
  const list = !items ? [] : needle ? items.filter((m) => `${m.name} ${m.description} ${m.content}`.toLowerCase().includes(needle)) : items;

  return (
    <main className="memory">
      <header className="home-head">{menuButton}</header>
      <div className="memory-body">
        <div className="page-head">
          <h1 className="page-title">Memory</h1>
          <span className="spacer" />
          {searching || q ? (
            <label className="mem-search"><IconSearch size={16} />
              <input type="search" autoFocus value={q} onChange={(e) => setQ(e.target.value)} onBlur={() => !q && setSearching(false)}
                onKeyDown={(e) => e.key === "Escape" && (setQ(""), setSearching(false))} placeholder="Search memory…" aria-label="Search memory" />
            </label>
          ) : (
            <button className="ghost icon" aria-label="Search" title="Search" disabled={!items?.length} onClick={() => setSearching(true)}><IconSearch /></button>
          )}
          <button className="ghost icon" onClick={exportAll} disabled={!items?.length} aria-label="Export" title="Export all as JSON"><IconDownload /></button>
          <button className="primary new-mem" aria-label="New memory" onClick={() => setAddOpen(true)}><IconPlus size={16} />New<span className="only-desktop">&nbsp;memory</span></button>
        </div>
        {addOpen && <MemoryForm init={BLANK} create onSave={add} onCancel={() => setAddOpen(false)} />}
        {error && <p className="error" role="alert">{error}</p>}
        {items === null ? !error && <p className="muted">Loading…</p> : (
          <section aria-label="Memory">
            {items.length === 0 && <div className="mem-empty"><Mascot3D size={40} pixels={48} mood="asking" /><p className="muted">Nothing remembered yet. Tell me something, or let Simp save notes as you chat.</p>
              {!addOpen && <button className="ghost" onClick={() => setAddOpen(true)}>New memory</button>}</div>}
            {needle && items.length > 0 && list.length === 0 && <p className="muted small">No notes match “{q.trim()}”.</p>}
            <MemoryList items={list} actions={(m) => (
              <>
                <button className="ghost icon edit" aria-label={`Edit memory: ${m.name}`} title="Edit memory" onClick={() => setEditing(m.name)}><IconEdit size={14} /></button>
                <button className={`ghost del ${confirm === m.name ? "confirm" : "icon"}`} aria-label={`Delete memory: ${m.name}`}
                  title="Delete memory" onClick={() => remove(m.name)} onBlur={() => setConfirm("")}>
                  {confirm === m.name ? "Delete?" : <IconTrash size={14} />}
                </button>
              </>)}
              editor={(m) => editing === m.name ? <MemoryForm init={m} create={false} onSave={(f) => save(m.name, f)} onCancel={() => setEditing("")} /> : null} />
            {items.length > 0 && (confirmAll ? (
              <p className="error" role="alert">This erases everything Simp remembers about you and cannot be undone.{" "}
                <button className="ghost del confirm" onClick={removeAll}>Yes, delete all</button>{" "}
                <button className="ghost" onClick={() => setConfirmAll(false)}>Cancel</button></p>
            ) : <button className="ghost danger small mem-delall" onClick={() => setConfirmAll(true)}>Delete all memory</button>)}
          </section>
        )}
      </div>
    </main>
  );
}

/** "just now", "5 min ago", "3 hours ago", "yesterday", "4 days ago", then a short date. */
export function ago(t: number, now = Date.now() / 1000): string {
  const s = Math.max(0, now - t), m = s / 60, h = m / 60, d = h / 24;
  if (m < 1) return "just now";
  if (h < 1) return `${Math.floor(m)} min ago`;
  if (d < 1) return `${Math.floor(h)} hour${Math.floor(h) > 1 ? "s" : ""} ago`;
  if (d < 2) return "yesterday";
  if (d < 30) return `${Math.floor(d)} days ago`;
  return new Date(t * 1000).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
}
