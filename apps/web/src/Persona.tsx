import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, AuthError, type Outfit, type Persona as P } from "./api";
import { ModelPicker } from "./App";
import { errorText } from "./Chat";
import { IconBookmark, IconBookmarked, IconCheck, IconCompact, IconExpand, IconChevron, IconPlus, IconRedo, IconStop, IconTrash, IconWand, IconX } from "./icons";
import { Mascot3D, readPal, render, SKIN_VIEW } from "./Mascot3D";
import { combine, compilePaint, compileSkin, getPaint, getSkin, item, setSkin, type Paint, type Slot, type Wear } from "./skin";

type PSlot = Slot | "face";  // face paint is a slot too, but paint, not a 3D piece
const SLOTS: { slot: PSlot; label: string }[] = [{ slot: "hat", label: "Top" }, { slot: "bottom", label: "Bottom" }, { slot: "face", label: "Face" }];
const FIX_TRIES = 3;  // the model gets the check's error (with what it measured) back this many times
const IDEAS = ["a grumpy pirate", "a sleepy wizard", "a cheerful chef", "a cowboy"];

/** one line of the outfit chat; Simp's lines keep the pieces from before so they can be undone */
type Msg = { role: "user" | "simp"; text: string; img?: string; slots?: PSlot[]; after?: Partial<Record<PSlot, string>>; before?: Partial<Record<PSlot, string>>; undone?: boolean; failed?: boolean; version?: number };

type Step = { state: "waiting" | "designing" | "checking" | "fixing" | "done" | "failed"; note?: string; tries?: number };

/** a picture shrunk to fit in 512px, as a JPEG data URL (small enough to send to the model) */
async function shrink(file: File): Promise<string> {
  const img = await createImageBitmap(file), k = Math.min(1, 512 / Math.max(img.width, img.height));
  const cv = document.createElement("canvas"); cv.width = Math.round(img.width * k); cv.height = Math.round(img.height * k);
  const ctx = cv.getContext("2d")!; ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, cv.width, cv.height); ctx.drawImage(img, 0, 0, cv.width, cv.height);
  return cv.toDataURL("image/jpeg", 0.85);
}

/** A slot's code as a standalone object (checked + baked into its own grid), or its error. */
function tryCompile(code: string | undefined, slot: Slot): { wear: Wear | null; err: string } {
  if (!code) return { wear: null, err: "" };
  try { return { wear: item(code, slot), err: "" }; } catch (e) { return { wear: null, err: (e as Error).message }; }
}
function tryPaint(code: string | undefined): { paint: Paint | null; err: string } {
  if (!code) return { paint: null, err: "" };
  try { return { paint: compilePaint(code), err: "" }; } catch (e) { return { paint: null, err: (e as Error).message }; }
}
const check = (code: string, slot: PSlot) => {
  try { if (slot === "face") compilePaint(code); else item(code, slot); return ""; } catch (e) { return (e as Error).message; }
};

/** value, but only after it stopped changing for ms (hand edits in a code box rebake once, not per keystroke) */
function useSettled<T>(value: T, ms = 500): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    if (!v || !value) { setV(value); return; }  // appearing or clearing: at once; only edits to existing code wait
    const t = setTimeout(() => setV(value), ms); return () => clearTimeout(t);
  }, [value, ms]);  // eslint-disable-line react-hooks/exhaustive-deps
  return v;
}

/** Camera for one piece shown alone: centered on its box, zoomed so it fills the frame while turning. */
function framing(wear: Wear): { view: number; cy: number } {
  const b = wear.boxes!, lo = [0, 1, 2].map((k) => Math.min(...b.map((x) => x.lo[k]))), hi = [0, 1, 2].map((k) => Math.max(...b.map((x) => x.hi[k])));
  // boxes carry 0.2 of padding per side (for safe marching): take it off to frame what is really drawn
  const pad = 0.18, w = Math.max(...[0, 2].map((k) => Math.max(Math.abs(lo[k] + pad), Math.abs(hi[k] - pad)))), h = (hi[1] - lo[1]) / 2 - pad;
  return { cy: (lo[1] + hi[1]) / 2, view: Math.max(0.35, Math.min(2, Math.max(w, h) * 1.08)) };  // w: the farthest it reaches while turning
}
const MAX_OUTFITS = 10;  // per kind (outfits, hats, bottoms); matches the server
const KINDS = [["all", "All"], ["outfit", "Outfits"], ["hat", "Tops"], ["bottom", "Bottoms"], ["face", "Faces"]] as const;
const NOUN: Record<PSlot, string> = { hat: "top", bottom: "bottom", face: "face paint" };
/** faint outline of what goes in an empty slot */
function SlotShape({ slot, size = 48 }: { slot: PSlot; size?: number }) {
  return (
    <svg width={size} height={(size * 40) / 48} viewBox="0 0 48 40" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round">
      {slot === "face" ? <><circle cx="24" cy="20" r="14" /><path d="M17 19l2-2 2 2M27 19l2-2 2 2" /></>
        : slot === "hat" ? <><path d="M14 26c0-9 4.5-16 10-16s10 7 10 16" /><path d="M6 27c4 3 32 3 36 0" /></>
        : <path d="M15 8h18l7 24c-10 3-22 3-32 0z" />}
    </svg>
  );
}
const KIND_ONE: Record<Outfit["kind"], string> = { outfit: "Outfit", hat: "Top", bottom: "Bottom", face: "Face paint" };
const sameAs = (o: Outfit, d: P) => o.kind === "outfit"
  ? o.hat === (d.hat ?? "") && o.bottom === (d.bottom ?? "") && (o.face ?? "") === (d.face ?? "")
  : (o[o.kind] ?? "") === (d[o.kind] ?? "");

