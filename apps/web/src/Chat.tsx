import "./chat.css";
import { type ReactNode, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, AuthError, errorText, fitImage, IMAGE_NAME, MAX_REQUEST_BYTES, type ConnStatus, type SkillItem } from "./api";
import { Badge, chatName, CopyButton, fmtDuration, ModelPicker, savedEffort, useEffort, useNow } from "./ui";
import {
  IconArrowDown, IconArrowUp, IconBell, IconCheck, IconChevron, IconClose, IconCompact, IconFile, IconFolder, IconMore, IconPlus, IconRefresh,
  IconStop, IconWand, IconX,
} from "./icons";
import type { ToolCall } from "./protocol.gen";
import { canContinue, type ChatState } from "./state";
import { Mascot3D, type Mood } from "./Mascot3D";
import { IdleSimp } from "./IdleSimp";
import { Md, smoothShown, SmoothMd } from "./Markdown";
import { Approval, parallelBatches, Work, type Step } from "./Tools";

interface Props {
  sid: string;
  created?: number;
  state: ChatState;
  onOlder?: () => void;  // load the next older page of the chat (the top was reached)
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
function pastedImages(e: React.ClipboardEvent): File[] {
  const stamp = new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
  return [...e.clipboardData.files].filter((f) => f.type.startsWith("image/")).map((f, i, all) =>
    new File([f], `pasted-${stamp}${all.length > 1 ? `-${i + 1}` : ""}.${f.type.split("/")[1].replace("jpeg", "jpg").replace(/\+.*/, "")}`, { type: f.type }));
}

export function Chat({ sid, created, state, conn, onError, onToggleFiles, filesOpen = false, onOpenFile, onPreviewFile, notify, onToggleNotify, menuButton, firstPrompt, onOlder }: Props) {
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
  const shown = useRef({ top: 0, height: 0 });  // first item and content height at the last render
  useEffect(() => { stick.current = true; setAway(false); seen.current = 0; }, [sid]);
  useLayoutEffect(() => {
    const el = log.current;
    if (!el) return;
    const n = state.items.length;
    if (n > seen.current && state.items[n - 1]?.kind === "user") stick.current = true;  // the user just sent something
    seen.current = n;
    // an older page came in above: keep what the user is looking at where it was
    const top = state.items[0]?.seq ?? 0;
    if (top !== shown.current.top && shown.current.top && !stick.current) el.scrollTop += el.scrollHeight - shown.current.height;
    if (stick.current && el.scrollHeight !== shown.current.height) el.scrollTop = el.scrollHeight;  // follow only when it grew
    shown.current = { top, height: el.scrollHeight };
  }, [sid, state.items, f.text, f.thinking, state.toolOutputs, state.results, state.pending, steers]);
  const lastTop = useRef(0);
  const onScroll = () => {
    const el = log.current!;
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    const up = el.scrollTop < lastTop.current - 1;  // moved up by the user (our own follow only moves down)
    lastTop.current = el.scrollTop;
    stick.current = near && !up;
    setAway(!near);
    if (el.scrollTop < 2 * el.clientHeight) onOlder?.();  // nearing the top: the next older page
  };
  // the user reaching up lets go at once: thinking updates come many times a second and would pull them back
  const letGo = () => { stick.current = false; };
  const onWheel = (e: React.WheelEvent) => { if (e.deltaY < 0) letGo(); };
  const onKey = (e: React.KeyboardEvent) => { if (["ArrowUp", "PageUp", "Home"].includes(e.key)) letGo(); };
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

  // Tool calls in a row (across the model's steps, until it writes text again) form one group,
  // so 20 page opens are one line ("Searched the web 2 times, opened 18 pages") instead of 20.
  const groupSteps = new Map<number, Step[]>(), absorbed = new Set<number>(), movedThoughts = new Set<number>(), ownerOf = new Map<number, number>();
  const batches = parallelBatches(state.items.flatMap((it) => it.kind === "assistant" ? [it.msg.tool_calls] : []),
    new Set(state.parallelTools));
  let owner: number | null = null;
  for (const it of state.items) {
    if (it.kind !== "assistant") { owner = null; continue; }
    const calls = it.msg.tool_calls.filter((c) => !HIDDEN_TOOL.test(c.name));  // memory: the agent's own notes, not shown
    if (owner !== null && !it.msg.text && !it.msg.error) {
      groupSteps.get(owner)!.push({ lines: state.thoughts[it.msg.msg_id], raw: it.msg.thinking, calls }); absorbed.add(it.seq); ownerOf.set(it.seq, owner);
    } else {
      // it writes text: its thoughts came right after the block above (its tools' results), so they close that block;
      // with no block above, or no text, they open its own block
      const into = it.msg.text && owner !== null ? owner : null;
      if (into !== null) { groupSteps.get(into)!.push({ lines: state.thoughts[it.msg.msg_id], raw: it.msg.thinking, calls: [] }); movedThoughts.add(it.seq); }
      groupSteps.set(it.seq, [it.msg.text ? { raw: "", calls } : { lines: state.thoughts[it.msg.msg_id], raw: it.msg.thinking, calls }]);
      owner = it.msg.tool_calls.length ? it.seq : null;  // hidden (memory) calls still keep the stretch going
    }
  }
  // still working on that stretch: the step thinking right now joins its block (not a loose line under it)
  const liveOwner = busy ? owner : null;
  const thinkingNow = busy && !!f.thinking && !f.text;
  const summarized = Object.keys(state.thoughts).length > 0;
  const drafts = f.drafts ?? [];
  // tool calls still being written: with no text yet they continue the block above; after text, a block of their own
  const draftsInBlock = liveOwner !== null && !f.text && drafts.length > 0;
  const liveInBlock = liveOwner !== null && (!!f.thinking || draftsInBlock);
  if (liveInBlock) groupSteps.get(liveOwner)!.push({ lines: f.msg_id ? state.thoughts[f.msg_id] : undefined, raw: f.thinking, calls: [], live: busy && !f.text, drafts: draftsInBlock ? drafts : [] });  // once it writes text, the block above is done
  // the latest answer gets its actions shown (not only on hover), plus "try again" with the last question
  const lastUserItem = [...state.items].reverse().find((i) => i.kind === "user");
  const lastUser = lastUserItem?.kind === "user" ? lastUserItem.text : "";
  const lastAnswer = [...state.items].reverse().find((i) => i.kind === "assistant")?.seq;

  return (
    <main className="chat">
      <header>
        {menuButton}
        <strong className="title">{chatName({ title: state.title, created })}</strong>
        <Badge state={state.runState} />
        {conn !== "live" && <span className={`conn ${conn}`} role="status">{conn === "reconnecting" ? "reconnecting…" : "connecting…"}</span>}
        {spend?.paused && <span className="pill warn small">Paused</span>}
        <span className="spacer" />
        <MoreMenu actions={actions} />
      </header>
      <div className="chat-body">
        <div className="messages" ref={log} onScroll={onScroll} onWheel={onWheel} onKeyDown={onKey} onTouchMove={letGo} role="log" aria-live="polite" aria-label="Conversation">
          <div className="thread">
            {state.items.map((it) =>
              it.kind === "user" ? <UserMsg key={it.seq} text={it.text} sid={sid} onPreview={onPreviewFile} onError={onError} />
              : it.kind === "notice" ? (it.text === "run aborted" ? null  // shown as "Stopped" under the answer
                : <div key={it.seq} className={`notice ${it.level}`}>{it.text}</div>)
              : absorbed.has(it.seq) ? null  // its tool calls are shown in the group above
              : (
                <div key={it.seq} className="msg assistant">
                  {!movedThoughts.has(it.seq) && (it.msg.text || !groupSteps.get(it.seq)?.some((st) => st.calls.length || st.live || (st.lines?.length && it.msg.tool_calls.length)))
                    && (state.thoughts[it.msg.msg_id]?.length || (it.msg.thinking.trim() && !summarized))
                    && <Work steps={[{ lines: state.thoughts[it.msg.msg_id], raw: it.msg.thinking, calls: [] }]} live={false} summarized={summarized} batches={batches} state={state} send={send} sid={sid} onOpenFile={onOpenFile} onPreviewFile={onPreviewFile} onError={onError} />}
                  {it.msg.text && (smoothShown.has(it.msg.msg_id)  // was being written just now: let the rest out evenly
                    ? <SmoothMd id={it.msg.msg_id} text={it.msg.text} done images={it.msg.images ?? {}} />
                    : <Md text={it.msg.text} images={it.msg.images ?? {}} />)}
                  {it.msg.error && it.msg.error !== "aborted" && <div className="notice error">{it.msg.error}</div>}
                  {groupSteps.get(it.seq)?.some((st) => st.calls.length || st.live || (st.lines?.length && it.msg.tool_calls.length)) &&
                    <Work steps={groupSteps.get(it.seq)!} live={it.seq === liveOwner && !f.text} summarized={summarized} batches={batches} state={state} send={send} sid={sid} onOpenFile={onOpenFile} onPreviewFile={onPreviewFile} onError={onError} />}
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
            {(!!f.text || ((!!f.thinking || drafts.length > 0) && !liveInBlock)) && (
              <div className="msg assistant streaming" aria-live="off" aria-busy="true">
                {!liveInBlock && (f.thinking || (!f.text && drafts.length > 0)) && <Work steps={[{ lines: f.msg_id ? state.thoughts[f.msg_id] : undefined, raw: f.thinking, calls: [], live: busy, drafts: f.text ? [] : drafts }]} live={busy} summarized={summarized} batches={batches} state={state} send={send} sid={sid} onOpenFile={onOpenFile} onPreviewFile={onPreviewFile} onError={onError} />}
                {f.text && <SmoothMd id={f.msg_id ?? "live"} text={f.text} />}
                {f.text && drafts.length > 0 && <Work steps={[{ raw: "", calls: [], live: busy, drafts }]} live={busy} summarized={summarized} batches={batches} state={state} send={send} sid={sid} onOpenFile={onOpenFile} onPreviewFile={onPreviewFile} onError={onError} />}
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

/** Tools the chat never shows: the agent reading and writing its own memory is bookkeeping, not work for the user. */
const HIDDEN_TOOL = /^memory_/;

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
        // one message carries at most MAX_REQUEST_BYTES: each file, and its pictures together (made small first)
        const fitted = await Promise.all(pending.map((f) => fitImage(f.name, f)));
        const pics = fitted.filter((b, i) => IMAGE_NAME.test(pending[i].name)).reduce((n, b) => n + b.size, 0);
        const big = pending.find((_, i) => fitted[i].size > MAX_REQUEST_BYTES);
        if (big || pics > MAX_REQUEST_BYTES) {
          onError?.(new Error(big ? `${big.name} is over ${MAX_REQUEST_BYTES / 1e6} MB` : `Pictures in one message must be under ${MAX_REQUEST_BYTES / 1e6} MB together`));
          setUploading(false); return;
        }
        try { for (const [i, f] of pending.entries()) await api.upload(sid, f.name, fitted[i]); }
        catch (e) { onError?.(e); setUploading(false); return; }  // keep the files and the text: nothing was sent
        setUploading(false);
      }
    }
    const files = `[Attached files in the workspace: ${names.join(", ")}]`;  // so the agent knows
    const note = !names.length ? "" : t ? `\n\n${files}` : files;
    // pictures go with a new prompt for the model to look at (a message sent while busy only names them)
    const images = names.filter((n) => IMAGE_NAME.test(n)).slice(0, 6);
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
