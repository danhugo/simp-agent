import { useCallback, useEffect, useState } from "react";
import { api, AuthError, type MemoryItem } from "./api";
import { errorText } from "./Chat";
import { IconChevron, IconDownload, IconEdit, IconPlus, IconSearch, IconTrash } from "./icons";
import { Mascot3D } from "./Mascot3D";

type Fields = { name: string; description: string; level: MemoryItem["level"]; content: string };
const PAGE = 50;
export type Kind = "all" | "always" | "important" | "normal";
const KINDS: [Kind, string][] = [["all", "All"], ["always", "Always remembered"], ["important", "Important"], ["normal", "Normal"]];
const kindOf = (l: number): Kind => (l === 5 ? "always" : l === 4 ? "important" : "normal");
/** Search text (name, description, content) AND importance. */
export function matches(items: MemoryItem[], q: string, kind: Kind = "all"): MemoryItem[] {
  const n = q.trim().toLowerCase();
  return items.filter((m) => (kind === "all" || kindOf(m.level) === kind) && (!n || `${m.name} ${m.description} ${m.content}`.toLowerCase().includes(n)));
}
const BLANK: Fields = { name: "", description: "", level: 3, content: "" };

/** Importance in user words: only 4 and 5 get a label; 5 is always in Simp's prompt. */
const IMPORTANCE: Partial<Record<MemoryItem["level"], string>> = { 4: "Important", 5: "Always remembered" };
const norm = (t: string) => t.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
/** The content, unless it only repeats the description. */
export const extra = (m: Pick<MemoryItem, "description" | "content">) => {
  const c = norm(m.content), d = norm(m.description);
  return c && !(d && d.includes(c)) ? m.content : "";
};

/** "today", "yesterday", "5 days ago", "3 weeks ago", "2 months ago" for a "YYYY-MM-DD" day. */
export function daysAgo(day: string, now = new Date()): string {
  const d = Math.round((Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) - Date.parse(day)) / 86400000);
  if (!(d > 0)) return "today";
  if (d === 1) return "yesterday";
  if (d < 14) return `${d} days ago`;
  if (d < 60) return `${Math.floor(d / 7)} weeks ago`;
  if (d < 365) return `${Math.floor(d / 30)} months ago`;
  return `${Math.floor(d / 365)} year${d >= 730 ? "s" : ""} ago`;
}

/** The facts, in the order given: description as title, importance, then (on open) the content. `chats` maps chat id to title for "From chat". */
export function MemoryList({ items, chats, kind = "all", actions, editor }: { items: MemoryItem[]; chats?: Map<string, string>; kind?: Kind;
  actions?: (m: MemoryItem) => React.ReactNode; editor?: (m: MemoryItem) => React.ReactNode }) {
  return (
    <ul className="mem-list">
      {items.map((m) => {
        const more = extra(m), label = IMPORTANCE[m.level];
        const src = [...m.provenance].reverse().find((id) => chats?.has(id));
        return (
          <li key={m.name} className="mem">
            {editor?.(m) ?? <>
              <details>
                <summary title={more ? "Show more" : undefined}>
                  {more ? <IconChevron size={14} className="chev" /> : <span className="chev" />}
                  <span className="mem-title">{m.description || m.content}</span>
                </summary>
                {more && <p className="mem-text">{more}</p>}
              </details>
              <div className="mem-meta muted small">
                {src && <a href={`#${src}`} className="mem-src">From chat: {chats!.get(src) || "Untitled"}</a>}
                <span className="mem-imp">{label && kindOf(m.level) !== kind && <span className={m.level === 5 ? "badge always" : "badge"}
                  title={m.level === 5 ? "Always in Simp's mind, in every chat" : undefined}>{label}</span>}</span>
                <span className="mem-date" title={m.updated}>{daysAgo(m.updated)}</span>
                {actions?.(m)}
              </div></>}
          </li>
        );
      })}
    </ul>
  );
}

const LEVELS: [MemoryItem["level"], string][] = [[3, "Normal"], [4, "Important"], [5, "Always remember"]];

