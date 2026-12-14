import type { Protocol, SessionInfo } from "./protocol.gen";
import type { ServerEvent } from "./state";
import { sharedLocation } from "./location";

export type Command = Protocol["command"];
export interface FileEntry { name: string; is_dir: boolean; size: number }
/** REST-only (GET /api/apps). */
export interface AppItem {
  app: string; label: string; description: string; icon: string; provider: string | null;  // null: no login needed, connected is always true
  category?: string;  // Crafts > Portals group
  logo?: string;  // an image URL for apps without a built-in icon (Composio portals)
  connected: boolean; enabled: boolean; email: string | null; status: "ok" | "needs_reconnect" | null;
  auth: "oauth" | "token" | null; token_help_url: string | null;  // auth "token": paste a token (POST .../token)
  accounts?: Account[];  // linked accounts that can use this app, default (oldest) first
}
/** REST-only (GET /api/skills): instruction folders the agent reads when a task needs them. On until turned off. */
export interface SkillItem { name: string; label: string; description: string; enabled: boolean; version: string; source: string; license: string;
  update?: boolean }  // update: the library has a newer version of this skill
/** REST-only (GET /api/skills/{name}/files): a skill's files; text = it can be shown. */
export interface SkillInside { name: string; label: string; description: string; version: string; source: string;
  license: string; files: { path: string; size: number; text: boolean }[] }
/** REST-only (GET /api/skill-library): the server's skills; added = already in the user's skills. */
export interface LibrarySkill { name: string; label: string; description: string; version: string; source: string; license: string; added: boolean }
export interface Account { link_id: string; email: string | null; status: "ok" | "needs_reconnect"; created: number }
/** REST-only (GET /api/apps/{app}): the portal detail page. */
export interface AppDetail extends AppItem {
  scopes: string[]; url: string; tools: { name: string; needs_approval: boolean }[];
  calls: { at: number; tool: string; account: string | null; ok: boolean; decision: string }[];
}
/** REST-only (/api/memories): one fact file, by name. */
export interface MemoryItem { name: string; description: string; level: 1 | 2 | 3 | 4 | 5; updated: string; content: string; provenance: string[] }

/** REST-only (/api/persona): Simp's personality (the user's words) and outfit slot code (see skin.ts). {} = none. */
export interface Persona { name?: string; description?: string; instruction?: string; hat?: string; bottom?: string; face?: string; profile?: string }

/** REST-only (/api/outfits): a saved outfit in the user's collection. */
export interface Outfit { id: string; kind: "outfit" | "hat" | "bottom" | "face"; name: string; description: string; hat: string; bottom: string; face?: string; created: number }

export class AuthError extends Error {}

export const getToken = () => localStorage.getItem("simp.token") ?? "";
export const setToken = (t: string) => (t ? localStorage.setItem("simp.token", t) : localStorage.removeItem("simp.token"));

async function call(path: string, init: RequestInit = {}): Promise<Response> {
  const r = await fetch(path, { ...init, headers: { Authorization: `Bearer ${getToken()}`, ...init.headers } });
  if (r.status === 401) throw new AuthError("invalid token");
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r;
}

const json = (body: unknown): RequestInit => ({
  method: "POST", body: JSON.stringify(body), headers: { "Content-Type": "application/json" },
});

const send = (method: string, body: unknown): RequestInit => ({ ...json(body), method });

/** REST-only (/api/admin/*): admins only (ADMIN_EMAILS on the server); everyone else gets 403. */
export interface AdminUser { id: string; email: string; created: number | null; revoked: boolean; points_granted: number;
  points_spent: number; points_balance: number; spend_7d_usd: number; last_active: number | null }
export interface AdminUserDetail extends AdminUser {
  ledger: { id: number; points: number; note: string; created: number }[];
  usage_30d: { model: string; calls: number; input: number; output: number; cost_usd: number }[];
  /** quota_mb_override: null = the global workspace.quota_mb applies. */
  workspace: WorkspaceUsage & { quota_mb_override: number | null };
}
export interface AdminSystem { paused: boolean; spend_today_usd: number; open_sessions: number; busy_sessions: number; users: number; billing_enabled: boolean }
export interface AdminAudit { id: number; action: string; actor: string | null; target: string | null; detail: Record<string, unknown>; created: number }
export interface AdminSetting { key: string; value: unknown; file_value: unknown; source: "file" | "db"; editable: boolean; updated: number | null }
export interface AdminHistory { id: number; key: string; old: unknown; new: unknown; actor_email: string | null; reason: string; created: number }

