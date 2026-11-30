import "./chat.css";
import { createContext, type ReactNode, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, AuthError, errorText, type ConnStatus, type SkillItem } from "./api";
import { Badge, chatName, ModelPicker } from "./ui";
import {
  IconArrowDown, IconArrowUp, IconBell, IconCheck, IconChevron, IconClose, IconCompact, IconCopy, IconFile, IconFolder, IconMore, IconPlus, IconRefresh,
  IconStop, IconWand, IconX,
} from "./icons";
import type { ToolCall } from "./protocol.gen";
import { canContinue, type ChatState } from "./state";
import { Mascot3D, type Mood } from "./Mascot3D";
import { IdleSimp } from "./IdleSimp";
import { Md, smoothShown, SmoothMd } from "./Markdown";
import { Approval, parallelBatches, ToolGroup } from "./Tools";

interface Props {
  sid: string;
  created?: number;
  state: ChatState;
  conn: ConnStatus;
  onError: (e: unknown) => void;
  onToggleFiles: () => void;
  filesOpen?: boolean;
  /** Open the Files panel at this file's folder, with the file highlighted. */
  onOpenFile?: (path: string) => void;
  onPreviewFile?: (path: string) => void;
  notify: boolean;
  onToggleNotify: () => void;
  menuButton?: ReactNode;
  /** The first prompt sent from the home screen: shown at once until the server echoes it. */
  firstPrompt?: string;
}

interface Action { key: string; label: string; icon: ReactNode; title: string; onClick: () => void; pressed?: boolean; disabled?: boolean }

/** a file waiting to be sent: a picture shows itself, anything else its name; x takes it off */
function PendingFile({ file, onRemove, disabled }: { file: File; onRemove: () => void; disabled?: boolean }) {
  const url = useMemo(() => (file.type.startsWith("image/") ? URL.createObjectURL(file) : ""), [file]);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  return (
    <li className={url ? "pic" : ""} title={file.name}>
      {url ? <img src={url} alt={file.name} /> : <><IconFile size={16} /><span>{file.name}</span></>}
      <button type="button" className="ghost icon remove" aria-label={`Remove ${file.name}`} title="Remove" disabled={disabled} onClick={onRemove}><IconX size={12} /></button>
    </li>
  );
}

/** the pictures in a paste, renamed "pasted-<time>.<ext>" so they don't overwrite each other */
export function pastedImages(e: React.ClipboardEvent): File[] {
  const stamp = new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
  return [...e.clipboardData.files].filter((f) => f.type.startsWith("image/")).map((f, i, all) =>
    new File([f], `pasted-${stamp}${all.length > 1 ? `-${i + 1}` : ""}.${f.type.split("/")[1].replace("jpeg", "jpg").replace(/\+.*/, "")}`, { type: f.type }));
}

