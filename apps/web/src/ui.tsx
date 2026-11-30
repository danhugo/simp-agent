import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { IconCheck, IconChevron, IconCopy } from "./icons";

export function Badge({ state }: { state: string }) {
  return <span className={`badge ${state}`}>{state.replace("_", " ")}</span>;
}

/** Model picker: a themed popover listbox instead of the native <select> (whose menu follows the OS look). */
export function ModelPicker({ value, options, labels, onChange, effort: withEffort = false }: {
  value: string; options: string[]; labels: Record<string, string>; onChange: (v: string) => void;
  /** also hold the thinking switch (under the models); the button names a non-quick level */
  effort?: boolean;
}) {
  const [effort] = useEffort();
  const [open, setOpen] = useState(false);
  const [up, setUp] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const label = (p: string) => labels[p] ?? p;
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", away);
    (box.current?.querySelector('[aria-selected="true"]') as HTMLElement | null)?.focus();
    return () => document.removeEventListener("mousedown", away);
  }, [open]);
  // no room below the button (e.g. Persona's draw box) → open upward, before the first paint
  useLayoutEffect(() => {
    if (!open) return setUp(false);
    const b = btn.current!.getBoundingClientRect(), h = box.current!.querySelector<HTMLElement>(".model-menu")!.offsetHeight + 6;
    setUp(b.bottom + h > innerHeight && b.top > innerHeight - b.bottom);
  }, [open]);
  const pick = (p: string) => { onChange(p); setOpen(false); btn.current?.focus(); };
  const keys = (e: React.KeyboardEvent) => {
    const items = [...(box.current?.querySelectorAll<HTMLElement>("[role=option]") ?? [])];
    const i = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === "Escape") { e.preventDefault(); setOpen(false); btn.current?.focus(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
  };
  return (
    <div className="model-pick" ref={box} onKeyDown={keys}>
      <button ref={btn} type="button" className="model-btn" aria-haspopup="listbox" aria-expanded={open} aria-label={`Model: ${label(value)}`}
        onClick={() => setOpen(!open)}>
        {options.length > 0 && <span>{label(value)}</span>}
        {withEffort && <span className="effort-tag">{EFFORT_LABEL[effort]}</span>}
        <IconChevron size={14} className="chev" />
      </button>
      {open && (
        <div className={up ? "model-menu up" : "model-menu"}>
        {options.length > 0 && <ul role="listbox" aria-label="Model">
          {options.map((p) => (
            <li key={p} role="option" aria-selected={p === value} tabIndex={-1}
              onClick={() => pick(p)} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(p); } }}>
              <span>{label(p)}</span>{p === value && <IconCheck size={16} />}
            </li>
          ))}
        </ul>}
        {withEffort && <EffortSwitch />}
        </div>
      )}
    </div>
  );
}

/** A chat's name: its title, or "New chat 16/11 14:05" until the title arrives. */
export const chatName = (s: { title: string; created?: number }) =>
  s.title || `New chat ${s.created ? new Date(s.created * 1000).toLocaleString([], { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : ""}`.trim();

/** The new-chat headline, in Simp's voice, by time of day. */
export function greeting(h = new Date().getHours()) {
  if (h < 5) return "Still up? What's next?";
  if (h < 12) return "Morning! What are we making?";
  if (h < 18) return "Afternoon! What's on your mind?";
  return "Evening! What should we work on?";
}

function useCopy(): [boolean, (t: string) => void] {
  const [done, setDone] = useState(false);
  const timer = useRef<number>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = (t: string) => navigator.clipboard?.writeText(t).then(() => {
    setDone(true);
    clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setDone(false), 1500);
  }, () => {});
  return [done, copy];
}

export function CopyButton({ text, label = "Copy", className = "icon-btn" }: { text: () => string; label?: string; className?: string }) {
  const [done, copy] = useCopy();
  return (
    <button type="button" className={className} aria-label={done ? "Copied" : label} title={done ? "Copied" : label}
      onClick={() => copy(text())}>
      {done ? <IconCheck size={16} /> : <IconCopy size={16} />}
    </button>
  );
}

/** An answer's ```images block: one "search query | caption" a line. The server finds the pictures (so the model
 * never picks an image URL); a line still being typed waits until it has stayed the same for a moment. */