/** Create (just the text) or edit one fact. */
export function MemoryForm({ init, create, onSave, onCancel }: { init: Fields; create: boolean; onSave: (f: Fields) => void; onCancel: () => void }) {
  const [f, setF] = useState(init);
  const set = <K extends keyof Fields>(k: K, v: Fields[K]) => setF((p) => ({ ...p, [k]: v }));
  const levels = init.level < 3 ? [[init.level, "Normal"] as [MemoryItem["level"], string], ...LEVELS.slice(1)] : LEVELS;
  return (
    <form className="mem-form" onSubmit={(e) => { e.preventDefault(); onSave({ ...f, description: f.description.trim(), content: f.content.trim() }); }}
      onKeyDown={(e) => e.key === "Escape" && onCancel()}>
      {!create && <input value={f.description} onChange={(e) => set("description", e.target.value)} maxLength={200} placeholder="One line: what is this about?" aria-label="Title" />}
      <textarea aria-label="Memory text" autoFocus value={f.content} rows={3} maxLength={500} onChange={(e) => set("content", e.target.value)}
        placeholder={create ? "What should Simp remember? e.g. My daughter Sara is allergic to peanuts." : "What Simp should remember…"} />
      <div className="row">
        <select value={f.level} onChange={(e) => set("level", Number(e.target.value) as Fields["level"])} aria-label="Importance">
          {levels.map(([n, t]) => <option key={n} value={n}>{t}</option>)}</select>
        <span className="spacer" />
        <button type="button" className="ghost" onClick={onCancel}>Cancel</button>
        <button className="primary" disabled={!f.content.trim()}>{create ? "Add" : "Save"}</button>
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
  const [kind, setKind] = useState<Kind>("all");
  const [showAll, setShowAll] = useState(false);  // long lists start with the first PAGE rows
  const fail = useCallback((e: unknown) => { onError(e); if (!(e instanceof AuthError)) setError(errorText(e)); }, [onError]);
  const [chats, setChats] = useState(new Map<string, string>());
  const load = useCallback(() => api.memories().then((m) => { setItems(m); setError(""); }, fail), [fail]);
  useEffect(() => { load(); api.sessions().then((s) => setChats(new Map(s.map((x) => [x.id, x.title ?? ""]))), () => {}); }, [load]);

  const add = async (f: Fields) => {
    try { await api.addMemory({ content: f.content, level: f.level }); setAddOpen(false); await load(); } catch (e) { fail(e); }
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
  const searched = matches(items ?? [], q);
  const count = (k: Kind) => (k === "all" ? searched.length : searched.filter((m) => kindOf(m.level) === k).length);
  const found = matches(searched, "", kind);
  const sorted = [...found].sort((a, b) => Number(b.level === 5) - Number(a.level === 5));  // "always remembered" first
  const list = showAll || needle ? sorted : sorted.slice(0, PAGE);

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
          <button className="ghost icon" onClick={() => setConfirmAll(true)} disabled={!items?.length} aria-label="Delete all memory" title="Delete all memory"><IconTrash /></button>
          <button className="primary new-mem" aria-label="New memory" onClick={() => setAddOpen(true)}><IconPlus size={16} />New<span className="only-desktop">&nbsp;memory</span></button>
        </div>
        <p className="muted small mem-about">What Simp remembers about you across chats. It saves notes as you talk; edit or delete anything here.{items?.length ? ` ${found.length} note${found.length === 1 ? "" : "s"}.` : ""}</p>
        {!!items?.length && <div className="tabs" role="tablist" aria-label="Importance">
          {KINDS.filter(([k]) => k === "all" || k === kind || count(k) > 0).map(([k, t]) => (
            <button key={k} role="tab" aria-selected={kind === k} className="tab" onClick={() => setKind(k)}>{t} <span className="tab-count">{count(k)}</span></button>))}
        </div>}
        {confirmAll && <p className="error" role="alert">This erases everything Simp remembers about you and cannot be undone.{" "}
          <button className="ghost del confirm" onClick={removeAll}>Yes, delete all</button>{" "}
          <button className="ghost" onClick={() => setConfirmAll(false)}>Cancel</button></p>}
        {addOpen && <MemoryForm init={BLANK} create onSave={add} onCancel={() => setAddOpen(false)} />}
        {error && <p className="error" role="alert">{error}</p>}
        {items === null ? !error && <p className="muted">Loading…</p> : (
          <section className="mem-panel" aria-label="Memory">
            {items.length === 0 && <div className="mem-empty"><Mascot3D size={40} pixels={48} mood="asking" /><p className="muted">Nothing remembered yet. Tell me something, or let Simp save notes as you chat.</p>
              {!addOpen && <button className="ghost" onClick={() => setAddOpen(true)}>New memory</button>}</div>}
            {items.length > 0 && list.length === 0 && <p className="muted small mem-empty">No notes match{needle ? ` “${q.trim()}”` : ""}{kind !== "all" ? ` in ${KINDS.find(([k]) => k === kind)![1]}` : ""}.</p>}
            <MemoryList items={list} chats={chats} kind={kind} actions={(m) => (
              <>
                <button className="ghost icon edit" aria-label={`Edit memory: ${m.description || m.name}`} title="Edit memory" onClick={() => setEditing(m.name)}><IconEdit size={14} /></button>
                <button className={`ghost del ${confirm === m.name ? "confirm" : "icon"}`} aria-label={`Delete memory: ${m.description || m.name}`}
                  title="Delete memory" onClick={() => remove(m.name)} onBlur={() => setConfirm("")}>
                  {confirm === m.name ? "Delete?" : <IconTrash size={14} />}
                </button>
              </>)}
              editor={(m) => editing === m.name ? <MemoryForm init={m} create={false} onSave={(f) => save(m.name, f)} onCancel={() => setEditing("")} /> : null} />
            {list.length < sorted.length && <button className="ghost small mem-more" onClick={() => setShowAll(true)}>Show all {sorted.length}</button>}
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
