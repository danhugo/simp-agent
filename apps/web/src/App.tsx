import { useCallback, useEffect, useRef, useState } from "react";
import { admin, api, AuthError, type ConnStatus, getToken, joinWaitlist, setToken, type Signup, signupOpen, subscribe } from "./api";
import { Chat, Composer, type Send } from "./Chat";
import { writtenFile } from "./Tools";
import { Badge, chatName, greeting, ModelPicker } from "./ui";
import { IconCalendar, IconChart, IconCheck, IconCompose, IconFile, IconFolder, IconSearch, IconApps, IconLogout, IconMemory, IconMenu, IconPersona, IconMoon, IconSidebar, IconSun, IconTrash } from "./icons";
import { PixelAgent } from "./PixelAgent";
import { Mascot3D } from "./Mascot3D";
import { requestLocation, saveLocation, sharedLocation } from "./location";
import { Files, FilesPage } from "./Files";
import { Preview } from "./Preview";
import { Memory } from "./Memory";
import { Admin } from "./Admin";
import { Apps } from "./Apps";
import { Persona, loadSavedSkin } from "./Persona";
import type { SessionInfo } from "./protocol.gen";
import { initialState, prepend, reduce, type ServerEvent } from "./state";

export default function App() {
  const [token, setTok] = useState(() => {
    // after Google sign-in the server redirects to /#login=<token>: keep it, then clean the URL
    const m = location.hash.match(/^#login=(.+)$/);
    if (m) { setToken(m[1]); history.replaceState(null, "", location.pathname + location.search); }
    return getToken();
  });
  const [theme, setTheme] = useState(() => {
    try { const t = localStorage.getItem("simp.theme"); if (t) return t; } catch { /* storage blocked */ }
    return typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  });
  useEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  const logout = useCallback(() => { setToken(""); setTok(""); }, []);
  const toggle = () => {
    const t = theme === "dark" ? "light" : "dark";
    setTheme(t);
    try { localStorage.setItem("simp.theme", t); } catch { /* storage blocked: keep it for this tab */ }
  };
  return token ? <Main onLogout={logout} onTheme={toggle} theme={theme} /> : <Login />;
}

/** The first page a stranger sees: what Simp is; Google sign-in while open sign-up has seats, else the waitlist. */
function Login() {
  // #waitlist: Google sign-in worked but this email has no invite yet; the server leaves the email in a short cookie
  const [fromGoogle] = useState(() => location.hash === "#waitlist");
  const [email, setEmail] = useState(() => {
    const m = document.cookie.match(/(?:^|; )simp_waitlist=([^;]*)/);
    if (m) document.cookie = "simp_waitlist=; Max-Age=0; path=/";
    return m ? decodeURIComponent(m[1]) : "";
  });
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [joined, setJoined] = useState(false);
  const [signup, setSignup] = useState<Signup | null>(null);  // open sign-up with seats left: sign-in first, no waitlist
  useEffect(() => { signupOpen().then(setSignup, () => setSignup({ open: false, full: false, max_users: 0 })); }, []);
  const open = signup === null ? null : signup.open;
  const [showForm, setShowForm] = useState(false);  // full: explain the limit first, the form after a click
  const join = async (e: React.FormEvent) => {
    e.preventDefault(); setBusy(true); setError("");
    try { await joinWaitlist(email, note); setJoined(true); history.replaceState(null, "", location.pathname); }
    catch (err) { setError(err instanceof Error ? err.message : String(err)); }
    setBusy(false);
  };
  return (
    <div className="welcome">
      <main className="welcome-main">
        <Mascot3D size={168} pixels={56} skin={null} paint={null} mood={joined ? "done" : "idle"} className="welcome-simp" />
        {joined ? <>
          <h1>You're on the list</h1>
          <p className="welcome-lede">We'll email {email} when your invite is ready. Until then, you can run Simp yourself.</p>
          <p className="welcome-next">
            <a className="btn-link" href="https://github.com/danhugo/simp-agent">Star it on GitHub</a>
            <a className="btn-link" href="https://danhugo.github.io/simp-agent/">Watch the demo</a>
          </p>
        </> : <>
          <h1>Meet Simp</h1>
          <p className="welcome-lede">Your own AI assistant — one that knows you, works the way you do, and feels like yours.</p>
          {open === null ? null : open ? <>
            <form className="welcome-start" action="/api/auth/google/start" method="get">
              <button className="primary google-primary"><GoogleG /> Continue with Google</button>
            </form>
          </> : <>
          {signup?.full && !showForm ? <>
            <p className="welcome-note" role="status">Simp is limited to {signup.max_users} people for now, and every spot is taken. Join the waitlist and we'll email you when a spot opens.</p>
            <button className="primary welcome-wait" onClick={() => setShowForm(true)}>Join the waitlist</button>
          </> : <>
          {fromGoogle && !signup?.full && <p className="welcome-note" role="status">Simp is invite-only for now. Join the waitlist and we'll send you an invite.</p>}
          <form className="welcome-form" onSubmit={join}>
            <label className="welcome-field">
              <span>Email</span>
              <input type="email" required autoComplete="email" placeholder="you@example.com" value={email} onChange={(e) => setEmail(e.target.value)} />
            </label>
            <label className="welcome-field">
              <span>What would you use it for? <em>Optional</em></span>
              <textarea rows={2} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
            </label>
            {error && <p className="error" role="alert">{error}</p>}
            <button className="primary" disabled={busy}>{busy ? "Joining…" : "Join the waitlist"}</button>
            <p className="welcome-fine">We'll only use your email to send your invite.</p>
          </form>
          <form className="welcome-signin" action="/api/auth/google/start" method="get">
            <span>Have an invite?</span>
            <button className="google"><GoogleG /> Sign in with Google</button>
          </form>
          </>}
          </>}
        </>}
      </main>
      <div className="welcome-band">
      <section className="about" aria-labelledby="about-h">
        <h2 id="about-h">What Simp does</h2>
        <dl className="about-list">
          <div><dt>Chats and researches</dt><dd>Answers questions, searches the web, writes and edits documents.</dd></div>
          <div><dt>Works with your files</dt><dd>Reads, makes and changes files, and runs code in a private sandbox.</dd></div>
          <div><dt>Works in your apps, if you connect them</dt><dd>Gmail, Calendar, Drive, Sheets and Docs, plus Slack, Outlook, GitHub, Asana, HubSpot and 30 more. Only when you ask.</dd></div>
        </dl>
        <div className="about-google">
          <div>
            <h2>Your data and connected apps</h2>
            <p className="about-fine">Google apps and most others connect through Composio, which holds their access; signing in with Google shares only your email. Simp's use of data from Google APIs follows the Google API Services User Data Policy, including the Limited Use requirements. Read the <a href="/privacy">Privacy Policy</a> and <a href="/terms">Terms</a>.</p>
          </div>
          <ul className="about-promises">
            <li>Data from your connected apps is used only for what you ask</li>
            <li>Never sold or used for ads</li>
            <li>Never used to train AI models</li>
            <li>Simp makes no images, and never uses your data to create intimate or sexual imagery (NCII)</li>
            <li>Disconnect any app any time, or delete your account in one step</li>
          </ul>
        </div>
      </section>
      <footer className="welcome-foot">
        <a href="https://github.com/danhugo/simp-agent">GitHub</a>
        <a href="https://github.com/danhugo/simp-agent#self-host">Self-host</a>
        <a href="https://discord.gg/7U56bpet9">Discord</a>
        <a href="https://x.com/meetsimp">X</a>
        <a href="/privacy">Privacy</a>
        <a href="/terms">Terms</a>
      </footer>
      </div>
    </div>
  );
}

function GoogleG() {
  return (
    <svg width="15" height="15" viewBox="0 0 48 48" aria-hidden>
      <path fill="#EA4335" d="M24 9.5c3.5 0 6.6 1.2 9.1 3.6l6.8-6.8C35.8 2.4 30.3 0 24 0 14.6 0 6.6 5.4 2.7 13.3l7.9 6.1C12.5 13.6 17.8 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.1 24.6c0-1.6-.1-3.1-.4-4.6H24v9h12.4c-.5 2.9-2.2 5.3-4.6 7l7.4 5.7c4.3-4 6.9-9.9 6.9-17.1z" />
      <path fill="#FBBC05" d="M10.6 28.6c-.5-1.4-.8-3-.8-4.6s.3-3.2.8-4.6l-7.9-6.1C1 16.6 0 20.2 0 24s1 7.4 2.7 10.7l7.9-6.1z" />
      <path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.4-5.7c-2.1 1.4-4.8 2.3-8.5 2.3-6.2 0-11.5-4.1-13.4-9.9l-7.9 6.1C6.6 42.6 14.6 48 24 48z" />
    </svg>
  );
}

// Each one works with no extra context; "fill" is what goes into the box (some end open, for you to finish).
const SUGGESTIONS = [
  // shows the agent's reach: it searches the web, runs code in its own computer and hands back a file
  { text: "Chart real data", fill: "Find recent data and draw a chart of: ", icon: <IconChart size={16} /> },
  { text: "Research a topic", fill: "Find reliable sources and give me a short summary on: ", icon: <IconSearch size={16} /> },
  { text: "Help me plan my week", fill: "Help me plan my week. My main goals are: ", icon: <IconCalendar size={16} /> },
];

// a login started from a chat's install card runs in a popup: once it succeeds, close it (the chat carries on)
if (window.opener && /^#crafts\?ok=/.test(location.hash)) window.close();
const isConnHash = () => /^#(crafts|apps|connections)\b/.test(location.hash);  // #connections: older OAuth return
const hashSid = () => (isConnHash() ? "" : location.hash.slice(1));

function Sidebar({ rail, toggleCollapsed, sid, page, pick, open, setPreview, sessions, loaded, confirm, setConfirm, remove, theme, onTheme, onLogout }: {
  rail: boolean; toggleCollapsed: () => void; sid: string; page: "" | "memory" | "files" | "apps" | "persona" | "admin";
  pick: (id: string) => void; open: (p: "memory" | "files" | "apps" | "persona" | "admin") => void; setPreview: (p: string | undefined) => void;
  sessions: SessionInfo[]; loaded: boolean; confirm: string; setConfirm: (id: string) => void; remove: (id: string) => void;
  theme: string; onTheme: () => void; onLogout: () => void;
}) {
  return (

    <aside className="sidebar" id="sidebar">
      <div className="side-top">
        <span className="brand">
          {rail ? (
            <button className="brand-mark expand" aria-label="Expand sidebar" title="Expand sidebar" onClick={toggleCollapsed}>
              <span className="face"><PixelAgent size={22} /></span><span className="toggle"><IconSidebar /></span>
            </button>
          ) : <span className="brand-mark"><PixelAgent size={22} /></span>}
          <span className="brand-name">Simp</span>
        </span>
        <button className="ghost icon only-desktop collapse" aria-label="Collapse sidebar" title="Collapse sidebar"
          onClick={toggleCollapsed}><IconSidebar /></button>
      </div>
      <button className={`ghost item new ${sid || page ? "" : "active"}`} onClick={() => pick("")} aria-current={sid || page ? undefined : "page"}
        aria-label={rail ? "New session" : undefined} title={rail ? "New session" : undefined}><IconCompose /><span className="label">New session</span></button>
      <button className={`ghost item new ${page === "memory" && !sid ? "active" : ""}`} onClick={() => open("memory")}
        aria-current={page === "memory" && !sid ? "page" : undefined} aria-label={rail ? "Memory" : undefined} title="Memory: what Simp remembers about you across chats">
        <IconMemory /><span className="label">Memory</span></button>
      <button className={`ghost item new ${page === "files" && !sid ? "active" : ""}`} onClick={() => { setPreview(undefined); open("files"); }}
        aria-current={page === "files" && !sid ? "page" : undefined} aria-label={rail ? "Files" : undefined} title="Files: everything you upload and everything Simp makes">
        <IconFolder /><span className="label">Files</span></button>
      <button className={`ghost item new ${page === "apps" && !sid ? "active" : ""}`} onClick={() => open("apps")}
        aria-current={page === "apps" && !sid ? "page" : undefined} aria-label={rail ? "Crafts" : undefined} title="Crafts: portals (apps Simp can use) and skills (know-how for tasks)">
        <IconApps /><span className="label">Crafts</span></button>
      <button className={`ghost item new ${page === "persona" && !sid ? "active" : ""}`} onClick={() => open("persona")}
        aria-current={page === "persona" && !sid ? "page" : undefined} aria-label={rail ? "Persona" : undefined} title="Persona: Simp's personality and look">
        <IconPersona /><span className="label">Persona</span></button>
      <nav aria-label="Sessions">
        <h2 className="section-label">Recent</h2>
        {sessions.map((s) => (
          <div key={s.id} className={`session-row ${s.id === sid ? "active" : ""}`}>
            <button className={`session ${s.id === sid ? "active" : ""}`} onClick={() => pick(s.id)}
              aria-current={s.id === sid ? "page" : undefined}>
              <span className="title">{chatName(s)}</span>
              {s.run_state !== "idle" && <Badge state={s.run_state} />}
            </button>
            <button className={`ghost del ${confirm === s.id ? "confirm" : "icon"}`} aria-label="Delete session"
              title="Delete session" onClick={() => remove(s.id)} onBlur={() => setConfirm("")}>
              {confirm === s.id ? "Delete?" : <IconTrash size={16} />}
            </button>
          </div>
        ))}
        {!loaded ? <p className="muted small pad">Loading…</p>
          : sessions.length === 0 && <p className="muted small pad">No sessions yet.</p>}
      </nav>
      <div className="foot">
        <AccountMenu theme={theme} onTheme={onTheme} onLogout={onLogout} onAdmin={() => open("admin")} />
      </div>
    </aside>
  );
}

function Main({ onLogout, onTheme, theme }: { onLogout: () => void; onTheme: () => void; theme: string }) {
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [loaded, setLoaded] = useState(false);  // first sessions fetch finished (ok or not)
  const [drawer, setDrawer] = useState(false);  // mobile sidebar open
  const [collapsed, setCollapsed] = useState(() => { try { return localStorage.getItem("simp.sidebar") === "0"; } catch { return false; } });
  const [desktop, setDesktop] = useState(() => matchMedia("(min-width: 768px)").matches);
  useEffect(() => {
    const m = matchMedia("(min-width: 768px)"), on = () => setDesktop(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  const [profiles, setProfiles] = useState<string[]>([]);
  const [models, setModels] = useState<Record<string, string>>({});
  const [profile, setProfile] = useState("");
  const [sid, setSid] = useState(hashSid);
  const [state, setState] = useState(initialState);
  const [conn, setConn] = useState<ConnStatus>("connecting");
  const [showFiles, setShowFiles] = useState(false);
  const [filesFocus, setFilesFocus] = useState<string>();
  const [preview, setPreview] = useState<string>();
  useEffect(() => setPreview(undefined), [sid]);
  useEffect(() => { if (!preview) setPinOpen(false); }, [preview]);
  // how many times the chat shows the agent wrote the previewed file: each new write reloads the preview
  const writes = preview ? state.items.flatMap((i) => (i.kind === "assistant" ? i.msg.tool_calls : []))
    .filter((c) => writtenFile(c, state.results[c.id]) === preview).length : 0;
  const [confirm, setConfirm] = useState("");  // session id whose delete button was clicked once
  // A session is being created (hero composer). The hero composer is disabled meanwhile:
  // text typed into it would be lost when the chat replaces it, and Enter would create a second session.
  const [prefill, setPrefill] = useState<{ text: string; n: number }>();  // a picked suggestion goes into the box to edit
  const [creating, setCreating] = useState(false);
  const [hello, setHello] = useState(true);  // one happy hop when the new-chat screen opens
  useEffect(() => { if (sid) return; setHello(true); const t = setTimeout(() => setHello(false), 1200); return () => clearTimeout(t); }, [sid]);
  const creatingRef = useRef(false);
  const ref = useRef(state);
  const [notify, setNotify] = useState(() => { try { return localStorage.getItem("simp.notify") === "1"; } catch { return false; } });
  const notifyRef = useRef(notify);
  notifyRef.current = notify;
  const toggleNotify = async () => {
    let on = !notify;
    if (on && typeof Notification !== "undefined" && Notification.permission !== "granted") {
      on = (await Notification.requestPermission()) === "granted";
    }
    setNotify(on);
    try { localStorage.setItem("simp.notify", on ? "1" : "0"); } catch { /* storage blocked: keep it for this tab */ }
  };
  // a preview needs the room: the sidebar folds while it is open, unless the user opens it again (not saved)
  const [pinOpen, setPinOpen] = useState(false);
  const folded = preview ? !pinOpen : collapsed;
  const rail = folded && desktop;  // the collapsed rail only exists on desktop; mobile always uses the drawer
  const toggleCollapsed = () => {
    if (preview) return setPinOpen(!pinOpen);  // during a preview: open/fold for this preview only, nothing saved
    const c = !collapsed;
    setCollapsed(c);
    try { localStorage.setItem("simp.sidebar", c ? "0" : "1"); } catch { /* storage blocked: keep it for this tab */ }
  };

  const guard = useCallback((e: unknown) => { if (e instanceof AuthError) onLogout(); else console.error(e); }, [onLogout]);
  // Overlapping refreshes (event-driven + after create/delete) can resolve out of order; keep only the newest.
  const refreshSeq = useRef(0);
  const refresh = useCallback(() => {
    const n = ++refreshSeq.current;
    return api.sessions().then((l) => { if (n === refreshSeq.current) setSessions(l); }).catch(guard).finally(() => setLoaded(true));
  }, [guard]);

  useEffect(() => {
    if (!drawer) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setDrawer(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawer]);
  // Memory / Apps page (only when no session is picked); "#crafts?..." (aliases "#apps", "#connections") is the OAuth return
  const [page, setPage] = useState<"" | "memory" | "files" | "apps" | "persona" | "admin">(() => (isConnHash() ? "apps" : ""));
  const pick = (id: string) => { setSid(id); setPage(""); setDrawer(false); };
  const open = (p: "memory" | "files" | "apps" | "persona" | "admin") => { pick(""); setPage(p); };

  useEffect(() => {
    refresh();
    api.profiles().then((p) => { setProfiles(p); setProfile(p[0] ?? ""); }).catch(() => {});
    api.models().then(setModels).catch(() => {});
    loadSavedSkin();
  }, [refresh]);

  // Follow hash changes (pasted deep link, back/forward, same-document navigation to /#id).
  useEffect(() => {
    const onHash = () => { if (isConnHash()) setPage("apps"); setSid(hashSid()); };
    window.addEventListener("hashchange", onHash);
    onHash();  // the hash may have changed between the first render and this listener
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // the older part of the open chat, a page at a time (the stream sends only its last turns): first a few pages
  // right away, then more as the user scrolls up near them
  const loadingOlder = useRef(false);
  const sidRef = useRef(sid);
  sidRef.current = sid;
  const loadOlder = useCallback(async (more = 0) => {
    const s = ref.current, at = sid;
    if (!at || !s.firstSeq || loadingOlder.current) return;
    loadingOlder.current = true;
    try {
      const page = await api.history(at, s.firstSeq);
      if (sidRef.current !== at || ref.current.firstSeq !== s.firstSeq) return;  // switched chats meanwhile
      ref.current = prepend(ref.current, page.events, page.first_seq);
      setState(ref.current);
    } catch (e) {
      guard(e);
      return;
    } finally {
      loadingOlder.current = false;
    }
    if (more > 0) loadOlder(more - 1);
  }, [sid, guard]);

  const lastSid = useRef(sid);
  useEffect(() => {
    // write the hash only when the app itself changed sid, never with a stale value on mount
    if (sid !== lastSid.current && location.hash.slice(1) !== sid) location.hash = sid;
    lastSid.current = sid;
    ref.current = initialState();
    setState(ref.current);
    if (!sid) return;
    const apply = (ev: ServerEvent) => {
      ref.current = reduce(ref.current, ev);
      setState(ref.current);
      if (ev.type === "run_state" || ev.type === "snapshot" || ev.type === "session_title") refresh();
      if (ev.type === "run_state" && ["waiting_approval", "idle", "error"].includes(ev.state)) {
        alertUser(ref.current.title || "New chat", ev.state, notifyRef.current);
      }
    };
    let opened = false;
    const applyAll = (ev: ServerEvent) => {
      apply(ev);
      if (ev.type === "snapshot" && !opened) { opened = true; loadOlder(1); }  // 2 older pages before any scrolling
    };
    return subscribe(sid, () => ref.current.lastSeq, applyAll, setConn, onLogout);
  }, [sid, refresh, onLogout, loadOlder]);

  const create = async () => {
    if (creatingRef.current) return;
    creatingRef.current = true;
    setCreating(true);
    try {
      const s = await api.newSession(profile);
      await refresh();
      pick(s.id);
      return s.id;
    } catch (e) { guard(e); } finally { creatingRef.current = false; setCreating(false); }
  };

  /** Hero composer / suggestion chips: start a session with the chosen profile, then send the first command. */
  const [first, setFirst] = useState<{ sid: string; text: string } | null>(null);
  const queued = useRef<File[]>([]);
  const start: Send = async (c) => {
    try {
      const id = await create();
      if (!id) return;
      if (c.type === "prompt") setFirst({ sid: id, text: c.text });  // show it at once, before the server echoes it
      const files = queued.current.splice(0);  // files picked on the home screen go up before the prompt
      for (const f of files) await api.upload(id, f.name, f);
      await api.command(id, c);
    } catch (e) { guard(e); }
  };

  const remove = async (id: string) => {
    if (confirm !== id) return setConfirm(id);  // no native confirm(): first click asks, second deletes
    setConfirm("");
    try {
      await api.deleteSession(id);
      if (id === sid) setSid("");
      await refresh();
    } catch (e) { guard(e); }
  };

  const menu = (
    <button className="ghost icon only-mobile" aria-label="Menu" aria-expanded={drawer} aria-controls="sidebar"
      onClick={() => setDrawer(true)}><IconMenu /></button>
  );

  return (
    <div className={`app ${drawer ? "drawer" : ""} ${folded ? "collapsed" : ""}`}>
      {(drawer || (sid && showFiles)) && (
        <div className="backdrop" aria-hidden="true" onClick={() => (drawer ? setDrawer(false) : setShowFiles(false))} />
      )}
      <Sidebar rail={rail} toggleCollapsed={toggleCollapsed} sid={sid} page={page} pick={pick} open={open} setPreview={setPreview}
        sessions={sessions} loaded={loaded} confirm={confirm} setConfirm={setConfirm} remove={remove} theme={theme} onTheme={onTheme} onLogout={onLogout} />
      {sid ? (
        <>
          <Chat onOlder={() => loadOlder()} sid={sid} created={sessions.find((x) => x.id === sid)?.created} state={state} conn={conn} onError={guard} onToggleFiles={() => { setFilesFocus(undefined); setShowFiles(!showFiles); }} filesOpen={showFiles}
            onOpenFile={(p) => { setFilesFocus(p); setShowFiles(true); }} onPreviewFile={setPreview}
            notify={notify} onToggleNotify={toggleNotify} menuButton={menu}
            firstPrompt={first?.sid === sid ? first.text : undefined} />
          {preview ? (
            // one side panel: with a preview open, Files is a list inside it (opened from its header)
            <Preview sid={sid} path={preview} writes={writes} onError={guard} onClose={() => setPreview(undefined)}
              filesOpen={showFiles} onToggleFiles={() => setShowFiles(!showFiles)}>
              {showFiles && <Files sid={sid} onError={guard} focus={preview} onPreview={(p) => { setPreview(p); setShowFiles(false); }} onClose={() => setShowFiles(false)} />}
            </Preview>
          ) : showFiles && <Files sid={sid} onError={guard} focus={filesFocus} onPreview={(p) => { setPreview(p); setShowFiles(false); }} onClose={() => setShowFiles(false)} />}
        </>
      ) : page === "memory" ? <Memory onError={guard} menuButton={menu} />
        : page === "files" ? (
          <>
            <FilesPage onError={guard} focus={preview} onPreview={setPreview} menuButton={menu} />
            {preview && <Preview sid="" path={preview} writes={0} onError={guard} onClose={() => setPreview(undefined)} />}
          </>
        )
        : page === "apps" ? <Apps onError={guard} menuButton={menu} />
        : page === "admin" ? <Admin onError={guard} menuButton={menu} />
        : page === "persona" ? <Persona onError={guard} menuButton={menu} profiles={profiles} models={models} /> : (
        <main className="home">
          <header className="home-head">{menu}<span className="brand only-mobile"><PixelAgent size={22} />Simp</span></header>
          <div className="home-hero">
            <Mascot3D size={112} fit className="hero-face" working={creating} mood={hello ? "done" : "idle"} />
            <h1>{greeting()}</h1>
            <Composer busy={false} send={start} variant="hero" prefill={prefill} onQueueFiles={(fs) => queued.current.push(...fs)} disabled={creating} tools={profiles.length > 0 && (
              <ModelPicker value={profile} options={profiles} labels={models} onChange={setProfile} effort />
            )} />
            <ul className="suggestions" aria-label="Suggestions">
              {SUGGESTIONS.map(({ text, fill, icon }) => (
                <li key={text}>
                  <button className="suggestion" disabled={creating} onClick={() => setPrefill((p) => ({ text: fill, n: (p?.n ?? 0) + 1 }))}>
                    {icon}<span>{text}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        </main>
      )}
    </div>
  );
}

const fmt = (x: number) => x.toLocaleString("en-US");
/** 3,580 -> 3.6k, 5,200,000 -> 5.2M; numbers under 1,000 stay exact */
const short = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const fmtShort = (x: number) => short.format(x).replace("K", "k");

/** Sidebar footer: avatar + username; opens a menu with the theme toggle and Sign out. */
/** Account deletion: the user types their email by hand (no paste), so a stray click or a bot can't do it. */
function DeleteAccount({ email, onCancel, onDone }: { email: string; onCancel: () => void; onDone: () => void }) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const ok = email !== "" && typed.trim().toLowerCase() === email.toLowerCase();
  const submit = async () => {
    if (!ok || busy) return;
    setBusy(true); setErr("");
    try { await api.deleteAccount(typed.trim()); onDone(); }
    catch { setErr("Could not delete the account. Try again."); setBusy(false); }
  };
  return (
    <div className="confirm-overlay" onClick={(e) => { if (e.target === e.currentTarget && !busy) onCancel(); }}>
      <div className="confirm-box" role="dialog" aria-modal="true" aria-labelledby="del-title"
        onKeyDown={(e) => { if (e.key === "Escape" && !busy) onCancel(); }}>
        <h2 id="del-title">Delete account</h2>
        <p>This permanently deletes your chats, files, memory and connected apps. It cannot be undone.</p>
        <label htmlFor="del-email">Type <b>{email}</b> to confirm</label>
        <input id="del-email" autoFocus autoComplete="off" spellCheck={false} value={typed} disabled={busy}
          onChange={(e) => setTyped(e.target.value)} onPaste={(e) => e.preventDefault()} onDrop={(e) => e.preventDefault()}
          onKeyDown={(e) => { if (e.key === "Enter") submit(); }} />
        {err && <p className="confirm-err" role="alert">{err}</p>}
        <div className="confirm-actions">
          <button className="ghost" onClick={onCancel} disabled={busy}>Cancel</button>
          <button className="danger" onClick={submit} disabled={!ok || busy}>{busy ? "Deleting…" : "Delete forever"}</button>
        </div>
      </div>
    </div>
  );
}

function AccountMenu({ theme, onTheme, onLogout, onAdmin }: { theme: string; onTheme: () => void; onLogout: () => void; onAdmin: () => void }) {
  const [isAdmin, setIsAdmin] = useState(false);
  useEffect(() => { admin.me().then(setIsAdmin).catch(() => {}); }, []);  // the link only; the server checks every call
  const [name, setName] = useState("");
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [shareLoc, setShareLoc] = useState(() => sharedLocation() !== null);
  const [locNote, setLocNote] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [points, setPoints] = useState<{ left: number; granted: number } | null>(null);
  useEffect(() => {  // points shown under the name: on load, every minute, and when the menu opens
    const load = () => api.usage().then((u) => setPoints(u.billing_enabled ? { left: u.points_balance ?? 0, granted: u.points_granted ?? 0 } : null)).catch(() => {});
    load();
    const t = setInterval(load, 60000);
    return () => clearInterval(t);
  }, [open]);
  useEffect(() => { api.me().then((m) => setName(m.name)).catch(() => {}); }, []);
  const toggleLocation = () => {
    setLocNote("");
    if (shareLoc) { saveLocation(null); setShareLoc(false); return; }
    setShareLoc(true);
    requestLocation().then(saveLocation)
      .catch((e: Error) => { saveLocation(null); setShareLoc(false); setLocNote(e.message); });
  };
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
    if (e.key === "Escape" && open) { e.stopPropagation(); close(); return; }
    if (!open || !["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const list = items();
    const i = list.indexOf(document.activeElement as HTMLButtonElement);
    const next = e.key === "Home" ? 0 : e.key === "End" ? list.length - 1
      : (i + (e.key === "ArrowDown" ? 1 : -1) + list.length) % list.length;
    list[next]?.focus();
  };
  return (
    <div className="account" ref={root} onKeyDown={onKey}
      onBlur={(e) => { if (open && !root.current?.contains(e.relatedTarget as Node)) setOpen(false); }}>
      {open && (
        <div className="menu up" role="menu" aria-label="Account">
          <button role="menuitem" tabIndex={-1} onClick={() => { onTheme(); close(); }}>
            {theme === "dark" ? <IconSun size={16} /> : <IconMoon size={16} />}<span>{theme === "dark" ? "Light" : "Dark"} theme</span>
          </button>
          <button role="menuitemcheckbox" aria-checked={shareLoc} tabIndex={-1} onClick={toggleLocation}
            title="Sends an approximate location (~10 km) with new sessions only, so the agent knows roughly where you are">
            <span aria-hidden="true">{shareLoc ? <IconCheck size={16} /> : <span style={{ width: 16, display: "inline-block" }} />}</span>
            <span>Share location</span>
          </button>
          {locNote && <div className="menu-note" role="status">{locNote}</div>}
          {isAdmin && <button role="menuitem" tabIndex={-1} onClick={() => { onAdmin(); close(); }}>
            <IconChart size={16} /><span>Admin</span></button>}
          <button role="menuitem" tabIndex={-1} onClick={() => api.logout().catch(() => {}).finally(onLogout)}>
            <IconLogout size={16} /><span>Sign out</span>
          </button>
          <button role="menuitem" tabIndex={-1} className="danger" onClick={() => { setDeleting(true); close(); }}>
            <IconTrash size={16} /><span>Delete account</span>
          </button>
        </div>
      )}
      {deleting && <DeleteAccount email={name} onCancel={() => setDeleting(false)} onDone={onLogout} />}
      <button ref={trigger} className="ghost item account-btn" aria-haspopup="menu" aria-expanded={open}
        aria-label={`Account${name ? `: ${name}` : ""}`} onClick={() => setOpen(!open)}>
        <span className="avatar" aria-hidden="true">{(name[0] ?? "?").toUpperCase()}</span>
        <span className="account-name">{name || "Account"}</span>
        {points && <span className={`account-pts ${points.left > 0 ? "" : "out"}`}>{points.left > 0 ? `${fmtShort(points.left)} pts` : "Out of points"}</span>}
      </button>
      {points && points.granted > 0 && (() => {
        const used = Math.min(1, Math.max(0, 1 - points.left / points.granted));
        return (
          <div className="credit-bar" role="meter" aria-label="Points used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(used * 100)}
            aria-valuetext={`${fmt(Math.max(0, points.left))} of ${fmt(points.granted)} points left`} title={`${fmt(Math.max(0, points.left))} of ${fmt(points.granted)} points left`}>
            <i className={used >= 1 ? "out" : used >= 0.8 ? "low" : ""} style={{ width: `${used * 100}%` }} />
          </div>
        );
      })()}
    </div>
  );
}

/** A system notification, only when the tab is hidden and the user turned it on. */
function alertUser(title: string, state: string, on: boolean) {
  if (!on || !document.hidden || typeof Notification === "undefined" || Notification.permission !== "granted") return;
  const body = state === "waiting_approval" ? "needs your approval" : state === "error" ? "run failed" : "run finished";
  try { new Notification(title, { body, tag: title }); } catch { /* some browsers only allow it from a service worker */ }
}