export function Chat({ sid, created, state, conn, onError, onToggleFiles, filesOpen = false, onOpenFile, onPreviewFile, notify, onToggleNotify, menuButton, firstPrompt }: Props) {
  const busy = state.runState !== "idle" && state.runState !== "error";
  // the mascot's face after a run: a happy hop when it finishes, turned aside when stopped, sad on error
  const [after, setAfter] = useState<Mood>("idle");
  const prevRun = useRef(state.runState);
  useEffect(() => {
    const prev = prevRun.current; prevRun.current = state.runState;
    if (state.runState !== "idle" || prev === "idle" || prev === "error") return setAfter("idle");
    setAfter(prev === "aborting" ? "stopped" : "done");
    const t = setTimeout(() => setAfter("idle"), prev === "aborting" ? 4000 : 2500);
    return () => clearTimeout(t);
  }, [state.runState]);
  const [cmdError, setCmdError] = useState<string>();
  useEffect(() => setCmdError(undefined), [sid]);
  // onError still sees every failure (AuthError logs out); non-auth ones are also shown above the composer.
  const fail = (e: unknown) => { onError(e); if (!(e instanceof AuthError)) setCmdError(errorText(e)); };
  const send = (c: Parameters<typeof api.command>[1]) => api.command(sid, c).then(() => setCmdError(undefined), fail);
  // Steer messages only reach state.items at the next turn boundary, so show them at once as pending bubbles.
  // A pending bubble hides once the server has echoed that text `n` times; leftovers are dropped when the run ends.
  const [steers, setSteers] = useState<{ id: number; text: string; n: number; failed?: boolean }[]>([]);
  const steerId = useRef(0);
  useEffect(() => setSteers([]), [sid]);
  useEffect(() => { if (!busy) setSteers((s) => s.filter((p) => p.failed)); }, [busy]);
  const echoed = (t: string) => state.items.filter((i) => i.kind === "user" && i.text === t).length;
  const pendingSteers = steers.filter((p) => p.failed || echoed(p.text) < p.n);
  const composerSend: Send = (c) => {
    if (c.type !== "steer") return void send(c);
    const id = ++steerId.current;
    setSteers((s) => [...s, { id, text: c.text, n: echoed(c.text) + s.filter((p) => p.text === c.text && !p.failed).length + 1 }]);
    api.command(sid, c).then(() => setCmdError(undefined), (e) => {
      fail(e);
      setSteers((s) => s.map((p) => (p.id === id ? { ...p, failed: true } : p)));
    });
  };
  const { inFlight: f } = state;
  const [spend, setSpend] = useState<Awaited<ReturnType<typeof api.usage>>>();
  useEffect(() => {  // on every run end, and every 30s so an admin pause/resume shows up while idle
    const load = () => api.usage().then(setSpend).catch(() => {});
    if (!busy) load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [busy]);

  // Follow new output only while the user is at (or near) the bottom; otherwise offer a "scroll to bottom" button.
  const log = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const [away, setAway] = useState(false);
  const seen = useRef(0);
  useEffect(() => { stick.current = true; setAway(false); seen.current = 0; }, [sid]);
  useLayoutEffect(() => {
    const el = log.current;
    if (!el) return;
    const n = state.items.length;
    if (n > seen.current && state.items[n - 1]?.kind === "user") stick.current = true;  // the user just sent something
    seen.current = n;
    if (stick.current) el.scrollTop = el.scrollHeight;
  }, [sid, state.items, f.text, f.thinking, state.toolOutputs, state.results, state.pending, steers]);
  const onScroll = () => {
    const el = log.current!;
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    stick.current = near;
    setAway(!near);
  };
  const toBottom = () => {
    const el = log.current!;
    stick.current = true;
    el.scrollTo({ top: el.scrollHeight, behavior: reducedMotion() ? "auto" : "smooth" });
  };

  const pendingShown = state.items.some((i) => i.kind === "assistant" && i.msg.tool_calls.some((c) => c.id === state.pending?.call_id));
  const actions: Action[] = [
    { key: "compact", label: "Compact", icon: <IconCompact size={16} />, disabled: busy,
      title: "Summarize older messages to free context", onClick: () => send({ type: "compact" }) },
    { key: "notify", label: "Notify when hidden", icon: <IconBell size={16} />, pressed: notify,
      title: "Notify me when this tab is hidden", onClick: onToggleNotify },
    { key: "files", label: "Files", icon: <IconFolder size={16} />, title: "Show files", pressed: filesOpen, onClick: onToggleFiles },
  ];

  // One "Thinking" per turn (everything between two user messages), not one per model call:
  // the turn's first assistant message shows all its thoughts, the later ones none.
  const turnOf = new Map<number, number>(), thoughts = new Map<number, string[]>();
  let turn = 0;
  for (const it of state.items) {
    if (it.kind === "user") turn = it.seq;
    else if (it.kind === "assistant") {
      if (!thoughts.has(turn)) { thoughts.set(turn, []); turnOf.set(it.seq, turn); }
      if (it.msg.thinking.trim()) thoughts.get(turn)!.push(it.msg.thinking);
    }
  }
  const liveTurnHasItems = thoughts.has(turn);
  // Tool calls in a row (across the model's steps, until it writes text again) form one group,
  // so 20 page opens are one line ("Searched the web 2 times, opened 18 pages") instead of 20.
  const groupCalls = new Map<number, ToolCall[]>(), absorbed = new Set<number>();
  const batches = parallelBatches(state.items.flatMap((it) => it.kind === "assistant" ? [it.msg.tool_calls] : []),
    new Set(state.parallelTools));
  let owner: number | null = null;
  for (const it of state.items) {
    if (it.kind !== "assistant") { owner = null; continue; }
    const calls = it.msg.tool_calls;
    if (owner !== null && !it.msg.text && !it.msg.error) { groupCalls.get(owner)!.push(...calls); absorbed.add(it.seq); }
    else { groupCalls.set(it.seq, [...calls]); owner = calls.length ? it.seq : null; }
  }
  // the latest answer gets its actions shown (not only on hover), plus "try again" with the last question
  const lastUserItem = [...state.items].reverse().find((i) => i.kind === "user");
  const lastUser = lastUserItem?.kind === "user" ? lastUserItem.text : "";
  const lastAnswer = [...state.items].reverse().find((i) => i.kind === "assistant")?.seq;
  if (f.thinking.trim()) (thoughts.get(turn) ?? (thoughts.set(turn, []), thoughts.get(turn)!)).push(f.thinking);
  const thinkingNow = busy && !!f.thinking && !f.text;
  const thinkMs = useThinkTime(`${sid}:${turn}`, thinkingNow);
  const turnThinking = (t: number, live: boolean) => {
    const all = thoughts.get(t) ?? [];
    return all.length > 0 && <Thinking text={all.join("\n\n")} live={live && thinkingNow} ms={thinkMs(t === turn ? `${sid}:${turn}` : `${sid}:${t}`)} />;
  };

  return (
    <main className="chat">
      <header>
        {menuButton}
        <strong className="title">{chatName({ title: state.title, created })}</strong>
        <Badge state={state.runState} />
        {conn !== "live" && <span className={`conn ${conn}`} role="status">{conn === "reconnecting" ? "reconnecting…" : "connecting…"}</span>}
        {spend?.paused && <span className="pill warn small">Paused</span>}
        {spend && <span className="spend">${spend.today_usd.toFixed(2)} today</span>}
        <span className="spacer" />
        <MoreMenu actions={actions} />
      </header>
      <div className="chat-body">
        <div className="messages" ref={log} onScroll={onScroll} role="log" aria-live="polite" aria-label="Conversation">
          <div className="thread">
            {state.items.map((it) =>
              it.kind === "user" ? <UserMsg key={it.seq} text={it.text} sid={sid} onPreview={onPreviewFile} onError={onError} />
              : it.kind === "notice" ? (it.text === "run aborted" ? null  // shown as "Stopped" under the answer
                : <div key={it.seq} className={`notice ${it.level}`}>{it.text}</div>)
              : absorbed.has(it.seq) ? null  // its tool calls are shown in the group above
              : (
                <div key={it.seq} className="msg assistant">
                  {turnOf.has(it.seq) && turnThinking(turnOf.get(it.seq)!, turnOf.get(it.seq) === turn)}
                  {it.msg.text && (smoothShown.has(it.msg.msg_id)  // was being written just now: let the rest out evenly
                    ? <SmoothMd id={it.msg.msg_id} text={it.msg.text} done images={it.msg.images ?? {}} onFile={onPreviewFile} />
                    : <Md text={it.msg.text} onFile={onPreviewFile} images={it.msg.images ?? {}} />)}
                  {it.msg.error && it.msg.error !== "aborted" && <div className="notice error">{it.msg.error}</div>}
                  {(groupCalls.get(it.seq)?.length ?? 0) > 0 &&
                    <ToolGroup calls={groupCalls.get(it.seq)!} batches={batches} state={state} send={send} sid={sid} onOpenFile={onOpenFile} onPreviewFile={onPreviewFile} onError={onError} />}
                  {/* copy only the answer, not an in-between step that called tools (its button landed under the tool) */}
                  {((it.msg.text && it.msg.tool_calls.length === 0) || it.msg.error === "aborted") && (
                    <div className={`msg-actions ${it.seq === lastAnswer || it.msg.error === "aborted" ? "last" : ""}`}>
                      {/* you pressed Stop: one quiet word where the answer ends, not a red error plus a banner */}
                      {it.msg.error === "aborted" && <span className="stopped">Stopped</span>}
                      {it.msg.text && <CopyButton label="Copy answer" text={() => it.msg.text} />}
                      {it.seq === lastAnswer && !busy && lastUser && (
                        <button type="button" className="icon-btn" aria-label="Try again" title="Ask again"
                          onClick={() => send({ type: "prompt", text: lastUser, images: [], skills: [], effort: savedEffort() })}><IconRefresh size={16} /></button>
                      )}
                    </div>
                  )}
                </div>
              ))}
            {/* aria-live off + aria-busy: don't announce every streamed token; the finished message is announced once */}
            {firstPrompt && !state.items.some((i) => i.kind === "user") && <UserMsg text={firstPrompt} sid={sid} onError={onError} plain />}
            {(f.text || (f.thinking && !liveTurnHasItems)) && (
              <div className="msg assistant streaming" aria-live="off" aria-busy="true">
                {!liveTurnHasItems && turnThinking(turn, true)}
                {f.text && <SmoothMd id={f.msg_id ?? "live"} text={f.text} />}
              </div>
            )}
            {busy || (!!firstPrompt && !state.items.some((i) => i.kind === "user")) ? <RunStatus sid={sid} started={state.runStarted} asking={state.runState === "waiting_approval"} />
              : <div className="msg assistant idle-mascot" aria-hidden><Mascot3D size={32} pixels={48} mood={state.runState === "error" ? "error" : after} /></div>}
            {pendingSteers.map((p) => (
              <div key={`steer-${p.id}`} className={`msg user pending ${p.failed ? "failed" : ""}`}>
                {p.text}<span className="msg-status">{p.failed ? "Not sent" : "Queued"}</span>
              </div>
            ))}
            {state.pending && !pendingShown && <Approval p={state.pending} send={send} />}
            {canContinue(state) && (
              <div className="row"><button className="primary" onClick={() => send({ type: "continue" })}>Continue</button></div>
            )}
          </div>
        </div>
        {away && (
          <button className="to-bottom" aria-label="Scroll to bottom" title="Scroll to bottom" onClick={toBottom}>
            <IconArrowDown size={16} />
          </button>
        )}
      </div>
      {cmdError && <div className="notice error cmd-error" role="alert">{cmdError}</div>}
      <Composer busy={busy} send={composerSend} sid={sid} onError={onError} idle />
    </main>
  );
}

const reducedMotion = () => typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Session actions (Compact, Notify, Files) behind the header's "⋯" button, on every screen size. */
function MoreMenu({ actions }: { actions: Action[] }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const items = () => [...(root.current?.querySelectorAll<HTMLButtonElement>("[role^=menuitem]") ?? [])];
  useEffect(() => {
    if (!open) return;
    items()[0]?.focus();
    const away = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", away);
    return () => document.removeEventListener("pointerdown", away);
  }, [open]);
  const close = () => { setOpen(false); trigger.current?.focus(); };
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") { e.stopPropagation(); close(); return; }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
    e.preventDefault();
    const list = items();
    const i = list.indexOf(document.activeElement as HTMLButtonElement);
    const next = e.key === "Home" ? 0 : e.key === "End" ? list.length - 1
      : (i + (e.key === "ArrowDown" ? 1 : -1) + list.length) % list.length;
    list[next]?.focus();
  };
  return (
    <div className="more" ref={root} onKeyDown={onKey}
      onBlur={(e) => { if (open && !root.current?.contains(e.relatedTarget as Node)) setOpen(false); }}>
      <button ref={trigger} className="hbtn" aria-label="More" title="More" aria-haspopup="menu" aria-expanded={open}
        onClick={() => setOpen(!open)}>
        <IconMore size={16} />
      </button>
      {open && (
        <div className="menu" role="menu" aria-label="Session actions">
          {actions.map((a) => (
            <button key={a.key} role={a.pressed === undefined ? "menuitem" : "menuitemcheckbox"} aria-checked={a.pressed}
              aria-disabled={a.disabled || undefined} title={a.title} tabIndex={-1}
              onClick={() => { if (a.disabled) return; a.onClick(); close(); }}>
              {a.icon}<span>{a.label}</span>
              {a.pressed && <IconCheck size={16} className="check" />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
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
/** "Thinking…" while the model thinks, then "Thought for 4s" (or "Thoughts" when the time isn't known, e.g. after a reload). */
function Thinking({ text, live = false, ms }: { text: string; live?: boolean; ms?: number }) {
  const label = live ? "Thinking…" : ms && ms >= 1000 ? `Thought for ${fmtDuration(ms)}` : "Thoughts";
  return (
    <details className={`thinking ${live ? "live" : ""}`}>
      <summary><IconChevron size={16} className="chev" /><span className="think-label">{label}</span></summary>
      <div>{text}</div>
    </details>
  );
}

// Time spent thinking per turn, measured in this tab (it adds up over the turn's model calls).
const thinkTimes = new Map<string, { ms: number; since?: number }>();
function useThinkTime(key: string, thinking: boolean) {
  const now = useNow(thinking);
  let t = thinkTimes.get(key);
  if (thinking) { if (!t) thinkTimes.set(key, (t = { ms: 0 })); if (t.since === undefined) t.since = now; }
  else if (t?.since !== undefined) { t.ms += now - t.since; t.since = undefined; }
  return (k: string) => { const x = thinkTimes.get(k); return x ? x.ms + (x.since !== undefined ? now - x.since : 0) : undefined; };
}

export type Send = (c: Parameters<typeof api.command>[1]) => void;

const ATTACHED = /\s*\[Attached files in the workspace: ([^\]]+)\]\s*$/;
const isPic = (n: string) => /\.(png|jpe?g|webp|gif)$/i.test(n);

/** A user's message: its text, and the files sent with it as cards (pictures as thumbnails); a click previews. */
function UserMsg({ text, sid, onPreview, onError, plain }: { text: string; sid: string; onPreview?: (p: string) => void; onError: (e: unknown) => void; plain?: boolean }) {
  const m = text.match(ATTACHED), body = m ? text.slice(0, m.index) : text;
  const files = m ? m[1].split(", ").filter(Boolean) : [];
  return (
    <div className="msg user">
      {files.length > 0 && (
        <ul className="sent-files" aria-label="Sent files">
          {files.map((f) => (
            <li key={f}>
              <button type="button" className={`ghost ${isPic(f) ? "pic" : "doc"}`} title={f} aria-label={`Preview ${f}`}
                disabled={!onPreview} onClick={() => onPreview?.(f)}>
                {isPic(f) ? <SentPic path={f} sid={sid} onError={onError} /> : <><IconFile size={16} /><span>{f}</span></>}
              </button>
            </li>
          ))}
        </ul>
      )}
      {body && (plain ? body : <Md text={body} />)}
    </div>
  );
}

/** a sent picture, loaded from the workspace (the files API needs the auth header, so through a blob URL) */
function SentPic({ path, sid, onError }: { path: string; sid: string; onError: (e: unknown) => void }) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    let u = "", live = true;
    api.download(sid, path).then((b) => { u = URL.createObjectURL(b); if (live) setUrl(u); }).catch(() => { /* gone: show the name */ });
    return () => { live = false; if (u) URL.revokeObjectURL(u); };
  }, [sid, path]);
  return url ? <img src={url} alt={path} /> : <span className="sent-pic-wait">{path}</span>;
}

export function Composer({ busy, send, variant, disabled, tools, sid, onError, onQueueFiles, idle = false, prefill }: {
  busy: boolean; send: Send; variant?: "hero"; disabled?: boolean; tools?: ReactNode;
  /** With a session: show the attach button; files go to the workspace root (same as the Files panel). */
  sid?: string; onError?: (e: unknown) => void;
  /** No session yet (home): keep picked files; the caller uploads them once the session exists. */
  onQueueFiles?: (files: File[]) => void;
  /** Let Simp come out and play on the box when the chat sits idle (chat view only). */
  idle?: boolean;
  /** Put this text in the box to edit before sending (a suggestion was picked); n changes on every pick. */
  prefill?: { text: string; n: number };
}) {
  const [text, setText] = useState("");
  useEffect(() => {
    if (!prefill) return;
    setText(prefill.text);
    requestAnimationFrame(() => { const el = area.current; if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); } });
  }, [prefill?.n]);
  // files picked or pasted wait here (removable) and are uploaded when the message is sent
  const [pending, setPending] = useState<File[]>([]);
  const [uploading, setUploading] = useState(false);
  // skills the user picked (menu or "/name "): their instructions go with the next prompt
  const [skills, setSkills] = useState<SkillItem[] | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [menu, setMenu] = useState<boolean | "skills">(false);
  // how hard the model thinks on the next run (remembered in this browser); "low" by default
  const [effort] = useEffort();
  useEffect(() => { api.skills().then((s) => setSkills(s.filter((x) => x.enabled)), () => setSkills([])); }, []);
  const pick = (name: string) => { setPicked((p) => p.includes(name) ? p : [...p, name]); setMenu(false); area.current?.focus(); };
  const label = (name: string) => skills?.find((s) => s.name === name)?.label ?? name;
  const area = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  useEffect(() => { setPending([]); setPicked([]); }, [sid]);
  useLayoutEffect(() => {  // grow with the text; CSS max-height caps it and the rest scrolls
    const el = area.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  }, [text]);
  const empty = !text.trim() && !pending.length;  // files alone can be sent, with no text
  const submit = async () => {
    const t = text.trim();
    if ((!t && !pending.length) || disabled || uploading) return;
    const names = pending.map((f) => f.name);
    if (pending.length) {
      if (!sid) onQueueFiles?.(pending);  // home: the caller uploads them once the session exists
      else {
        setUploading(true);
        try { for (const f of pending) await api.upload(sid, f.name, f); }
        catch (e) { onError?.(e); setUploading(false); return; }  // keep the files and the text: nothing was sent
        setUploading(false);
      }
    }
    const files = `[Attached files in the workspace: ${names.join(", ")}]`;  // so the agent knows
    const note = !names.length ? "" : t ? `\n\n${files}` : files;
    // pictures go with a new prompt for the model to look at (a message sent while busy only names them)
    const images = names.filter((n) => /\.(png|jpe?g|webp|gif)$/i.test(n)).slice(0, 6);
    send(!busy ? { type: "prompt", text: t + note, images, skills: picked, effort } : { type: "steer", text: t + note });
    setText("");
    setPending([]);
    if (!busy) setPicked([]);  // a steer can't carry skills: keep the picks for the next prompt
  };
  const stop = () => send({ type: "abort" });
  const add = (files: FileList | File[] | null) => {
    const list = [...(files ?? [])];  // copy now: clearing the picker below empties its live FileList
    if (list.length) setPending((p) => [...p.filter((x) => !list.some((f) => f.name === x.name)), ...list]);
    if (picker.current) picker.current.value = "";
  };
  const canAttach = !!(sid || onQueueFiles);
  useEffect(() => {  // a click outside the box closes the + menu
    if (!menu) return;
    const off = (e: PointerEvent) => { if (!(e.target as Element).closest?.(".composer-card")) setMenu(false); };
    document.addEventListener("pointerdown", off);
    return () => document.removeEventListener("pointerdown", off);
  }, [menu]);
  const plus = (
    <button type="button" className="round attach" aria-label="Attach files or use a skill" title="Attach files or use a skill"
      aria-expanded={!!menu} disabled={uploading} onClick={() => setMenu((v) => !v)}><IconPlus size={16} /></button>
  );
  return (
    <div className={`composer ${variant ?? ""}`}>
      {idle && <IdleSimp enabled={!busy && !disabled} />}
      <div className="composer-card expanded"
        onClick={(e) => { if (e.target === e.currentTarget) area.current?.focus(); }}>
        {menu && (
          <div className="plus-menu" role="menu" aria-label="Add to the message">
            {menu === "skills" ? <>
              <button type="button" className="menu-back" onClick={() => setMenu(true)}><IconChevron size={14} /> Skills</button>
              {skills?.map((s) => (
                <button key={s.name} type="button" role="menuitem" aria-pressed={picked.includes(s.name)} onClick={() => pick(s.name)}>
                  {s.label} <span className="muted">/{s.name}</span></button>
              ))}
            </> : <>
              {canAttach && <button type="button" role="menuitem" onClick={() => { setMenu(false); picker.current?.click(); }}>
                <IconFile size={16} /> Attach files</button>}
              {skills && skills.length > 0 && <button type="button" role="menuitem" onClick={() => setMenu("skills")}>
                <IconWand size={16} /> Use a skill <IconChevron size={14} className="end" /></button>}
            </>}
          </div>
        )}
        {picked.length > 0 && (
          <ul className="attached chips" aria-label="Used with this message" aria-live="polite">
            {picked.map((n) => (
              <li key={n} className="skill-chip"><IconWand size={12} /> {label(n)}
                <button type="button" aria-label={`Remove skill ${label(n)}`} onClick={() => setPicked((p) => p.filter((x) => x !== n))}><IconClose size={12} /></button>
              </li>
            ))}
          </ul>
        )}
        {pending.length > 0 && (
          <ul className="attached" aria-label="Files to send" aria-live="polite">
            {pending.map((f) => <PendingFile key={f.name} file={f} disabled={uploading} onRemove={() => setPending((p) => p.filter((x) => x !== f))} />)}
            {uploading && <li className="muted">Uploading…</li>}
          </ul>
        )}
        <textarea
          ref={area} value={text} rows={1} autoFocus aria-label="Message" disabled={disabled}
          placeholder={busy ? "Add to what Simp is doing…" : "Message Simp…"}
          onChange={(e) => {  // "/pptx " at the start picks that skill and drops the command from the text
            const v = e.target.value, m = /^\/([\w.-]+)\s/.exec(v);
            const s = m && skills?.find((x) => x.name === m[1].toLowerCase());
            if (s) { pick(s.name); setText(v.slice(m![0].length)); } else setText(v);
          }}
          onPaste={(e) => {  // a pasted picture waits with the attached files (named by time: screenshots are all "image.png")
            const imgs = pastedImages(e);
            if (!imgs.length || !canAttach) return;
            e.preventDefault();
            add(imgs);
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape" && menu) { setMenu(false); return; }
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); }
            if (e.key === "Escape" && busy) stop();
          }}
        />
        {canAttach && <input ref={picker} type="file" multiple hidden onChange={(e) => add(e.target.files)} />}
        <div className="composer-bar">
          {plus}
          <span className="spacer" />
          {tools || <ModelPicker value="" options={[]} labels={{}} onChange={() => {}} effort />}
          {busy && empty ? (
            <button type="button" className="round stop" aria-label="Stop" title="Stop (Esc)" onClick={stop}><IconStop size={16} /></button>
          ) : (
            <button type="button" className="round send" aria-label={busy ? "Steer" : "Send"}
              title={busy ? "Steer" : "Send"} disabled={empty || disabled} onClick={submit}>
              <IconArrowUp size={16} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}


export type Effort = "low" | "medium" | "high";
function savedEffort(): Effort {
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

// Simp's made-up working words: one is picked at random when a run starts and kept for that run.
const SIMP_WORDS = ["Simping", "Mumbling", "Bumbling", "Noodling", "Pondering", "Fiddling", "Tinkering", "Puttering",
  "Whirring", "Scribbling", "Doodling", "Wobbling", "Murmuring", "Rummaging", "Simmering", "Bonking"];
const runStarts = new Map<string, { start: number; word: string }>();  // one random word per run
/** "Simping… 1m 20s" under the conversation for the whole run: counted from when the server started it (so leaving
 * and coming back keeps counting); before the server says, from when the run was first seen here. */
function RunStatus({ sid, asking = false, started }: { sid: string; asking?: boolean; started?: number | null }) {
  const now = useNow(true);
  useEffect(() => () => { runStarts.delete(sid); }, [sid]);
  if (!runStarts.has(sid)) runStarts.set(sid, { start: now, word: SIMP_WORDS[Math.floor(Math.random() * SIMP_WORDS.length)] });
  const { start, word } = runStarts.get(sid)!;
  const ms = now - (started ?? start);
  return (
    <div className="msg assistant typing run-status" role="status" aria-label={`Simp is working, ${fmtDuration(ms)}`}>
      <Mascot3D size={32} pixels={48} working={!asking} mood={asking ? "asking" : "idle"} /><span className="run-word">{asking ? "Waiting for you" : `${word}…`}</span><span className="run-time">{fmtDuration(ms)}</span>
    </div>
  );
}