/** A collection card's picture: Simp wearing that outfit, drawn once (no animation, baked lazily when visible). */
function OutfitThumb({ o }: { o: Outfit }) {
  const cv = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = cv.current, ctx = c?.getContext("2d");
    if (!c || !ctx) return;
    const draw = () => {
      if (o.kind === "face") { render(ctx, 96, readPal(), 0.35, 0.1, 0, 0, 0, { paint: tryPaint(o.face).paint }); return; }  // the bare head, painted
      if (o.kind === "hat" || o.kind === "bottom") {  // a single piece: shown alone, like on the stage
        const w = tryCompile(o.kind === "hat" ? o.hat : o.bottom, o.kind).wear;
        if (w) { const f = framing(w); render(ctx, 96, readPal(), 0.5, 0.35, 0, 0, 0, {}, w, true, f.view, f.cy); }
        return;
      }
      const w = combine([tryCompile(o.hat, "hat").wear, tryCompile(o.bottom, "bottom").wear]);
      render(ctx, 96, readPal(), 0.35, 0.15, 0, 0, 0, { paint: tryPaint(o.face).paint }, w);
    };
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { io.disconnect(); setTimeout(draw, 0); } });
    io.observe(c);
    return () => io.disconnect();
  }, [o]);
  return <canvas ref={cv} width={96} height={96} aria-hidden="true" />;
}

/** One outfit object on its own (no head), slowly turning, in the same pixel style. */
function ItemView({ wear }: { wear: Wear }) {
  const cv = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const ctx = cv.current?.getContext("2d");
    if (!ctx) return;
    const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches, pal = readPal(), N = 64;
    // frame the object itself: centered on its box, zoomed so its widest extent fits while it turns
    const { view, cy } = framing(wear);
    let raf = 0, last = -1;
    const frame = (t: number) => {
      const yaw = reduce ? 0.5 : Math.round((t / 1000) * 0.8 * 40) / 40;  // turn in small steps: re-render ~20x/s
      if (yaw !== last) { last = yaw; render(ctx, N, pal, yaw, 0.35, 0, 0, 0, {}, wear, true, view, cy); }
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, [wear]);
  return (
    <canvas className="persona-item" ref={cv} width={64} height={64} aria-hidden="true" />
  );
}

/** The bare head with a face paint, turning a little side to side so the marks read on the curve. */
function FaceView({ paint }: { paint: Paint }) {
  const cv = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const ctx = cv.current?.getContext("2d");
    if (!ctx) return;
    const pal = readPal();
    let raf = 0, last = -1;
    const frame = (t: number) => {
      const yaw = Math.round(Math.sin(t / 1400) * 0.5 * 40) / 40;
      if (yaw !== last) { last = yaw; render(ctx, 64, pal, yaw, 0.1, 0, 0, 0, { paint }); }
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, [paint]);
  return <canvas className="persona-item" ref={cv} width={64} height={64} aria-hidden="true" />;
}

