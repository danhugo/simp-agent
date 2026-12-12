import { Fragment, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { IconCheck, IconChevron, IconClose, IconDownload, IconEye, IconFile, IconFolder } from "./icons";
import type { PendingApproval, ToolCall } from "./protocol.gen";
import type { ToolDraft } from "./protocol.gen";
import type { ChatState } from "./state";
import type { Send } from "./Chat";
import { fmtDuration, useNow } from "./ui";
import { AppIcon, SkillIcon } from "./Apps";

/** Tools that write a file; their `path` argument names it (see simp_agent/coding/tools.py). */
const FILE_TOOLS = new Set(["write", "edit"]);

/** The file a tool call wrote, once its result came back without error; otherwise undefined. */
export function writtenFile(call: ToolCall, result?: { is_error: boolean }): string | undefined {
  const path = call.arguments.path;
  // only /work is the user's (the Files panel and preview read it); /tmp etc. live in the sandbox alone: no card
  const outside = typeof path === "string" && path.startsWith("/") && path !== "/work" && !path.startsWith("/work/");
  return FILE_TOOLS.has(call.name) && result && !result.is_error && typeof path === "string" && path && !outside ? path : undefined;
}

/** present_files result (JSON {"files": [{path, name, size}]}) -> the files to show as cards; [] if it is not that. */
export function presentedFiles(content: string): { path: string; name: string; size?: number }[] {
  try {
    const raw = JSON.parse(content)?.files;
    return Array.isArray(raw) ? raw.filter((f) => typeof f?.path === "string" && f.path)
      .map((f) => ({ path: f.path, name: String(f.name || f.path.split("/").pop()), size: typeof f.size === "number" ? f.size : undefined })) : [];
  } catch { return []; }
}

/** What a deliverable is, in words a user knows. */
const KINDS: Record<string, [string, string]> = {  // ext -> [label, the format's own colour (its app's icon)]
  pptx: ["PowerPoint deck", "#c43e1c"], ppt: ["PowerPoint deck", "#c43e1c"], docx: ["Word document", "#185abd"],
  doc: ["Word document", "#185abd"], xlsx: ["Excel sheet", "#107c41"], xls: ["Excel sheet", "#107c41"],
  csv: ["Table", "#107c41"], pdf: ["PDF", "#b30b00"], html: ["Web page", "#5f5f5f"], md: ["Notes", "#5f5f5f"],
  png: ["Image", "#5f5f5f"], jpg: ["Image", "#5f5f5f"], jpeg: ["Image", "#5f5f5f"], webp: ["Image", "#5f5f5f"],
  gif: ["Image", "#5f5f5f"], svg: ["Image", "#5f5f5f"], zip: ["Archive", "#5f5f5f"], mp3: ["Audio", "#5f5f5f"],
  mp4: ["Video", "#5f5f5f"], txt: ["Text", "#5f5f5f"], py: ["Python script", "#5f5f5f"], json: ["Data", "#5f5f5f"],
};
const extOf = (p: string) => (/\.([A-Za-z0-9]+)$/.exec(p)?.[1] ?? "").toLowerCase();
export const kindLabel = (p: string) => KINDS[extOf(p)]?.[0] ?? (extOf(p) ? `${extOf(p).toUpperCase()} file` : "File");
/** A file the agent handed over (present_files): its format and size; the card opens it. */
function Deliverable({ path, size, sid, onOpen, onPreview, onError }: { path: string; size?: number; sid: string; onOpen?: (p: string) => void; onPreview?: (p: string) => void; onError: (e: unknown) => void }) {
  const name = path.split("/").pop() || path, x = extOf(path);
  const colour = KINDS[x]?.[1] ?? "#5f5f5f";
  const meta = fmtSize(size);
  const open = () => (onPreview ? onPreview(path) : downloadFile(sid, path).catch(onError));
  return (
    <div className="deliverable">
      <button type="button" className="deliverable-main" onClick={open} aria-label={`Preview ${name}`}>
        <span className="deliverable-thumb" style={{ "--kind": colour } as React.CSSProperties}>
          <span className="deliverable-ext">{x ? x.toUpperCase().slice(0, 4) : <IconFile size={16} />}</span>
        </span>
        <span className="deliverable-text">
          <span className="deliverable-name" title={`${kindLabel(path)}: ${path}`}>{name}</span>
          <span className="deliverable-meta">{meta}</span>
        </span>
      </button>
      <span className="deliverable-actions">
        {onOpen && <button type="button" className="icon-btn show-in-files" aria-label={`Show ${name} in Files`} title="Show in Files" onClick={() => onOpen(path)}><IconFolder size={16} /></button>}
        <button type="button" className="icon-btn" aria-label={`Download ${name}`} title="Download"
          onClick={() => downloadFile(sid, path).catch(onError)}><IconDownload size={16} /></button>
      </span>
    </div>
  );
}

export async function downloadFile(sid: string, path: string) {
  const url = URL.createObjectURL(await api.download(sid, path));
  Object.assign(document.createElement("a"), { href: url, download: path.split("/").pop() || path }).click();
  URL.revokeObjectURL(url);
}

const fmtSize = (n?: number) => n === undefined ? "" : n < 1024 ? `${n} B` : n < 1048576 ? `${Math.round(n / 1024)} KB` : `${(n / 1048576).toFixed(1)} MB`;

/** A file a tool wrote: small actions at the right end of the tool's own line. */
function FileActions({ path, sid, onOpen, onPreview, onError }: { path: string; sid: string; onOpen?: (p: string) => void; onPreview?: (p: string) => void; onError: (e: unknown) => void }) {
  return (
    <span className="file-actions">
      {onPreview && <button type="button" className="icon-btn" aria-label={`Preview ${path}`} title="Preview" onClick={() => onPreview(path)}><IconEye size={15} /></button>}
      {onOpen && <button type="button" className="icon-btn" aria-label={`Show ${path} in Files`} title="Show in Files" onClick={() => onOpen(path)}><IconFolder size={15} /></button>}
      <button type="button" className="icon-btn" aria-label={`Download ${path}`} title="Download"
        onClick={() => downloadFile(sid, path).catch(onError)}><IconDownload size={15} /></button>
    </span>
  );
}

type ToolProps = { state: ChatState; send: Send; sid: string; onOpenFile?: (p: string) => void; onPreviewFile?: (p: string) => void; onError: (e: unknown) => void };

/** A few calls show as rows; more fold into one summary line. Calls still running or waiting for you stay visible. */
// Tools the agent runs at once when they sit next to each other in one message (AgentTool.parallel=True).
/** call id -> batch number, for runs of 2+ calls of one message that ran at the same time. parallel: the session's
 * read-only tools (from the server's snapshot); the agent runs calls of them that sit next to each other at once. */
export function parallelBatches(messages: ToolCall[][], parallel: Set<string>): Map<string, number> {
  const out = new Map<string, number>();
  let n = 0;
  for (const calls of messages) {
    let run: ToolCall[] = [];
    const flush = () => { if (run.length > 1) { n++; for (const c of run) out.set(c.id, n); } run = []; };
    for (const c of calls) { if (parallel.has(c.name)) run.push(c); else flush(); }
    flush();
  }
  return out;
}

/** Rows; calls that ran at the same time sit together in one box. */
function Rows({ calls, batches, ...p }: ToolProps & { calls: ToolCall[]; batches: Map<string, number> }) {
  const chunks: ToolCall[][] = [];
  for (const c of calls) {
    const last = chunks[chunks.length - 1], b = batches.get(c.id);
    if (last && b !== undefined && batches.get(last[0].id) === b) last.push(c); else chunks.push([c]);
  }
  return <>{chunks.map((ch) => ch.length === 1 ? <Tool key={ch[0].id} call={ch[0]} {...p} />
    : <Parallel key={ch[0].id} calls={ch} {...p} />)}</>;
}

// "2 searches, 3 bash": what ran side by side, by kind
const NOUN: Record<string, [string, string]> = {
  web_search: ["search", "searches"], web_fetch: ["page", "pages"], read: ["read", "reads"], bash: ["bash", "bash"],
  grep: ["grep", "greps"], find: ["find", "finds"], ls: ["ls", "ls"], load_skill: ["skill", "skills"],
};
export function parallelLabel(calls: ToolCall[]): string {
  const n = new Map<string, number>();
  for (const c of calls) n.set(c.name, (n.get(c.name) ?? 0) + 1);
  return [...n].map(([name, k]) => {
    const [one, many] = NOUN[name] ?? [mcpLabel(name)?.split(" · ")[0] ?? name.replace(/_/g, " "), mcpLabel(name)?.split(" · ")[0] ?? name.replace(/_/g, " ")];
    return `${k} ${k === 1 ? one : many}`;
  }).join(", ");
}

/** Calls that ran at the same time: one line ("2 searches, 1 page"), opened to show each. */
function Parallel({ calls, ...p }: ToolProps & { calls: ToolCall[] }) {
  const running = calls.some((c) => !p.state.results[c.id]);
  const failed = calls.filter((c) => p.state.results[c.id]?.is_error).length;
  const waiting = calls.some((c) => p.state.pending?.call_id === c.id);
  const status = running ? "running" : failed ? "error" : "done";
  return (
    <details className={`tool tool-group ${status}`} open={waiting || undefined}>
      <summary>
        <span className={`tstat ${status}`} role="img" aria-label={status === "running" ? "running" : failed ? `${failed} failed` : "done"}>
          {status === "error" ? <IconClose size={14} strokeWidth={2.5} /> : null}
        </span>
        <span className="tool-label">{parallelLabel(calls)}{failed ? `, ${failed} failed` : ""}</span>
        <IconChevron size={16} className="chev" />
      </summary>
      <div className="tool-group-body">{calls.map((c) => <Tool key={c.id} call={c} {...p} />)}</div>
    </details>
  );
}

export function ToolGroup({ calls: all, batches, ...p }: ToolProps & { calls: ToolCall[]; batches: Map<string, number> }) {
  // link cards are part of the answer: never folded into the summary line
  const shown = (c: ToolCall) => c.name === "show_cards" || c.name === "present_files";
  const cards = all.filter(shown), calls = all.filter((c) => !shown(c));
  const cardEls = cards.map((c) => <Tool key={c.id} call={c} {...p} />);
  if (!calls.length) return <>{cardEls}</>;
  const finished = calls.filter((c) => p.state.results[c.id]);
  const active = calls.filter((c) => !p.state.results[c.id]);
  if (calls.length <= 3 || finished.length <= 1) return <><Rows calls={calls} batches={batches} {...p} />{cardEls}</>;
  const failed = finished.filter((c) => p.state.results[c.id].is_error).length;
  return (
    <>
      <details className="tool tool-group">
        <summary>
          <span className={`tstat ${failed ? "error" : "done"}`} role="img" aria-label={failed ? `${failed} failed` : "done"}>
            {failed ? <IconClose size={14} strokeWidth={2.5} /> : <IconCheck size={14} strokeWidth={2.5} />}
          </span>
          <span className="tool-label">{groupSummary(finished)}{failed > 0 && `, ${failed} failed`}</span>
          <IconChevron size={16} className="chev" />
        </summary>
        <div className="tool-group-body">{finished.map((c) => <Tool key={c.id} call={c} {...p} />)}</div>
      </details>
      <Rows calls={active} batches={batches} {...p} />
      {cardEls}
    </>
  );
}

/** What the agent thought in one step, where it happened on the timeline: short lines from a small model
 * (thought_summary) in place of the raw reasoning, which opens on a click. No lines (older chats, a failed summary):
 * "Thinking…" while it thinks, then "Thoughts". */
export function Thoughts({ lines = [], live = false }: { lines?: string[]; raw?: string; live?: boolean; summarized?: boolean }) {
  // summary lines only: a step whose line has not come yet shows nothing (the title keeps the last thing that happened)
  if (!lines.length) return null;
  return (
    <div className={`thinking ${live ? "live" : ""}`}>
      {lines.map((l, i) => <div key={i} className="think-row"><span className={`think-text ${live && i === lines.length - 1 ? "think-label" : ""}`}>{l}</span></div>)}
    </div>
  );
}

/** "Writing tet.jsx… 3.2 KB": a tool call still coming out of the model */
export function draftLabel(d: ToolDraft): string {
  const what = toolLabel({ id: "", name: d.name, arguments: d.path ? { path: d.path } : {} } as ToolCall, false);
  return d.chars >= 1024 ? `${what} (${fmtSize(d.chars)})` : what;
}
function DraftRow({ d }: { d: ToolDraft }) {
  return (
    <div className="tool running draft-row">
      <span className="tstat running" role="img" aria-label="being written" />
      <span className="tool-label">{draftLabel(d)}</span>
    </div>
  );
}

/** One step of the work: what the agent thought (summary lines), then the tools it called. */
export type Step = { lines?: string[]; raw: string; calls: ToolCall[]; live?: boolean; drafts?: ToolDraft[] };

/** A stretch of work between two bits of text: thoughts and tool rows in time order, in one block that opens and
 * closes. Open while it runs (or waits for you); closed to one line ("Searched the web, wrote 1 file") once done.
 * File and link cards stay outside: they are part of the answer. Two rows or fewer: shown as they are. */
export const isCard = (c: ToolCall) => c.name === "show_cards" || c.name === "present_files";

/** File and link cards: the things handed over. The chat puts a turn's cards under its last answer. */
export function Cards({ calls, ...p }: ToolProps & { calls: ToolCall[] }) {
  return <>{calls.map((c) => <Tool key={c.id} call={c} {...p} />)}</>;
}

export function Work({ steps, live, summarized, batches, cardsHere = true, ...p }: ToolProps & { steps: Step[]; live: boolean; summarized: boolean; batches: Map<string, number>; cardsHere?: boolean }) {
  const card = isCard;
  const cards = cardsHere ? steps.flatMap((s) => s.calls.filter(card)) : [], inner = steps.map((s) => ({ ...s, calls: s.calls.filter((c) => !card(c)) }));
  const calls = inner.flatMap((s) => s.calls);
  const waiting = calls.some((c) => p.state.pending?.call_id === c.id);
  const [open, setOpen] = useState(waiting);  // closed by default; it opens itself only when a call waits for you
  useEffect(() => { if (waiting) setOpen(true); }, [waiting]);
  const body = inner.map((s, i) => (
    <Fragment key={i}>
      <Thoughts lines={s.lines} raw={s.raw} live={s.live} summarized={summarized} />
      {s.calls.length > 0 && <Rows calls={s.calls} batches={batches} {...p} />}
      {s.drafts?.map((d, j) => <DraftRow key={`d${j}`} d={d} />)}
    </Fragment>
  ));
  const cardEls = cards.length ? <Cards calls={cards} {...p} /> : null;
  const rows = inner.reduce((n, s) => n + s.calls.length + (s.drafts?.length ?? 0) + (s.lines?.length ? 1 : 0), 0);
  // a short stretch of tools alone shows as it is; anything with thoughts is always a block, from its first line on
  if (rows <= 2 && !live && !inner.some((st) => st.lines?.length || st.raw.trim())) return <>{body}{cardEls}</>;
  const finished = calls.filter((c) => p.state.results[c.id]);
  const failed = finished.filter((c) => p.state.results[c.id].is_error).length;
  // the title is the last thing that happened: a thought line says itself; a tool says what it is while it runs,
  // and once done the block says how many tools it used
  const lastStep = [...inner].reverse().find((st) => st.calls.length || st.lines?.length || st.drafts?.length);
  if (!lastStep) return cardEls;  // only a thought whose line has not come yet: nothing to show
  const lastDraft = lastStep?.drafts?.[lastStep.drafts.length - 1];
  const lastCall = lastStep?.calls[lastStep.calls.length - 1];
  const lastLine = lastStep?.lines?.slice(-1)[0];
  const status = live ? "running" : failed ? "error" : "done";
  const n = calls.length, used = `Used ${n} ${n === 1 ? "tool" : "tools"}${failed ? `, ${failed} failed` : ""}`;
  const label = lastDraft ? draftLabel(lastDraft) : lastCall ? (live ? toolLabel(lastCall, !!p.state.results[lastCall.id]) : used)
    : lastLine ?? (n ? used : "Thought it through");
  const detail = finished.length ? groupSummary(finished) : undefined;  // "Searched the web, wrote 1 file…" on hover
  return (
    <>
      {/* a button, not <details>: the block opens only when you click it */}
      <div className="tool tool-group work">
        <button type="button" className="work-head" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          <span className={`tstat ${status}`} role="img" aria-label={status === "running" ? "working" : failed ? `${failed} failed` : "done"} />
          <span className="tool-label" title={detail}>{label}</span>
          <IconChevron size={16} className="chev" />
        </button>
        {open && <div className="tool-group-body">{body}</div>}
      </div>
      {cardEls}
    </>
  );
}

/** "Searched the web 2 times, opened 18 pages" */
export function groupSummary(calls: ToolCall[]): string {
  const n = new Map<string, number>();
  for (const c of calls) { const k = mcpLabel(c.name) ? `app:${mcpLabel(c.name)!.split(" · ")[0]}` : c.name; n.set(k, (n.get(k) ?? 0) + 1); }
  const pl = (k: number, one: string, many = one + "s") => `${k} ${k === 1 ? one : many}`;
  const parts = [...n].map(([name, k]) => {
    const app = name.startsWith("app:") ? name.slice(4) : undefined;
    if (app) return `used ${app} ${k === 1 ? "once" : `${k} times`}`;
    switch (name) {
      case "web_search": return k === 1 ? "searched the web" : `searched the web ${k} times`;
      case "web_fetch": return `opened ${pl(k, "page")}`;
      case "read": return `read ${pl(k, "file")}`;
      case "write": return `wrote ${pl(k, "file")}`;
      case "edit": return `edited ${pl(k, "file")}`;
      case "bash": return `ran ${pl(k, "command")}`;
      case "grep": case "find": case "ls": return `looked through files ${k === 1 ? "once" : `${k} times`}`;
      default: return `used ${name.replace(/[_-]+/g, " ")} ${k === 1 ? "once" : `${k} times`}`;
    }
  });
  const out = parts.join(", ");
  return out.charAt(0).toUpperCase() + out.slice(1);
}

function Tool({ call, state, send, sid, onOpenFile, onPreviewFile, onError }: {
  call: ToolCall; state: ChatState; send: Send; sid: string; onOpenFile?: (p: string) => void; onPreviewFile?: (p: string) => void; onError: (e: unknown) => void;
}) {
  const result = state.results[call.id];
  const output = result?.content ?? state.toolOutputs[call.id];
  const decision = state.decisions[call.id];
  const file = writtenFile(call, result);
  const status = result ? (result.is_error ? "error" : "done") : state.pending?.call_id === call.id ? "approval" : "running";
  const ms = useToolTimer(call.id, !result);
  const cards = call.name === "show_cards" && result && !result.is_error ? parseCards(result.content) : [];
  if (cards.length) return <LinkCards cards={cards} />;
  const files = call.name === "present_files" && result && !result.is_error ? presentedFiles(result.content) : [];
  if (files.length) return <div className="deliverables">{files.map((f) =>
    <Deliverable key={f.path} path={f.path} size={f.size} sid={sid} onOpen={onOpenFile} onPreview={onPreviewFile} onError={onError} />)}</div>;
  return (
    <>
    <div className="tool-row">
    <details className={`tool ${status}`}>
      <summary>
        <span className={`tstat ${status}`} title={dotLabel[status]} role="img" aria-label={dotLabel[status]}>
          {status === "done" ? <IconCheck size={14} strokeWidth={2.5} /> : status === "error" ? <IconClose size={14} strokeWidth={2.5} /> : status === "approval" ? "?" : null}
        </span>
        <span className="tool-label">{withCode(toolLabel(call, status !== "running" && status !== "approval"))}</span>
        {ms !== null && ms >= 1000 && <span className="tool-time" aria-label={`ran for ${fmtDuration(ms)}`}>{fmtDuration(ms)}</span>}
        <IconChevron size={16} className="chev" />
      </summary>
      <div className="tool-body">
        {decision && decision !== "allow" && <p className="small muted">Decision: {decision}</p>}
        {output && <pre className={`output ${result?.is_error ? "err" : ""}`}>{output}</pre>}
      </div>
    </details>
    {file && <FileActions path={file} sid={sid} onOpen={onOpenFile} onPreview={onPreviewFile} onError={onError} />}
    </div>
    {/* the question stands on its own under the row, not nested in the tool's output */}
    {state.pending?.call_id === call.id && <Approval p={state.pending} send={send} />}
    {result?.is_error && output && <p className="tool-err small">{oneLine(output)}</p>}
    </>
  );
}

export type LinkCard = { url: string; title: string; snippet: string; image: string };

/** show_cards result (JSON {"cards": [...]}) -> cards with http(s) links; [] if it is not that. */
export function parseCards(content: string): LinkCard[] {
  try {
    const raw = JSON.parse(content)?.cards;
    const http = (u: unknown) => (typeof u === "string" && /^https?:\/\//.test(u) ? u : "");
    return Array.isArray(raw) ? raw.filter((c) => http(c?.url)).map((c) => ({
      url: c.url, title: String(c.title ?? ""), snippet: String(c.snippet ?? ""), image: http(c.image),
    })) : [];
  } catch { return []; }
}

const host = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; } };

