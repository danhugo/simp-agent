import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

// The gaps inside one answer stay even: work block, text, file cards, the next block.
// The chat is a fixed, finished turn served in place of the server's event stream.

const token = () => readFileSync("/tmp/simp-e2e/token", "utf8").trim();
const GAP = 31;  // visible px between the parts of an answer

const call = (id: string, name: string, args: object) => ({ id, name, arguments: args });
const msg = (seq: number, msg_id: string, text: string, calls: ReturnType<typeof call>[], thinking = "") =>
  ({ type: "assistant_message", seq, msg_id, thinking, text, tool_calls: calls, usage: { input: 1, output: 1 },
     stop_reason: calls.length ? "tool_use" : "stop", error: null, images: {} });
const result = (seq: number, call_id: string, tool: string, content: string) =>
  ({ type: "tool_result", seq, call_id, tool, content, is_error: false });

const EVENTS = [
  { type: "user_message", seq: 1, text: "Make a deck" },
  msg(2, "m1", "", [call("c1", "load_skill", { name: "pptx" })], "plan the deck"),
  result(3, "c1", "load_skill", "ok"),
  { type: "thought_summary", seq: 4, msg_id: "m1", text: "Planning the deck" },
  msg(5, "m2", "A red and gold deck coming up.", [call("c2", "write", { path: "/work/deck.jsx", content: "x" })], "pick colours"),
  { type: "thought_summary", seq: 6, msg_id: "m2", text: "Picking colours" },
  result(7, "c2", "write", "Wrote 1 chars to /work/deck.jsx"),
  msg(8, "m3", "", [call("c3", "present_files", { paths: ["/work/deck.pptx"] })], "show it"),
  { type: "thought_summary", seq: 8.5, msg_id: "m3", text: "Showing the deck" },
  result(9, "c3", "present_files", JSON.stringify({ files: [{ path: "/work/deck.pptx", name: "deck.pptx", size: 41886 }], notes: [] })),
  msg(10, "m4", "Done: deck.pptx has 10 slides.\n\nWant changes?", []),
];

test("answer parts are evenly spaced", async ({ page }) => {
  const headers = { Authorization: `Bearer ${token()}` };
  const [profile] = await (await page.request.get("/api/profiles", { headers })).json();
  const s = await (await page.request.post("/api/sessions", { headers, data: { profile } })).json();
  await page.route(`**/api/sessions/${s.id}/events**`, (r) => {
    const resumed = Number(r.request().headers()["last-event-id"] ?? 0) > 0;
    const snap = { type: "snapshot", last_seq: 10, run_state: "idle", title: "Deck", server_now: 0, first_seq: 0, parallel_tools: [],
                   in_flight: { msg_id: null, thinking: "", text: "", tool_outputs: {}, drafts: [] } };
    const body = [...(resumed ? [] : EVENTS), snap].map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
    return r.fulfill({ contentType: "text/event-stream", body });
  });
  await page.goto(`/#login=${token()}`);
  await page.goto(`/#${s.id}`);
  await expect(page.locator(".deliverables")).toBeVisible();

  // the visible gap: from the letters (or the cards) of one part to the next, not the boxes; line spacing
  // and the title's padding are part of a box but not of what the eye sees
  const gaps = await page.evaluate(() => {
    const ink = (e: Element) => {
      if (e.classList.contains("deliverables")) return e.getBoundingClientRect();
      const r = document.createRange();
      r.selectNodeContents(e.classList.contains("work") ? e.querySelector(".work-head .tool-label")! : e);
      const rs = [...r.getClientRects()].filter((x) => x.height);
      return { top: Math.min(...rs.map((x) => x.top)), bottom: Math.max(...rs.map((x) => x.bottom)) };
    };
    const parts = [...document.querySelectorAll(".msg.assistant .work, .msg.assistant .md > *, .msg.assistant .deliverables")]
      .filter((e) => e.getBoundingClientRect().height > 0)
      .map((e) => ({ kind: e.classList.contains("work") ? "block" : e.classList.contains("deliverables") ? "cards" : "text", r: ink(e) }));
    return parts.slice(1).map((x, i) => ({ pair: `${parts[i].kind} → ${x.kind}`, gap: Math.round(x.r.top - parts[i].r.bottom) }));
  });
  const pairs = gaps.map((g) => g.pair);
  for (const p of ["block → text", "text → block", "block → cards", "cards → text"]) expect(pairs).toContain(p);
  for (const g of gaps.filter((g) => g.pair !== "text → text")) expect(Math.abs(g.gap - GAP), `${g.pair}: ${g.gap}px`).toBeLessThanOrEqual(1);
});