/** Persona: the user writes the personality; a model draws the outfit one slot at a time (hat, then bottom). */
export function Persona({ onError, menuButton, profiles, models }: {
  onError: (e: unknown) => void; menuButton: React.ReactNode; profiles: string[]; models: Record<string, string>;
}) {
  const [saved, setSaved] = useState<P | null>(null);
  const [draft, setDraft] = useState<P>({});
  const [profile, setProfile] = useState("");
  const [steps, setSteps] = useState<Partial<Record<PSlot, Step>>>({});
  const [error, setError] = useState("");
  const [routing, setRouting] = useState(false);  // the model is reading the chat message to pick the pieces
  const busy = routing || Object.values(steps).some((s) => s && !["done", "failed"].includes(s.state));
  const abort = useRef<AbortController | null>(null);
  const stopNow = () => abort.current?.abort();
  const fail = useCallback((e: unknown) => { onError(e); if (!(e instanceof AuthError)) setError(errorText(e)); }, [onError]);

  useEffect(() => {
    api.persona().then((p) => { setSaved(p); setDraft(p); }, fail);  // the model starts on the server's default, not an old pick
  }, [fail]);
  useEffect(() => { if (!profile && profiles.length) setProfile(profiles[0]); }, [profiles, profile]);
  useEffect(() => () => abort.current?.abort(), []);

  // each slot is its own object (baked alone); "assemble" then merges them into one grid Simp wears
  // removing a piece shows at once; only edits to existing code wait to settle
  const hatSettled = useSettled(draft.hat), bottomSettled = useSettled(draft.bottom);
  const hatCode = draft.hat ? hatSettled : "", bottomCode = draft.bottom ? bottomSettled : "";
  const hat = useMemo(() => tryCompile(hatCode, "hat"), [hatCode]);
  const bottom = useMemo(() => tryCompile(bottomCode, "bottom"), [bottomCode]);
  const faceSettled = useSettled(draft.face), faceCode = draft.face ? faceSettled : "";
  const face = useMemo(() => tryPaint(faceCode), [faceCode]);
  const compiled: Record<PSlot, { wear?: Wear | null; paint?: Paint | null; err: string }> = { hat, bottom, face };
  const [wear, setWear] = useState<Wear | null>(null);
  const [assembling, setAssembling] = useState(false);
  const shown = saved === null || (!wear && assembling && (draft.hat || draft.bottom)) ? getSkin() : wear;  // until the persona loads: what Simp already wears in the app
  useEffect(() => {
    setAssembling(true);
    const t = setTimeout(() => { { const w = combine([hat.wear, bottom.wear]); setWear(() => w); }; setAssembling(false); }, 30);  // let "Assembling…" paint
    return () => clearTimeout(t);
  }, [hat.wear, bottom.wear]);

  // the collection: saved outfits to pick from
  const [outfits, setOutfits] = useState<Outfit[] | null>(null);
  const [confirmDel, setConfirmDel] = useState("");
  useEffect(() => { api.outfits().then(setOutfits, fail); }, [fail]);
  const [kind, setKind] = useState<(typeof KINDS)[number][0]>("all");
  const [drawer, setDrawer] = useState(false);
  const closeRef = useRef<HTMLButtonElement>(null);
  const openDrawer = (k: (typeof KINDS)[number][0]) => { setPicker(null); setFullNote(null); setKind(k); setDrawer(true); };
  // quick picker on a piece card: saved pieces of that slot (alone or from a saved outfit), one per distinct code
  const [picker, setPicker] = useState<PSlot | null>(null);
  const pieces = (slot: PSlot): Outfit[] => {
    const seen = new Set<string>();
    return (outfits ?? []).filter((o) => (o.kind === slot || o.kind === "outfit") && o[slot]).filter((o) => !seen.has(o[slot]!) && !!seen.add(o[slot]!))
      .map((o) => ({ ...o, kind: slot, hat: slot === "hat" ? o.hat : "", bottom: slot === "bottom" ? o.bottom : "", face: slot === "face" ? o.face : "" }));
  };
  useEffect(() => {
    if (!picker) return;
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !(e.target as Element).closest?.(".persona-picker, .persona-piece-pic")) setPicker(null);
    };
    addEventListener("keydown", close); addEventListener("pointerdown", close);
    return () => { removeEventListener("keydown", close); removeEventListener("pointerdown", close); };
  }, [picker]);
  useEffect(() => {
    if (!drawer) return;
    closeRef.current?.focus();
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setDrawer(false); };
    addEventListener("keydown", esc);
    return () => removeEventListener("keydown", esc);
  }, [drawer]);
  const has = (k: Outfit["kind"]) => !!outfits?.some((o) => o.kind === k && sameAs(o, draft));
  const inCollection = has("outfit");
  const count = (k: Outfit["kind"]) => (outfits ?? []).filter((o) => o.kind === k).length;
  const full = (k: Outfit["kind"]) => count(k) >= MAX_OUTFITS;
  // a piece that can't be saved because its kind is full: the drawer opens on that kind and says why
  const [fullNote, setFullNote] = useState<PSlot | null>(null);
  useEffect(() => { if (fullNote && !full(fullNote)) setFullNote(null); });  // room was made: drop the note
  /** save the whole outfit, or one piece of it (hat / bottom) on its own */
  const keep = async (k: Outfit["kind"] = "outfit") => {
    try {
      const base = draft.name || draft.description?.slice(0, 30) || "Outfit";
      const one = (s: PSlot) => (k === "outfit" || k === s ? draft[s] ?? "" : "");
      const o = { kind: k, name: k === "outfit" ? base.slice(0, 40) : `${base.slice(0, 30)} ${k === "hat" ? "top" : k}`,
        description: draft.description ?? "", hat: one("hat"), bottom: one("bottom"), face: one("face") };
      const { id } = await api.addOutfit(o);
      setOutfits((xs) => [{ ...o, id, created: Date.now() / 1000 }, ...(xs ?? [])]);
    } catch (e) { fail(e); }
  };
  // an outfit replaces both slots; a piece replaces only its own, so pieces mix and match
  const wearOutfit = (o: Outfit) => {
    setDraft((d) => o.kind === "outfit" ? { ...d, description: o.description, hat: o.hat, bottom: o.bottom, face: o.face ?? "" }
      : { ...d, [o.kind]: o[o.kind] ?? "" });
    setSteps((x) => (o.kind === "outfit" ? {} : { ...x, [o.kind]: undefined }));
  };
  const removeOutfit = async (id: string) => {
    if (confirmDel !== id) return setConfirmDel(id);
    setConfirmDel("");
    try { await api.deleteOutfit(id); setOutfits((xs) => (xs ?? []).filter((o) => o.id !== id)); } catch (e) { fail(e); }
  };

  const setStep = (slot: PSlot, s: Step) => setSteps((x) => ({ ...x, [slot]: s }));

  /** Design one slot: ask, check in the page, send problems back, until it passes or tries run out. */
  const [refImg, setRefImg] = useState("");  // a reference picture for the model (data URL), not saved
  const imgPicker = useRef<HTMLInputElement>(null);
  // the outfit chat: lives only while the page is open (pieces are kept with Save / the collection)
  const [msgs, setMsgs] = useState<Msg[]>([]);
  // versions of the whole outfit in this chat: the one before the first message, then one per change; click to go back
  type Look = { hat: string; bottom: string; face: string };
  const [looks, setLooks] = useState<Look[]>([]);
  const lookOf = (d: P): Look => ({ hat: d.hat ?? "", bottom: d.bottom ?? "", face: d.face ?? "" });
  const nowLook = JSON.stringify(lookOf(draft));
  const goLook = (l: Look) => { setDraft((d) => ({ ...d, ...l })); setSteps({}); };
  const [input, setInput] = useState("");
  const [chatOpen, setChatOpen] = useState(false);
  // the chat opens with the first message, over the form
  const thread = useRef<HTMLDivElement>(null);
  useEffect(() => { thread.current?.scrollTo({ top: thread.current.scrollHeight }); }, [msgs, routing]);

  // each piece's chat with the model, oldest first, sent as real turns so a prompt cache serves the earlier ones;
  // the first turn's text is rebuilt by the server from the description (user: "")
  const routeTurns = useRef<{ user: string; reply: string }[]>([]);  // the router's chat: what was asked, what it chose
  const hist = useRef<Partial<Record<PSlot, { user: string; code: string; other?: string; desc?: string }[]>>>({});
  const design = async (slot: PSlot, other: string, signal: AbortSignal, description: string, edit: string, base: string, restart = false): Promise<string> => {
    let h = hist.current[slot] ?? [];
    // a new chat for this piece from the code it has now: picked from a version or the collection, or a restyle
    // (the model still sees the piece, so it keeps what the request does not touch, without the old turns pulling back)
    if (edit && (restart || h[h.length - 1]?.code !== base)) h = [{ user: "", code: base, other, desc: description }];
    let req: { code?: string; error?: string; edit?: string; history?: { user: string; code: string; other?: string; desc?: string }[] } = edit ? { code: base, edit, history: h } : {};
    let last = "";
    for (let i = 0; i <= FIX_TRIES; i++) {
      setStep(slot, { state: i ? "fixing" : "designing", tries: i, note: req.error });
      const { code } = await api.generatePersona({ description, profile, slot, other, image: refImg || undefined, ...req }, signal);
      if (signal.aborted) throw new DOMException("stopped", "AbortError");
      last = code ?? "";
      setDraft((d) => ({ ...d, [slot]: last }));  // show every attempt in the preview, good or not
      setStep(slot, { state: "checking", tries: i });
      const err = check(last, slot);
      if (!err) {
        setStep(slot, { state: "done", tries: i });
        // keep the first turn and the last few: a short history keeps requests small, the first turn keeps the look
        // the first turn keeps the other pieces it was drawn next to, so it stays byte-identical (prompt cache)
        const next = edit ? [...h, { user: edit, code: last }] : [{ user: "", code: last, other, desc: description }];
        hist.current[slot] = next.length > 5 ? [next[0], ...next.slice(-4)] : next;
        return last;
      }
      req = { ...req, code: last, error: err };
    }
    setStep(slot, { state: "failed", note: req.error });
    return last;
  };

  /** draw (or, with edit, change) these pieces one after the other; returns the new code per piece */
  const run = async (todo: PSlot[], description: string, edit: string, ctl: AbortController, restart = false) => {
    setSteps((x) => ({ ...x, ...Object.fromEntries(todo.map((s) => [s, { state: "waiting" } as Step])) }));
    // each piece sees the 3D pieces already there (drawn in this run, or kept), so the bottom matches the top
    const have: Partial<Record<PSlot, string>> = { hat: draft.hat ?? "", bottom: draft.bottom ?? "" };
    if (!edit) for (const k of ["hat", "bottom"] as const) if (todo.includes(k)) have[k] = "";
    const out: Partial<Record<PSlot, string>> = {};
    for (const slot of todo) {
      const other = (["hat", "bottom"] as const).filter((k) => k !== slot && have[k])
        .map((k) => `// the ${k === "hat" ? "top" : "bottom"}:\n${have[k]}`).join("\n\n");
      const e = draft[slot] ? edit : "";  // a piece not worn yet is drawn new
      out[slot] = await design(slot, other, ctl.signal, description, e, draft[slot] ?? "", restart && !!draft[slot]);
      if (slot !== "face") have[slot] = out[slot];
    }
    return out;
  };

  const stopped = (ctl: AbortController, e: unknown) => {
    if (ctl.signal.aborted) {  // stopped by the user: slots not finished go back to how they were, no error shown
      setSteps((x) => Object.fromEntries(Object.entries(x).map(([k, s]) => [k, s && !["done", "failed"].includes(s.state) ? undefined : s])));
      return true;
    }
    fail(e);
    setSteps((x) => Object.fromEntries(Object.entries(x).map(([k, s]) => [k, s && !["done", "failed"].includes(s.state) ? { state: "failed", note: errorText(e) } : s])));
    return false;
  };

  /** one chat turn: the model picks the pieces the message is about, then they are drawn or changed */
  const send = async (typed?: string) => {
    const text = (typed ?? input).trim();
    if ((!text && !refImg) || !profile || busy) return;
    setInput(""); setError(""); setChatOpen(true);
    abort.current?.abort();
    const ctl = new AbortController();
    abort.current = ctl;
    const worn = SLOTS.map((x) => x.slot).filter((x) => draft[x]);
    const history = msgs.filter((m) => m.role === "user").map((m) => m.text);
    const message = text || "Like the picture.";
    setMsgs((m) => [...m, { role: "user", text: message, img: refImg || undefined }]);
    if (!looks.length && worn.length) setLooks([lookOf(draft)]);  // version 1: how Simp looked before the chat
    try {
      setRouting(true);
      const r = worn.length ? await api.routePersona({ message, turns: routeTurns.current.slice(-10), have: worn, profile }, ctl.signal)
        : { pieces: SLOTS.map((x) => x.slot), fresh: true, reply: "" };
      setRouting(false);
      if (worn.length) routeTurns.current.push({ user: message, reply: JSON.stringify(r) });  // the router's own chat
      const before = Object.fromEntries(r.pieces.map((x) => [x, draft[x] ?? ""]));
      // a new look replaces the description; redrawing some pieces in another style adds the request to it
      const whole = r.fresh && r.pieces.length === SLOTS.length;
      const base = draft.description?.trim() || history[0] || "";
      const description = whole || !base ? message : r.fresh ? `${base}\n${message}` : base;
      if (whole) setDraft((d) => ({ ...d, description: message }));
      // a whole new look is drawn from scratch; a restyle of some pieces edits them from what they are now
      const after = await run(r.pieces, whole ? message : description, whole ? "" : message, ctl, r.fresh && !whole);
      setRefImg("");
      const what = r.pieces.map((x) => NOUN[x]).join(", ");
      const look = { ...lookOf(draft), ...after } as Look;
      setLooks((ls) => [...(ls.length || !worn.length ? ls : [lookOf(draft)]), look]);
      setMsgs((m) => [...m, { role: "simp", text: r.reply || (r.fresh ? `Drew the ${what}.` : `Changed the ${what}.`), slots: r.pieces, before, after, version: (looks.length || (worn.length ? 1 : 0)) + 1 }]);
    } catch (e) {
      setRouting(false);
      if (!stopped(ctl, e)) setMsgs((m) => [...m, { role: "simp", text: `Couldn't draw that: ${errorText(e)}`, failed: true }]);
    }
  };

  /** draw one piece again from the outfit's description (the Redo button on a piece) */
  const redo = async (slot: PSlot) => {
    if (!profile || busy || !draft.description?.trim()) return;
    setError("");
    abort.current?.abort();
    const ctl = new AbortController();
    abort.current = ctl;
    try { await run([slot], draft.description, "", ctl); } catch (e) { stopped(ctl, e); }
  };


  // the button shows the state: "Saved" while nothing changed, "Save persona" after a change, "Saving…" in between
  const [saving, setSaving] = useState(false);
  const save = async () => {
    setSaving(true);
    try {
      const p = { ...draft, profile };
      await api.savePersona(p);
      setSaved(p);
      setSkin(wear, face.paint);
    } catch (e) { fail(e); }
    setSaving(false);
  };
  // what Simp is (name, personality, outfit pieces); the outfit prompt is only a tool to make pieces, so typing it is not a change
  const norm = (x: P) => JSON.stringify([x.name ?? "", x.instruction ?? "", x.hat ?? "", x.bottom ?? "", x.face ?? ""]);
  const dirty = saved !== null && norm(saved) !== norm(draft);
  const set = (k: keyof P) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setDraft((d) => ({ ...d, [k]: e.target.value }));

  const worn = () => SLOTS.some((x) => draft[x.slot]);
  /** send the user to where they type: the open chat if there is one, else the Outfit prompt */
  const toPrompt = () => {
    if (msgs.length) setChatOpen(true);
    setTimeout(() => {
      const ta = [...document.querySelectorAll<HTMLTextAreaElement>('textarea[aria-label="Message about the outfit"]')].pop();
      ta?.scrollIntoView({ block: "center", behavior: "smooth" });
      ta?.focus({ preventScroll: true });
    });
  };
  const canSave = !busy && !assembling && !hat.err && !bottom.err && !face.err;
  const clearSlot = (slot: PSlot) => { setDraft((d) => ({ ...d, [slot]: "" })); setSteps((x) => ({ ...x, [slot]: undefined })); };

  return (
    <main className="memory persona">
      <header className="home-head">{menuButton}</header>
      <div className="memory-body">
        <h1 className="page-title">Persona</h1>
        <div className="persona-lede-row">
          <p className="muted persona-lede">Choose Simp's personality and how it looks.</p>
          <button className={`primary persona-save-btn ${dirty ? "" : "saved"}`} disabled={!dirty || !canSave || saving} onClick={save} aria-live="polite">
            {saving ? "Saving…" : dirty ? "Save persona" : "Saved"}</button>
        </div>
        <div className="persona-grid">
          <div className="persona-side">
          <section className="persona-stage" aria-label="Preview">
            {/* fit backs the camera off SKIN_VIEW times when dressed: bare, draw at 1/SKIN_VIEW the size so the head stays the same */}
            <div className="persona-simp"><Mascot3D size={shown ? 240 : 240 / SKIN_VIEW} pixels={56} fit skin={shown} paint={saved === null ? getPaint() : face.paint} working={busy} onSkinError={(m) => setError(m)} /></div>
            <p className="persona-name">{draft.name || "Simp"}</p>
            {looks.length > 1 && (
              <div className="persona-versions">
                <span className="muted small">Versions · click one to go back</span>
                <ul>{looks.map((l, i) => {
                  const on = JSON.stringify(l) === nowLook;
                  return (
                    <li key={i}><button className={`ghost ${on ? "on" : ""}`} aria-pressed={on} disabled={busy} onClick={() => goLook(l)} title={`Version ${i + 1}`}>
                      {i + 1}</button></li>
                  );
                })}</ul>
              </div>
            )}
            <ul className="persona-items" aria-label="What Simp is wearing">
              {SLOTS.map(({ slot, label }) => {
                const st = steps[slot], c = compiled[slot], code = draft[slot];
                const state = st?.state ?? (code ? (c.err ? "failed" : "done") : undefined);
                const working = !!state && !["done", "failed"].includes(state);
                const note = st?.note || (state === "failed" ? c.err : "");
                return (
                  <li key={slot} className={`persona-piece picked ${state ?? "empty"}`}>
                    {outfits && <span className={`persona-count ${full(slot) ? "full" : ""}`} title={`${count(slot)} of ${MAX_OUTFITS} ${NOUN[slot]}s saved`}>{count(slot)}/{MAX_OUTFITS}</span>}
                    <button className="ghost persona-piece-pic" disabled={working} aria-label={`Change ${label}`} title="Change from collection"
                      aria-expanded={picker === slot} aria-haspopup="dialog" onClick={() => setPicker((x) => (x === slot ? null : slot))}>
                      {working && (c.wear || c.paint) && <span className="persona-piece-busy" aria-hidden="true"><span className="persona-dot" /></span>}
                      {c.wear ? <ItemView wear={c.wear} /> : c.paint ? <FaceView paint={c.paint} /> : <span className="persona-piece-empty" aria-hidden="true">{working ? <span className="persona-dot" /> : <SlotShape slot={slot} />}</span>}
                    </button>
                    {picker === slot && (
                      <div className="persona-picker" role="dialog" aria-label={`Choose a ${NOUN[slot]}`}>
                        <button className="ghost small persona-picker-all" onClick={() => openDrawer(slot)}>See all in collection</button>
                        {pieces(slot).length === 0
                          ? <p className="muted small">Saved {NOUN[slot]}s show up here.</p>
                          : <ul>{pieces(slot).map((o) => {
                              const on = (draft[slot] ?? "") === o[slot];
                              return (
                                <li key={o.id}>
                                  <button className={`ghost ${on ? "on" : ""}`} aria-pressed={on} title={o.name} disabled={busy}
                                    onClick={() => { wearOutfit(o); setPicker(null); }}><OutfitThumb o={o} /></button>
                                </li>
                              );
                            })}</ul>}
                      </div>
                    )}
                    <b className="small persona-piece-label">{label}</b>
                    {working ? <span className="persona-sr" role="status">{st?.tries ? `Fixing the ${NOUN[slot]} (${st.tries}/${FIX_TRIES})` : `Drawing the ${NOUN[slot]}`}</span>
                      : state === "failed" ? <span className="persona-note small" role="status" title={note}>Couldn't draw</span>
                      : null}
                    {/* always there (disabled while drawing), so the cards keep their height */}
                    <span className="persona-piece-acts">
                      {!code && <button className="ghost icon" aria-label={`Design a ${NOUN[slot]}`} title={`Design a ${NOUN[slot]}`} disabled={busy} onClick={toPrompt}><IconWand size={15} /></button>}
                      {code && draft.description?.trim() && <button className="ghost icon" aria-label={`Redo ${label}`} title="Redo" disabled={busy} onClick={() => redo(slot)}><IconRedo size={15} /></button>}
                      {code && <button className="ghost icon" aria-label={`Remove ${label}`} title="Remove" disabled={busy} onClick={() => clearSlot(slot)}><IconTrash size={15} /></button>}
                      {(c.wear || c.paint) && <button className="ghost icon" aria-label={has(slot) ? `${label} saved to collection` : `Save ${label} to collection`}
                        title={has(slot) ? "Saved to collection" : "Save to collection"} aria-pressed={has(slot)} disabled={busy || has(slot)} onClick={() => full(slot) ? (openDrawer(slot), setFullNote(slot)) : keep(slot)}>
                        {has(slot) ? <IconBookmarked size={15} /> : <IconBookmark size={15} />}</button>}
                    </span>
                  </li>
                );
              })}
            </ul>
            <button className="ghost bordered persona-keep" onClick={() => openDrawer("all")} aria-expanded={drawer} aria-controls="persona-drawer">
              Browse collection</button>
          </section>
          </div>

          <div className="persona-form">
            <section aria-labelledby="persona-who" className="persona-part">
              <h2 id="persona-who">Personality</h2>
              <label className="persona-label" htmlFor="persona-name">Name</label>
              <input id="persona-name" maxLength={24} value={draft.name ?? ""} onChange={set("name")} placeholder="Simp" />
              <label className="persona-label" htmlFor="persona-inst">How Simp talks</label>
              <textarea id="persona-inst" rows={3} maxLength={800} value={draft.instruction ?? ""} onChange={set("instruction")} aria-describedby="persona-inst-note"
                placeholder="Like a sleepy old wizard: slow, cozy, a little forgetful." />
              <p id="persona-inst-note" className="muted small persona-note-inline">Only changes the tone. What Simp can do stays the same.</p>
            </section>

            <section aria-labelledby="persona-look" className="persona-part">
              <div className="persona-look-head">
                <h2 id="persona-look">Outfit</h2>
                {msgs.length > 0 && !chatOpen && (
                  <button className="ghost small" disabled={busy} onClick={() => { setMsgs([]); setLooks([]); setInput(""); routeTurns.current = []; hist.current = {}; }}>Start over</button>
                )}
              </div>
              {msgs.length > 0 && !chatOpen && (
                // the chat folded down: the same window, showing only its title bar, last lines and input; click to unfold
                <button className="persona-peek" onClick={() => setChatOpen(true)} aria-label="Open the outfit chat">
                  <span className="persona-chat-head">
                    <span className="persona-chat-title"><b>Outfit chat</b><span className="muted small">{looks.length > 1 ? `${looks.length} versions` : "Pick up where you left off"}</span></span>
                    <span className="persona-peek-open" aria-hidden="true"><IconExpand size={16} /></span>
                  </span>
                  <span className="persona-peek-thread" aria-hidden="true">
                    {msgs.slice(-2).map((m, i) => <span key={i} className={`persona-msg ${m.role} ${m.failed ? "failed" : ""}`}>{m.version && <b className="persona-msg-v">v{m.version} · </b>}{m.text}</span>)}
                  </span>
                  <span className="persona-peek-input"><span className="muted">Tell Simp what to change…</span></span>
                </button>
              )}
              {msgs.length === 0 && <>
              {!worn() && <div className="persona-ideas" aria-label="Ideas">
                {IDEAS.map((t) => <button key={t} className="suggestion" disabled={busy} onClick={() => setInput(t)}>{t}</button>)}
              </div>}
                <div className="composer persona-composer">
                  <div className="composer-card expanded" onClick={(e) => { if (e.target === e.currentTarget) (e.currentTarget.querySelector("textarea") as HTMLTextAreaElement | null)?.focus(); }}>
                    {refImg && <ul className="attached" aria-label="Reference picture"><li className="pic"><img src={refImg} alt="Reference picture" />
                      <button type="button" className="ghost icon remove" aria-label="Remove the picture" title="Remove" disabled={busy} onClick={() => setRefImg("")}><IconX size={12} /></button></li></ul>}
                    <textarea aria-label="Message about the outfit" rows={2} maxLength={1000} value={input} disabled={busy} onChange={(e) => setInput(e.target.value)}
                      onPaste={async (e) => {  // a pasted picture becomes the reference picture
                        const f = [...e.clipboardData.files].find((x) => /^image\/(png|jpeg|webp|gif)$/.test(x.type));
                        if (!f) return;
                        e.preventDefault();
                        try { setRefImg(await shrink(f)); } catch { setError("that picture could not be read"); }
                      }}
                      placeholder={worn() ? "Tell Simp what to change…" : "Long pink hair with a purple wizard hat and a blue skirt"}
                      onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }} />
                    <div className="composer-bar">
                      <button type="button" className="round attach" aria-label="Add a reference picture" title="Add a reference picture"
                        disabled={busy} onClick={() => imgPicker.current?.click()}><IconPlus size={16} /></button>
                      <input ref={imgPicker} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={async (e) => {
                        const f = e.target.files?.[0]; e.target.value = "";
                        if (f) try { setRefImg(await shrink(f)); } catch { setError("that picture could not be read"); }
                      }} />
                      {profiles.length > 0 && <ModelPicker value={profile} options={profiles} labels={models} onChange={setProfile} />}
                      <span className="spacer" />
                      {busy ? <button className="persona-go stop" aria-label="Stop" title="Stop" onClick={stopNow}><IconStop size={16} /></button>
                        : <button className="persona-go" disabled={!(input.trim() || refImg) || !profile} onClick={() => send()} aria-label="Send" title="Send (Enter)">
                            <IconWand size={18} /></button>}
                    </div>
                  </div>
                </div>
              </>}
              {error && <div className="persona-error" role="alert"><p>{error}</p></div>}
            </section>

            {chatOpen && (
              <>
              <section className="persona-chatpanel" aria-label="Outfit chat">
                <div className="persona-chat-head">
                  <span className="persona-chat-title"><b>Outfit chat</b><span className="muted small">Only what you ask for changes</span></span>
                  <button className="ghost icon" aria-label="Fold the outfit chat" title="Fold" onClick={() => setChatOpen(false)}><IconCompact size={16} /></button>
                </div>
                <div className="persona-thread" ref={thread} aria-live="polite">
                  {msgs.length === 0 && <p className="muted small persona-chat-empty">{worn() ? "Tell Simp what to change, like \"make the hat red\", or describe a new look." : "Describe a look, or add a picture. Then keep chatting to change it."}</p>}
                  {msgs.map((m, i) => m.role === "user" ? (
                    <div key={i} className="persona-msg user">{m.img && <img src={m.img} alt="Reference picture" />}{m.text}</div>
                  ) : (
                    <div key={i} className={`persona-msg simp ${m.failed ? "failed" : ""}`}>
                      <span>{m.version && <b className="persona-msg-v">v{m.version} · </b>}{m.text}</span>
                    </div>
                  ))}
                  {busy && <div className="persona-msg simp muted"><span className="persona-dot" aria-hidden="true" /><span className="persona-sr">{routing ? "Reading your message" : "Drawing"}</span></div>}
                </div>
                <div className="composer persona-composer">
                  <div className="composer-card expanded" onClick={(e) => { if (e.target === e.currentTarget) (e.currentTarget.querySelector("textarea") as HTMLTextAreaElement | null)?.focus(); }}>
                    {refImg && <ul className="attached" aria-label="Reference picture"><li className="pic"><img src={refImg} alt="Reference picture" />
                      <button type="button" className="ghost icon remove" aria-label="Remove the picture" title="Remove" disabled={busy} onClick={() => setRefImg("")}><IconX size={12} /></button></li></ul>}
                    <textarea aria-label="Message about the outfit" rows={2} maxLength={1000} value={input} disabled={busy} onChange={(e) => setInput(e.target.value)}
                      onPaste={async (e) => {  // a pasted picture becomes the reference picture
                        const f = [...e.clipboardData.files].find((x) => /^image\/(png|jpeg|webp|gif)$/.test(x.type));
                        if (!f) return;
                        e.preventDefault();
                        try { setRefImg(await shrink(f)); } catch { setError("that picture could not be read"); }
                      }}
                      placeholder={worn() ? "Tell Simp what to change…" : "Long pink hair with a purple wizard hat and a blue skirt"}
                      onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }} />
                    <div className="composer-bar">
                      <button type="button" className="round attach" aria-label="Add a reference picture" title="Add a reference picture"
                        disabled={busy} onClick={() => imgPicker.current?.click()}><IconPlus size={16} /></button>
                      <input ref={imgPicker} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={async (e) => {
                        const f = e.target.files?.[0]; e.target.value = "";
                        if (f) try { setRefImg(await shrink(f)); } catch { setError("that picture could not be read"); }
                      }} />
                      {profiles.length > 0 && <ModelPicker value={profile} options={profiles} labels={models} onChange={setProfile} />}
                      <span className="spacer" />
                      {busy ? <button className="persona-go stop" aria-label="Stop" title="Stop" onClick={stopNow}><IconStop size={16} /></button>
                        : <button className="persona-go" disabled={!(input.trim() || refImg) || !profile} onClick={() => send()} aria-label="Send" title="Send (Enter)">
                            <IconWand size={18} /></button>}
                    </div>
                  </div>
                </div>
              </section>
              </>
            )}
          </div>
        </div>

      </div>

      {drawer && <div className="persona-scrim" aria-hidden="true" onClick={() => setDrawer(false)} />}
      {drawer && (
            <aside id="persona-drawer" className="persona-drawer" role="dialog" aria-modal="false" aria-labelledby="persona-coll">
              <div className="persona-coll-head">
                <h2 id="persona-coll">Collection</h2>
                {outfits && kind !== "all" && <span className="muted small">{count(kind)}/{MAX_OUTFITS}</span>}
                <span className="spacer" />
                <button ref={closeRef} className="ghost icon" aria-label="Close collection" title="Close (Esc)" onClick={() => setDrawer(false)}><IconX size={16} /></button>
              </div>
              {fullNote && (
                <p className="persona-full small" role="alert">You have {MAX_OUTFITS} {NOUN[fullNote]}s saved. Delete one below to save this {NOUN[fullNote]}.</p>
              )}
              {(hat.wear || bottom.wear || face.paint) && (
                <button className="ghost bordered persona-keep" disabled={busy || assembling || inCollection || full("outfit") || !!hat.err || !!bottom.err || !!face.err} onClick={() => keep()}>
                  {inCollection ? <><IconCheck size={14} /> Current outfit saved</> : full("outfit") ? `${MAX_OUTFITS} outfits saved. Delete one to save this.` : "Save current outfit"}</button>
              )}
              <div>
                {outfits && outfits.length > 0 && (
                  <div className="tabs persona-kinds" role="tablist" aria-label="Show">
                    {KINDS.map(([k, label]) => (
                      <button key={k} role="tab" aria-selected={kind === k} className="tab" onClick={() => setKind(k)}>{label}</button>
                    ))}
                  </div>
                )}
              </div>
              {outfits === null ? <p className="muted small">Loading…</p>
                : outfits.length === 0 ? <p className="muted small">Outfits and pieces you save show up here. Pick a top from one look and a bottom from another.</p>
                : !outfits.some((o) => kind === "all" || o.kind === kind) ? <p className="muted small">Nothing saved here yet.</p>
                : <ul className="outfit-grid">
                    {outfits.filter((o) => kind === "all" || o.kind === kind).map((o) => {
                      const worn = sameAs(o, draft);
                      return (
                        <li key={o.id} className={`outfit-card ${worn ? "worn" : ""}`}>
                          <button className="ghost outfit-pick" disabled={busy} onClick={() => wearOutfit(o)} title={o.description} aria-pressed={worn}>
                            <OutfitThumb o={o} />
                            <span className="outfit-name">{o.name}</span>
                            <span className="muted small">{KIND_ONE[o.kind]}{worn ? " · wearing" : ""}</span>
                          </button>
                          <button className={`ghost del ${confirmDel === o.id ? "confirm" : "icon"}`} aria-label={`Delete outfit ${o.name}`}
                            onClick={() => removeOutfit(o.id)} onBlur={() => setConfirmDel("")}>
                            {confirmDel === o.id ? "Delete?" : <IconTrash size={14} />}
                          </button>
                        </li>
                      );
                    })}
                  </ul>}
            </aside>
      )}
    </main>
  );
}

/** At start: wear the saved outfit everywhere (a broken slot is skipped). */
export async function loadSavedSkin() {
  try {
    const p = await api.persona();
    setSkin(combine([tryCompile(p.hat, "hat").wear, tryCompile(p.bottom, "bottom").wear]), tryPaint(p.face).paint);
  } catch { /* no outfit */ }
}