/** Workspace storage: bytes used of the quota (0 = no quota). full = /work is read-only for the agent. */
export type WorkspaceUsage = { used: number; quota: number; state: "off" | "ok" | "warn" | "full" };

export interface WaitlistEntry { email: string; note: string; created: number }

/** No token needed: someone without an invite asks for one. */
export interface Signup { open: boolean; full: boolean; max_users: number }
export async function signupOpen(): Promise<Signup> {
  const r = await fetch("/api/signup");
  if (!r.ok) return { open: false, full: false, max_users: 0 };
  return r.json();
}

export async function joinWaitlist(email: string, note: string): Promise<void> {
  const r = await fetch("/api/waitlist", json({ email, note }));
  if (!r.ok) throw new Error((await r.json().catch(() => null))?.detail ?? "Something went wrong. Try again.");
}

export const admin = {
  waitlist: async (): Promise<WaitlistEntry[]> => (await call("/api/admin/waitlist")).json(),
  me: async (): Promise<boolean> => { try { await call("/api/admin/me"); return true; } catch (e) { if (e instanceof AuthError) throw e; return false; } },
  users: async (q: string, offset = 0): Promise<{ users: AdminUser[]; total: number }> =>
    (await call(`/api/admin/users?q=${encodeURIComponent(q)}&limit=50&offset=${offset}`)).json(),
  user: async (id: string): Promise<AdminUserDetail> => (await call(`/api/admin/users/${id}`)).json(),
  credit: async (id: string, points: number, reason: string, confirm = false) =>
    (await call(`/api/admin/users/${id}/credit`, json({ points, reason, confirm }))).json(),
  /** quota_mb: null = back to the global default, 0 = no limit. */
  quota: (id: string, quota_mb: number | null, reason: string) => call(`/api/admin/users/${id}/quota`, send("PUT", { quota_mb, reason })),
  revoke: (id: string, revoke: boolean, reason: string) => call(`/api/admin/users/${id}/${revoke ? "revoke" : "unrevoke"}`, json({ reason })),
  system: async (): Promise<AdminSystem> => (await call("/api/admin/system")).json(),
  pause: (pause: boolean, reason: string) => call(`/api/admin/system/${pause ? "pause" : "resume"}`, json({ reason })),
  audit: async (offset = 0): Promise<AdminAudit[]> => (await call(`/api/admin/audit?limit=50&offset=${offset}`)).json(),
  settings: async (): Promise<AdminSetting[]> => (await call("/api/admin/settings")).json(),
  putSetting: (key: string, value: unknown, reason: string) => call(`/api/admin/settings/${encodeURIComponent(key)}`, send("PUT", { value, reason })),
  history: async (key = ""): Promise<AdminHistory[]> => (await call(`/api/admin/settings/history?key=${encodeURIComponent(key)}`)).json(),
  rollback: (id: number, reason: string) => call(`/api/admin/settings/history/${id}/rollback`, json({ reason })),
};

/** Workspace files are the user's: session routes when in a chat, /api/files* otherwise ("" = no session). */
const filesBase = (sid: string) => (sid ? `/api/sessions/${sid}` : "/api");

