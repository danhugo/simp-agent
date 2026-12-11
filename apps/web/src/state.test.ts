import { describe, expect, it } from "vitest";
import { canContinue, initialState, prepend, reduce, type ServerEvent } from "./state";

const run = (evs: ServerEvent[], s = initialState()) => evs.reduce(reduce, s);
const td = (offset: number, delta: string, msg_id = "m1"): ServerEvent => ({ type: "text_delta", msg_id, offset, delta });

describe("delta dedupe", () => {
  it("appends only when offset == current length", () => {
    const s = run([td(0, "Hel"), td(3, "lo"), td(3, "lo"), td(0, "Hel"), td(9, "gap"), td(5, "!")]);
    expect(s.inFlight.text).toBe("Hello!");
  });

  it("starts a new bubble for a new msg_id at offset 0 only", () => {
    const s = run([td(0, "a"), td(4, "x", "m2"), td(0, "b", "m2")]);
    expect(s.inFlight).toMatchObject({ msg_id: "m2", text: "b" });
  });

  it("dedupes tool output and thinking", () => {
    const s = run([
      { type: "tool_output", call_id: "c", offset: 0, delta: "ab" },
      { type: "tool_output", call_id: "c", offset: 0, delta: "ab" },
      { type: "tool_output", call_id: "c", offset: 2, delta: "c" },
      { type: "thinking_delta", msg_id: "m1", offset: 0, delta: "hm" },
      { type: "thinking_delta", msg_id: "m1", offset: 0, delta: "hm" },
    ]);
    expect(s.toolOutputs.c).toBe("abc");
    expect(s.inFlight.thinking).toBe("hm");
  });

  it("skips durable events already applied", () => {
    const u: ServerEvent = { type: "user_message", seq: 1, text: "hi" };
    expect(run([u, u]).items).toHaveLength(1);
  });
});

describe("snapshot apply", () => {
  it("replaces the in-flight bubble, then live deltas continue with no gap or dup", () => {
    const before = run([{ type: "user_message", seq: 1, text: "hi" }, td(0, "Let "), td(4, "me")]);
    // reconnect: server re-sends nothing (seq 1 seen), then a snapshot with more text than we saw
    const s = run([
      { type: "user_message", seq: 1, text: "hi" },
      { type: "snapshot", parallel_tools: [], first_seq: 0, run_started: null, server_now: 0, last_seq: 1, run_state: "running", pending_approval: null, title: "",
        in_flight: { msg_id: "m1", thinking: "t", text: "Let me look", tool_outputs: { c1: "out" }, drafts: [] } },
      td(8, "look"), // stale, already in the snapshot
      td(11, " here"),
    ], before);
    expect(s.items).toHaveLength(1);
    expect(s.inFlight).toMatchObject({ msg_id: "m1", thinking: "t", text: "Let me look here" });
    expect(s.toolOutputs.c1).toBe("out");
    expect(s.runState).toBe("running");
  });

  it("restores a pending approval after reload", () => {
    const s = run([{ type: "snapshot", parallel_tools: [], first_seq: 0, run_started: null, server_now: 0, last_seq: 5, run_state: "waiting_approval", title: "", in_flight:
      { msg_id: null, thinking: "", text: "", tool_outputs: {}, drafts: [] },
      pending_approval: { call_id: "call_1", tool: "bash", args: { command: "ls" } } }]);
    expect(s.pending?.call_id).toBe("call_1");
    expect(s.lastSeq).toBe(5);
    const done = reduce(s, { type: "approval_resolved", seq: 6, call_id: "call_1", decision: "allow" });
    expect(done.pending).toBeNull();
    expect(done.decisions.call_1).toBe("allow");
  });
});

describe("title, continue", () => {
  const snap = (title: string): ServerEvent => ({ type: "snapshot", parallel_tools: [], first_seq: 0, run_started: null, server_now: 0, last_seq: 0, run_state: "idle",
    pending_approval: null, title, in_flight: { msg_id: null, thinking: "", text: "", tool_outputs: {}, drafts: [] } });

  it("takes title from the snapshot, then live events", () => {
    let s = run([snap("Old")]);
    expect(s).toMatchObject({ title: "Old" });
    s = run([{ type: "session_title", seq: 1, title: "New" }], s);
    expect(s).toMatchObject({ title: "New" });
  });

  it("offers Continue after an interrupted notice or an error, not after a later event", () => {
    const n: ServerEvent = { type: "notice", seq: 1, level: "warning", text: "interrupted: the server restarted during this run" };
    const s = run([n]);
    expect(canContinue(s)).toBe(true);
    expect(canContinue(run([{ type: "user_message", seq: 2, text: "hi" }], s))).toBe(false);
    expect(canContinue(run([{ type: "run_state", seq: 1, state: "error", started: null }]))).toBe(true);
    expect(canContinue(initialState())).toBe(false);
  });
});

describe("run timer", () => {
  it("keeps the server's run start (on this clock), so a remount keeps counting", () => {
    const now = Date.now();
    const s = run([{ type: "snapshot", parallel_tools: [], first_seq: 0, run_started: (now - 90_000 - 5_000) / 1000, server_now: (now - 5_000) / 1000, last_seq: 1,
      run_state: "running", pending_approval: null, title: "", in_flight: { msg_id: null, thinking: "", text: "", tool_outputs: {}, drafts: [] } }]);
    expect(Math.round((now - s.runStarted!) / 1000)).toBe(90);  // the server clock is 5 s behind: lined up
    expect(run([{ type: "run_state", seq: 2, state: "idle", started: null }]).runStarted).toBeNull();
  });
});

describe("older pages", () => {
  it("puts an older page above, keeps the stream's place", () => {
    let s = { ...initialState(), firstSeq: 3 };
    s = reduce(s, { type: "user_message", seq: 3, text: "new" } as ServerEvent);
    s = prepend(s, [
      { type: "user_message", seq: 1, text: "old" },
      { type: "user_message", seq: 3, text: "dup" },  // already shown: ignored
    ] as ServerEvent[], 0);
    expect(s.items.map((i) => i.kind === "user" && i.text)).toEqual(["old", "new"]);
    expect([s.firstSeq, s.lastSeq]).toEqual([0, 3]);
  });
});

describe("thought_summary", () => {
  it("keeps lines per step, in order, and skips repeats", () => {
    let s = initialState();
    s = reduce(s, { type: "thought_summary", seq: 1, msg_id: "a", text: "Checking dates" });
    s = reduce(s, { type: "thought_summary", seq: 2, msg_id: "a", text: "Planning slides" });
    s = reduce(s, { type: "thought_summary", seq: 2, msg_id: "a", text: "dup" });
    s = reduce(s, { type: "thought_summary", seq: 3, msg_id: "b", text: "Fixing overflow" });
    expect(s.thoughts).toEqual({ a: ["Checking dates", "Planning slides"], b: ["Fixing overflow"] });
  });
});

describe("tool_draft", () => {
  it("shows a tool call while the model writes it", () => {
    let s = initialState();
    s = reduce(s, { type: "tool_draft", msg_id: "m", index: 0, draft: { name: "write", path: "", chars: 0 } });
    s = reduce(s, { type: "tool_draft", msg_id: "m", index: 0, draft: { name: "write", path: "/work/tet.jsx", chars: 3200 } });
    expect(s.inFlight.msg_id).toBe("m");
    expect(s.inFlight.drafts).toEqual([{ name: "write", path: "/work/tet.jsx", chars: 3200 }]);
  });
});