function LinkCards({ cards }: { cards: LinkCard[] }) {
  return (
    <div className="link-cards">
      {cards.map((c, i) => (
        <a key={i} className="link-card" href={c.url} target="_blank" rel="noopener noreferrer" title={c.title}>
          {c.image && <img className="link-card-img" src={c.image} alt="" loading="lazy" referrerPolicy="no-referrer"
            onError={(e) => e.currentTarget.remove()} />}
          <span className="link-card-title">{c.title || host(c.url)}</span>
          {c.snippet && <span className="link-card-snippet">{c.snippet}</span>}
          <span className="link-card-host">
            <img src={`https://www.google.com/s2/favicons?domain=${host(c.url)}&sz=32`} alt="" width={14} height={14} loading="lazy" />
            {host(c.url)}
          </span>
        </a>
      ))}
    </div>
  );
}

/** "Ran `npm test`" -> Ran <code>npm test</code> (the label marks commands with backticks). */
const withCode = (label: string) =>
  label.split(/`([^`]*)`/).map((part, i) => (i % 2 ? <code key={i} className="tool-code">{part}</code> : part));

const dotLabel = { running: "running", done: "done", error: "error", approval: "needs approval" } as const;

const oneLine = (s: string, max = 80) => {
  const l = s.trim().split("\n")[0];
  return l.length > max ? l.slice(0, max - 1) + "…" : l;
};

/** One plain line for a tool call, e.g. "Read src/app.py" or "Ran `npm test`"; never the raw arguments. */
export function toolLabel(call: ToolCall, finished: boolean): string {
  const a = call.arguments;
  // the agent's own words for this call (the `intent` argument every tool but read gets): plainer than the tool's name
  if (typeof a.intent === "string" && a.intent.trim()) return oneLine(a.intent, 80);
  if (mcpLabel(call.name)) return mcpLabel(call.name)!;
  const str = (k: string) => (typeof a[k] === "string" ? oneLine(a[k] as string) : "");
  const verb = (done: string, ing: string) => (finished ? done : ing);
  switch (call.name) {
    case "read": return `${verb("Read", "Reading")} ${str("path")}`;
    case "write": return `${verb("Wrote", "Writing")} ${str("path")}`;
    case "edit": return `${verb("Edited", "Editing")} ${str("path")}`;
    case "bash": return `${verb("Ran", "Running")} \`${str("command")}\``;
    case "grep": return `${verb("Searched", "Searching")} for ${str("pattern")}`;
    case "find": return `${verb("Found", "Finding")} files ${str("pattern")}`;
    case "ls": return `${verb("Listed", "Listing")} ${str("path") || "files"}`;
    case "web_search": return `${verb("Searched", "Searching")} the web: ${str("query") || str("q")}`;
    case "web_fetch": {
      try { return `${verb("Opened", "Opening")} ${new URL(str("url")).hostname}`; } catch { return verb("Opened a page", "Opening a page"); }
    }
    default: { const n = call.name.replace(/[_-]+/g, " "); return n.charAt(0).toUpperCase() + n.slice(1); }
  }
}

