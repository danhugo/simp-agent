import type {
  ApprovalResolved, AssistantMessage, InFlight, Notice, PendingApproval, Protocol, RunState, ToolResult,
} from "./protocol.gen";

export type ServerEvent = Protocol["event"];

type Item =
  | { kind: "user"; seq: number; text: string }
  | { kind: "assistant"; seq: number; msg: AssistantMessage }
  | { kind: "notice"; seq: number; level: Notice["level"]; text: string };

export interface ChatState {
  lastSeq: number;
  runState: RunState["state"];
  items: Item[];
  inFlight: InFlight;
  toolOutputs: Record<string, string>; // live output per call_id
  results: Record<string, ToolResult>;
  decisions: Record<string, ApprovalResolved["decision"]>;
  pending: PendingApproval | null;
  title: string;
  /** when the current run began, on this browser's clock (from the server's time, so it survives a remount); null = unknown */
  runStarted: number | null;
  /** this browser's clock minus the server's, in ms (from the last snapshot) */
  skew: number;
  parallelTools: string[];  // this session's read-only tools: calls of them next to each other run at once
  /** durable events before this seq are not loaded yet (older pages come from api.history); 0 = all loaded */
  firstSeq: number;
  /** msg_id -> short lines about what the agent thought in that step (thought_summary; a small model reads its reasoning) */
  thoughts: Record<string, string[]>;
}

const emptyInFlight = (): InFlight => ({ msg_id: null, thinking: "", text: "", tool_outputs: {}, drafts: [] });

export const initialState = (): ChatState => ({
  lastSeq: 0, runState: "idle", items: [], inFlight: emptyInFlight(),
  toolOutputs: {}, results: {}, decisions: {}, pending: null, title: "", runStarted: null, skew: 0, parallelTools: [], firstSeq: 0, thoughts: {},
});

/** Append `delta` only when it starts exactly at the end of `cur`; anything else is a dup or a gap. */
function appendAt(cur: string, offset: number, delta: string): string {
  return offset === cur.length ? cur + delta : cur;
}

export function reduce(s: ChatState, ev: ServerEvent): ChatState {
  if ("seq" in ev) {
    if (ev.seq <= s.lastSeq) return s; // durable event already applied
    s = { ...s, lastSeq: ev.seq };
  }
  switch (ev.type) {
    case "user_message":
      return { ...s, items: [...s.items, { kind: "user", seq: ev.seq, text: ev.text }] };
    case "assistant_message":
      return { ...s, items: [...s.items, { kind: "assistant", seq: ev.seq, msg: ev }], inFlight: emptyInFlight() };
    case "tool_result":
      return { ...s, results: { ...s.results, [ev.call_id]: ev } };
    case "approval_request":
      return { ...s, pending: { call_id: ev.call_id, tool: ev.tool, args: ev.args } };
    case "approval_resolved":
      return {
        ...s, decisions: { ...s.decisions, [ev.call_id]: ev.decision },
        pending: s.pending?.call_id === ev.call_id ? null : s.pending,
      };
    case "run_state":
      return { ...s, runState: ev.state, runStarted: ev.started != null ? ev.started * 1000 + s.skew : null };
    case "notice":
      return { ...s, items: [...s.items, { kind: "notice", seq: ev.seq, level: ev.level, text: ev.text }] };
    case "compaction":
      return { ...s, items: [...s.items, { kind: "notice", seq: ev.seq, level: "info",
        text: `Context compacted (${ev.tokens_before} → ${ev.tokens_after} tokens)` }] };
    case "thought_summary":
      return { ...s, thoughts: { ...s.thoughts, [ev.msg_id]: [...(s.thoughts[ev.msg_id] ?? []), ev.text] } };
    case "session_title":
      return { ...s, title: ev.title };
    case "text_delta":
    case "thinking_delta": {
      let f = s.inFlight;
      if (f.msg_id !== ev.msg_id) {
        if (ev.offset !== 0) return s; // a new message must start at 0
        f = { ...emptyInFlight(), msg_id: ev.msg_id };
      }
      const key = ev.type === "text_delta" ? "text" : "thinking";
      return { ...s, inFlight: { ...f, [key]: appendAt(f[key], ev.offset, ev.delta) } };
    }
    case "tool_draft": {  // a tool call the model is still writing
      let f = s.inFlight;
      if (f.msg_id !== ev.msg_id) f = { ...emptyInFlight(), msg_id: ev.msg_id };
      const drafts = [...(f.drafts ?? [])];
      drafts[ev.index] = ev.draft;
      return { ...s, inFlight: { ...f, drafts } };
    }
    case "tool_output": {
      const cur = s.toolOutputs[ev.call_id] ?? "";
      return { ...s, toolOutputs: { ...s.toolOutputs, [ev.call_id]: appendAt(cur, ev.offset, ev.delta) } };
    }
    case "snapshot":
      // The snapshot is the truth for everything live: replace the in-flight bubble and live tool output.
      return {
        ...s, lastSeq: Math.max(s.lastSeq, ev.last_seq), runState: ev.run_state, pending: ev.pending_approval,
        title: ev.title, ...(() => {
          const skew = ev.server_now ? Date.now() - ev.server_now * 1000 : s.skew;
          return { skew, runStarted: ev.run_started != null ? ev.run_started * 1000 + skew : null };
        })(),
        inFlight: ev.in_flight, toolOutputs: { ...s.toolOutputs, ...ev.in_flight.tool_outputs },
        parallelTools: ev.parallel_tools ?? s.parallelTools,
        firstSeq: ev.first_seq || s.firstSeq,  // a reconnect sends 0 (nothing left out): keep what we know
      };
  }
}

/** Put an older page of the chat (its durable events, oldest first, ending before s.firstSeq) above what is shown. */
export function prepend(s: ChatState, events: ServerEvent[], firstSeq: number): ChatState {
  const old = events.filter((e) => "seq" in e && e.seq < s.firstSeq).reduce(reduce, initialState());
  return {
    ...s, firstSeq, items: [...old.items, ...s.items],
    results: { ...old.results, ...s.results }, decisions: { ...old.decisions, ...s.decisions },
    thoughts: { ...old.thoughts, ...s.thoughts },
  };
}

/** Offer "Continue" after a run that ended in error or was cut off by a server restart (nothing since). */
export function canContinue(s: ChatState): boolean {
  const last = s.items[s.items.length - 1];
  return s.runState === "error" ||
    (s.runState === "idle" && last?.kind === "notice" && last.text.startsWith("interrupted:"));
}