export const api = {
  me: async (): Promise<{ name: string }> => (await call("/api/me")).json(),
  /** The cells edited in a spreadsheet preview, saved together: text = a value, =formula, or "" to clear. */
  editCells: (sid: string, path: string, edits: { cell: string; text?: string; width?: string; height?: string }[]) =>
    call(`/api/sessions/${sid}/office/cells`, json({ path, edits })),
  logout: () => call("/api/logout", { method: "POST" }),
  deleteAccount: (confirm: string) => call("/api/account/delete", json({ confirm })),
  hello: () => call("/api/hello", json({ type: "hello", protocol_version: 1 })),
  history: async (sid: string, before: number, turns = 10): Promise<{ events: ServerEvent[]; first_seq: number }> =>
    (await call(`/api/sessions/${sid}/history?before=${before}&turns=${turns}`)).json(),
  sessions: async (): Promise<SessionInfo[]> => (await call("/api/sessions")).json(),
  newSession: async (profile: string): Promise<SessionInfo> => (await call("/api/sessions", json({
    profile, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    ...(sharedLocation() ? { location: sharedLocation() } : {}),  // opt-in only (account menu: Share location)
  }))).json(),
  profiles: async (): Promise<string[]> => (await call("/api/profiles")).json(),
  models: async (): Promise<Record<string, string>> => (await call("/api/models")).json(),
  deleteSession: (sid: string) => call(`/api/sessions/${sid}`, { method: "DELETE" }),
  usage: async (): Promise<{ today_usd: number; paused: boolean; billing_enabled: boolean; points_balance: number | null; points_granted: number | null }> => (await call("/api/usage")).json(),
  command: (sid: string, c: Command) => call(`/api/sessions/${sid}/commands`, json(c)),
  files: async (sid: string, path: string): Promise<FileEntry[]> =>
    (await call(`${filesBase(sid)}/files?path=${encodeURIComponent(path)}`)).json(),
  download: async (sid: string, path: string): Promise<Blob> =>
    (await call(`${filesBase(sid)}/files/raw?path=${encodeURIComponent(path)}`)).blob(),
  /** path is relative to the workspace root. */
  upload: async (sid: string, path: string, data: Blob) =>
    call(`${filesBase(sid)}/files/raw?path=${encodeURIComponent(path)}`, { method: "PUT", body: await fitImage(path, data) }),
  /** A file or a whole folder. Returns the workspace usage after the delete. */
  deleteFile: async (sid: string, path: string): Promise<WorkspaceUsage> =>
    (await call(`${filesBase(sid)}/files?path=${encodeURIComponent(path)}`, { method: "DELETE" })).json(),
  workspace: async (): Promise<WorkspaceUsage> => (await call("/api/workspace")).json(),
  /** html/pdf preview: base URL on the separate preview origin; iframe src = base + path. */
  preview: async (sid: string): Promise<{ base: string }> => (await call(`${filesBase(sid)}/preview`, { method: "POST" })).json(),
  apps: async (): Promise<AppItem[]> => (await call("/api/apps")).json(),
  skills: async (): Promise<SkillItem[]> => (await call("/api/skills")).json(),
  setSkill: (name: string, on: boolean) => call(`/api/skills/${name}/${on ? "enable" : "disable"}`, { method: "POST" }),
  skillLibrary: async (): Promise<LibrarySkill[]> => (await call("/api/skill-library")).json(),
  addSkill: (name: string) => call(`/api/skills/${name}/add`, { method: "POST" }),
  removeSkill: (name: string) => call(`/api/skills/${name}`, { method: "DELETE" }),
  /** What is inside a skill (yours, or a library one with library=true): its files, and one file's text. */
  skillFiles: async (name: string, library = false): Promise<SkillInside> =>
    (await call(`/api/skills/${name}/files${library ? "?library=1" : ""}`)).json(),
  skillFile: async (name: string, path: string, library = false): Promise<string> =>
    (await call(`/api/skills/${name}/file?path=${encodeURIComponent(path)}${library ? "&library=1" : ""}`)).text(),
  setApp: (app: string, on: boolean) => call(`/api/apps/${app}/${on ? "enable" : "disable"}`, { method: "POST" }),
  appDetail: async (app: string): Promise<AppDetail> => (await call(`/api/apps/${app}`)).json(),
  /** linkId: add this app's scopes to that account; none: Google's account chooser (add an account). */
  connect: async (app: string, linkId?: string): Promise<{ url: string }> =>
    (await call(`/api/apps/${app}/connect`, linkId ? json({ link_id: linkId }) : { method: "POST" })).json(),
  saveToken: (provider: string, token: string) => call(`/api/connections/${provider}/token`, json({ token })),
  disconnect: (linkId: string) => call(`/api/connections/${linkId}`, { method: "DELETE" }),
  memories: async (): Promise<MemoryItem[]> => (await call("/api/memories")).json(),
  addMemory: (m: Pick<MemoryItem, "content"> & Partial<Pick<MemoryItem, "name" | "description" | "level">>) => call("/api/memories", json(m)),
  editMemory: (name: string, patch: Partial<Pick<MemoryItem, "description" | "level" | "content">>) =>
    call(`/api/memories/${encodeURIComponent(name)}`, { ...json(patch), method: "PATCH" }),
  deleteMemory: (name: string) => call(`/api/memories/${encodeURIComponent(name)}`, { method: "DELETE" }),
  deleteAllMemory: () => call("/api/memories", { method: "DELETE" }),
  persona: async (): Promise<Persona> => (await call("/api/persona")).json(),
  savePersona: (p: Persona) => call("/api/persona", { ...json(p), method: "PUT" }),
  generatePersona: async (b: { description: string; profile: string; slot: "hat" | "bottom" | "face"; other?: string; code?: string; error?: string; image?: string; edit?: string; history?: { user: string; code: string; other?: string; desc?: string }[] }, signal?: AbortSignal): Promise<{ code: string }> =>
    (await call("/api/persona/generate", { ...json(b), signal })).json(),
  personaAgent: async (b: { messages: unknown[]; profile: string }, signal?: AbortSignal): Promise<{ text: string; calls: { id: string; slot: "hat" | "bottom" | "face"; code: string }[] }> =>
    (await call("/api/persona/agent", { ...json(b), signal })).json(),
  routePersona: async (b: { message: string; turns: { user: string; reply: string }[]; have: string[]; profile: string }, signal?: AbortSignal): Promise<{ pieces: ("hat" | "bottom" | "face")[]; fresh: boolean; reply: string }> =>
    (await call("/api/persona/route", { ...json(b), signal })).json(),
  outfits: async (): Promise<Outfit[]> => (await call("/api/outfits")).json(),
  addOutfit: async (o: Omit<Outfit, "id" | "created">): Promise<{ id: string }> => (await call("/api/outfits", json(o))).json(),
  deleteOutfit: (id: string) => call(`/api/outfits/${id}`, { method: "DELETE" }),
  exportMemories: async (): Promise<Blob> => (await call("/api/memories/export")).blob(),
};