const APP_NAMES: Record<string, string> = { gmail: "Gmail", drive: "Drive", calendar: "Calendar", github: "GitHub", linear: "Linear", notion: "Notion", sentry: "Sentry", atlassian: "Atlassian", canva: "Canva", deepwiki: "DeepWiki", context7: "Context7",
  mslearn: "Microsoft Learn", cfdocs: "Cloudflare Docs", awsknowledge: "AWS Knowledge" };
const words = (s: string) => s.replace(/[_-]+/g, " ").trim();
/** MCP tools are named "<server>__<tool>": "gmail__create_draft" -> "Gmail · create draft". Undefined for built-in tools. */
export function mcpLabel(name: string): string | undefined {
  const i = name.indexOf("__");
  if (i <= 0) return;
  const app = name.slice(0, i).toLowerCase();
  const n = APP_NAMES[app] ?? words(app).replace(/^./, (c) => c.toUpperCase());
  return `${n} · ${words(name.slice(i + 2))}`;
}
/** What the approval box asks, in plain words: the command or file instead of raw JSON arguments. */
function approvalAsk(tool: string, args: Record<string, unknown>): { question: string; code?: string; lines: string[] } {
  const str = (k: string) => (typeof args[k] === "string" ? (args[k] as string) : "");
  const mcp = mcpLabel(tool);
  if (mcp) return { question: `Allow ${mcp}?`, lines: argLines(args) };
  switch (tool) {
    case "bash": return { question: "Run this command?", code: str("command"), lines: [] };
    case "write": return { question: `Write ${str("path")}?`, code: str("content").slice(0, 2000), lines: [] };
    case "edit": return { question: `Edit ${str("path")}?`, lines: [] };
    case "read": return { question: `Read ${str("path")}?`, lines: [] };
    default: return { question: `Allow ${tool}?`, lines: argLines(args) };
  }
}

