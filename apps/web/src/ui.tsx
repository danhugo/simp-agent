import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { EFFORT_LABEL, EffortSwitch, useEffort } from "./Chat";
import { IconCheck, IconChevron } from "./icons";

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