/** user turns a freshly opened chat gets at first; older ones load in pages (api.history) */
const TAIL = 10;

export type ConnStatus = "connecting" | "live" | "reconnecting";

/**
 * EventSource-like SSE client over fetch (EventSource cannot send Authorization).
 * Reconnects forever with Last-Event-ID = the last durable seq applied; the server answers with the missed
 * durable events, then a snapshot, then live.
 */
export function subscribe(
  sid: string, lastSeq: () => number, onEvent: (ev: ServerEvent) => void,
  onStatus: (s: ConnStatus) => void, onAuthError: () => void,
): () => void {
  const ctl = new AbortController();
  (async () => {
    for (let attempt = 0; !ctl.signal.aborted; attempt++) {
      onStatus(attempt ? "reconnecting" : "connecting");
      try {
        const r = await call(`/api/sessions/${sid}/events?tail=${TAIL}`, {
          signal: ctl.signal, headers: { "Last-Event-ID": String(lastSeq()) },
        });
        const reader = r.body!.pipeThrough(new TextDecoderStream()).getReader();
        let buf = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += value;
          let i;
          while ((i = buf.indexOf("\n\n")) >= 0) {
            const data = buf.slice(0, i).split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trim()).join("\n");
            buf = buf.slice(i + 2);
            if (data) {
              const ev = JSON.parse(data) as ServerEvent;
              if (ev.type === "snapshot") { onStatus("live"); attempt = 0; }
              onEvent(ev);
            }
          }
        }
      } catch (e) {
        if (e instanceof AuthError) return onAuthError();
      }
      if (!ctl.signal.aborted) {
        onStatus("reconnecting");
        await new Promise((ok) => setTimeout(ok, Math.min(1000 * 2 ** attempt, 10000)));
      }
    }
  })();
  return () => ctl.abort();
}

/** "409 {\"detail\":\"...\"}" (from api.call) -> the server's detail text when there is one. */
export function errorText(e: unknown): string {
  const m = e instanceof Error ? e.message : String(e);
  const i = m.indexOf(" ");
  try {
    const d = JSON.parse(m.slice(i + 1)).detail;
    if (typeof d === "string") return d;
  } catch { /* not JSON */ }
  return m;
}

/** Longest side every picture is kept at (the server's FIT_SIDE): a big photo is made small before it is sent. */
export const FIT_SIDE = 1568;
const FIT_TYPE: Record<string, string> = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp" };

/** The picture at most FIT_SIDE on its longest side, same format; anything else (or a failure) unchanged. */
export async function fitImage(name: string, data: Blob): Promise<Blob> {
  const type = FIT_TYPE[name.split(".").pop()?.toLowerCase() ?? ""];
  if (!type || typeof createImageBitmap !== "function") return data;
  try {
    const bmp = await createImageBitmap(data);  // follows EXIF orientation
    const k = FIT_SIDE / Math.max(bmp.width, bmp.height);
    if (k >= 1) { bmp.close(); return data; }
    const c = document.createElement("canvas");
    c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
    c.getContext("2d")!.drawImage(bmp, 0, 0, c.width, c.height);
    bmp.close();
    const out = await new Promise<Blob | null>((ok) => c.toBlob(ok, type, 0.85));
    return out && out.type === type ? out : data;
  } catch {
    return data;
  }
}

/** One request (an upload, or the pictures of one message together) carries at most this much: the server's limit too. */
export const MAX_REQUEST_BYTES = 20_000_000;
export const IMAGE_NAME = /\.(png|jpe?g|webp|gif)$/i;