/** Args as short "key: value" lines (long values cut) instead of raw JSON. */
export const argLines = (args: Record<string, unknown>) => Object.entries(args).filter(([k]) => k !== "intent").map(([k, v]) =>
  `${words(k)}: ${oneLine(typeof v === "string" ? v : JSON.stringify(v), 120)}`);

export function Approval({ p, send }: { p: PendingApproval; send: Send }) {
  const answer = (decision: "allow" | "deny" | "always") => send({ type: "approve", call_id: p.call_id, decision });
  // No autoFocus on Allow: an Enter meant for the composer would approve the tool. We focus the card itself (a
  // non-actionable element, so a stray Enter does nothing) and only when the user isn't typing somewhere.
  const card = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const a = document.activeElement;
    if (!(a instanceof HTMLTextAreaElement || a instanceof HTMLInputElement)) card.current?.focus({ preventScroll: true });
  }, [p.call_id]);
  if (p.tool === "install_capability") return <InstallCard p={p} answer={answer} cardRef={card} />;
  return (
    <div ref={card} tabIndex={-1} className="approval-card" role="alertdialog" aria-label="Approval needed">
      {(() => {
        const ask = approvalAsk(p.tool, p.args);
        return <>
          <p className="ask">{ask.question}</p>
          {ask.code !== undefined && <pre className="args">{ask.code}</pre>}
          {ask.lines.length > 0 && <ul className="args-list">{ask.lines.map((l, i) => <li key={i}>{l}</li>)}</ul>}
        </>;
      })()}
      <div className="row">
        <button className="primary" onClick={() => answer("allow")}>Allow</button>
        <button onClick={() => answer("always")}>Always allow {mcpLabel(p.tool)?.split(" · ")[0] ?? p.tool}</button>
        <button className="danger" onClick={() => answer("deny")}>Deny</button>
      </div>
    </div>
  );
}