export function ImageStrip({ text }: { text: string }) {
  const items = text.split("\n").map((l) => l.split("|").map((x) => x.trim())).filter(([q]) => q)
    .map(([q, cap, sub, href]) => ({ q, cap: cap || q, sub, href: /^https?:\/\//i.test(href || "") ? href : undefined }));
  // the layout follows the lines: 1 = a wide hero picture, 2 = two large cards, 3+ each with a note = a list
  // (thumbnail beside a title and its text), 3+ without = a grid
  const layout = items.length === 1 ? "hero" : items.length === 2 ? "pair" : items.every((it) => it.sub) ? "list" : "grid";
  return <div className={`image-strip ${layout}`}>{items.map((it, i) => <ImageCard key={i} {...it} keep={layout === "list"} w={WIDTH[layout]} />)}</div>;
}

export type Pic = { [k: string]: string };  // { src, page } (protocol.gen types it loosely)
/** The pictures of the answer being shown: query -> found pictures, saved with the answer. undefined while it is still
 * being written (the server looks them up once it is done), so the cards wait as placeholders. */
export const PicsCtx = createContext<Record<string, Pic[]> | undefined>(undefined);

// px wide the server shrinks a card's picture to (about twice its shown size, for sharp screens)
const WIDTH: Record<string, number> = { hero: 1400, pair: 800, grid: 480, list: 400 };

function ImageCard({ q, cap, sub, href, keep, w }: { q: string; cap: string; sub?: string; href?: string; keep: boolean; w: number }) {
  const all = useContext(PicsCtx);
  const found = all ? all[q.split(/\s+/).filter(Boolean).join(" ").slice(0, 200)] ?? [] : null;
  const [n, setN] = useState(0);  // which of the found pictures (the next one when one fails to load)
  const [big, setBig] = useState(false);
  if (found && n >= found.length && !keep) return null;  // nothing found or none loads: leave it out (a list keeps its text)
  const pic = found && n < found.length ? found[n] : undefined;
  return (
    <figure className="image-card">
      {pic ? <img src={`${pic.src}&w=${w}`} alt={cap} loading="lazy" onError={() => setN(n + 1)} onClick={() => setBig(true)} />
        : <div className={found ? "image-card-ph empty" : "image-card-ph"} />}
      <figcaption>
        {href ? <a href={href} target="_blank" rel="noopener noreferrer">{cap}</a> : cap}
        {sub && <span className="image-card-sub">{sub}</span>}
      </figcaption>
      {big && pic && <ImageView src={pic.src} page={pic.page} cap={cap} onClose={() => setBig(false)} />}
    </figure>
  );
}

/** A picture large, with where it comes from (it is borrowed from that site). Esc or a click outside closes it. */
function ImageView({ src, page, cap, onClose }: { src: string; page: string; cap: string; onClose: () => void }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  let host = page;
  try { host = new URL(page).hostname.replace(/^www\./, ""); } catch { /* shown as is */ }
  return createPortal(
    <div className="pic-view" role="dialog" aria-label={cap} onClick={onClose}>
      <div className="pic-view-box" onClick={(e) => e.stopPropagation()}>
        <img src={src} alt={cap} />
        <div className="pic-view-foot">
          <span className="pic-view-cap">{cap}</span>
          <a href={page} target="_blank" rel="noopener noreferrer">Source: {host} ↗</a>
        </div>
      </div>
    </div>,
    document.body,  // outside the answer, so the card's picture styles do not apply
  );
}

export type Effort = "low" | "medium" | "high";
export function savedEffort(): Effort {
  try { const v = localStorage.getItem("simp.effort"); return v === "medium" || v === "high" ? v : "low"; } catch { return "low"; }
}
// how hard the model thinks on the next run: one value shared by the composer and the model picker, remembered in this browser
let effortNow: Effort = savedEffort();
const effortSubs = new Set<(e: Effort) => void>();
export function useEffort(): [Effort, (e: Effort) => void] {
  const [e, setE] = useState(effortNow);
  useEffect(() => { effortSubs.add(setE); return () => { effortSubs.delete(setE); }; }, []);
  return [e, (v) => { effortNow = v; try { localStorage.setItem("simp.effort", v); } catch { /* private mode */ } effortSubs.forEach((f) => f(v)); }];
}
export const EFFORT_LABEL = { low: "Quick", medium: "Careful", high: "Deep" } as const;
/** The thinking switch shown under the models in the model picker. */
export function EffortSwitch() {
  const [effort, setEffort] = useEffort();
  return (
    <div className="think-box">
      <div className="think-head" id="think-head">Thinking</div>
      <div className="think" role="group" aria-labelledby="think-head">
        {(["low", "medium", "high"] as const).map((v) => (
          <button key={v} type="button" aria-pressed={effort === v} onClick={() => setEffort(v)}>{EFFORT_LABEL[v]}</button>
        ))}
      </div>
    </div>
  );
}

/** "20s", "1m 20s", "1h 2m": compact elapsed time. */
export function fmtDuration(ms: number): string {
  const t = Math.max(0, Math.floor(ms / 1000)), h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), sec = t % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${sec}s` : `${sec}s`;
}

/** Re-render every second while `on`, and return Date.now(). */
export function useNow(on: boolean): number {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!on) return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [on]);
  return Date.now();
}