/** The agent asks to add a skill or turn on a portal (server market.py): the item itself, not raw arguments. */
function InstallCard({ p, answer, cardRef }: { p: PendingApproval; answer: (d: "allow" | "deny") => void;
                       cardRef: React.RefObject<HTMLDivElement | null> }) {
  const a = p.args as { kind?: string; name?: string; label?: string; description?: string; icon?: string; logo?: string; needs_login?: boolean };
  const skill = a.kind === "skill";
  const connect = async () => {  // OAuth in a popup (opened now, before any await, so it isn't blocked); the run waits for it
    const w = window.open("", "_blank", "popup,width=520,height=700");
    try { const { url } = await api.connect(a.name ?? ""); if (w) w.location.href = url; else window.open(url, "_blank"); }
    catch { w?.close(); return answer("deny"); }
    if (!w) return answer("allow");  // popup blocked: a tab instead; the server waits for the login
    // answer once the popup closes: it closes itself after a successful login, or the user gave up
    const t = setInterval(() => { if (w.closed) { clearInterval(t); answer("allow"); } }, 500);
  };
  return (
    <div ref={cardRef} tabIndex={-1} className="approval-card install-card" role="alertdialog" aria-label={`Add ${a.label ?? a.name}`}>
      <div className="install-head">
        {skill ? <SkillIcon name={a.name ?? ""} /> : <AppIcon name={a.icon ?? a.name ?? ""} logo={a.logo} />}
        <div className="install-text">
          <p className="install-kicker">{skill ? "Suggested skill" : "Suggested portal"}</p>
          <p className="install-title">{a.label ?? a.name}</p>
          {a.description && <p className="install-desc">{a.description}</p>}
        </div>
      </div>
      {a.needs_login && <p className="install-note">Sign in opens in a new window; Simp continues when it closes.</p>}
      <div className="row">
        <button className="primary" onClick={a.needs_login ? connect : () => answer("allow")}>{skill ? "Add skill" : a.needs_login ? "Connect" : "Turn on"}</button>
        <button onClick={() => answer("deny")}>Not now</button>
      </div>
    </div>
  );
}

// When each tool call was first seen running and when its result arrived (client clock; survives re-renders).
const toolTimes = new Map<string, { start: number; end?: number }>();
/** Elapsed ms for a tool call: live while running, frozen when done; null if it was already done when first seen. */
function useToolTimer(id: string, running: boolean): number | null {
  const now = useNow(running);
  let t = toolTimes.get(id);
  if (!t) { t = running ? { start: now } : { start: now, end: now }; toolTimes.set(id, t); if (!running) return null; }
  if (!running && t.end === undefined) t.end = now;
  if (t.end !== undefined && t.end === t.start) return null;
  return (t.end ?? now) - t.start;
}
