import { describe, expect, it } from "vitest";
import { parallelLabel, presentedFiles, toolLabel, writtenFile } from "./Tools";

const call = (name: string, args: Record<string, unknown>) => ({ id: "c1", name, arguments: args });
const ok = { is_error: false }, err = { is_error: true };

describe("writtenFile: which tool calls get a file card", () => {
  it("write and edit with a path, after a successful result", () => {
    expect(writtenFile(call("write", { path: "src/a.py", content: "x" }), ok)).toBe("src/a.py");
    expect(writtenFile(call("edit", { path: "b.md", edits: [] }), ok)).toBe("b.md");
  });
  it("not before the result, not on error", () => {
    expect(writtenFile(call("write", { path: "a" }))).toBeUndefined();
    expect(writtenFile(call("write", { path: "/tmp/x.py", content: "x" }), ok)).toBeUndefined();  // not the user's files
    expect(writtenFile(call("write", { path: "/home/user/repos/a/b.py", content: "x" }), ok)).toBeUndefined();
    expect(writtenFile(call("write", { path: "/work/r.docx", content: "x" }), ok)).toBe("/work/r.docx");
    expect(writtenFile(call("write", { path: "a" }), err)).toBeUndefined();
  });
  it("not for other tools or a missing path", () => {
    expect(writtenFile(call("read", { path: "a" }), ok)).toBeUndefined();
    expect(writtenFile(call("bash", { command: "echo > a" }), ok)).toBeUndefined();
    expect(writtenFile(call("write", {}), ok)).toBeUndefined();
  });
});
it("toolLabel: short plain line, no raw args", () => {
  const c = call;
  expect(toolLabel(c("read", { path: "src/app.py" }), true)).toBe("Read src/app.py");
  expect(toolLabel(c("edit", { path: "a.py", edits: [] }), true)).toBe("Edited a.py");
  expect(toolLabel(c("bash", { command: "npm test\necho hi" }), true)).toBe("Ran `npm test`");
  expect(toolLabel(c("bash", { command: "ls" }), false)).toBe("Running `ls`");
  expect(toolLabel(c("web_search", { query: "vite" }), true)).toBe("Searched the web: vite");
  expect(toolLabel(c("web_fetch", { url: "https://docs.python.org/3/" }), true)).toBe("Opened docs.python.org");
  expect(toolLabel(c("make_plan", { x: 1 }), true)).toBe("Make plan");
});

it("mcp tools: app + action, args as short lines", async () => {
  const { mcpLabel, argLines } = await import("./Tools");
  expect(toolLabel(call("gmail__search_messages", { q: "x" }), true)).toBe("Gmail · search messages");
  expect(mcpLabel("read")).toBeUndefined();
  expect(argLines({ to: "a@b.c", body: "x".repeat(200) })[1]).toHaveLength(126);
});

describe("presentedFiles: present_files result -> cards", () => {
  it("files with a path, name and size", () => {
    expect(presentedFiles(JSON.stringify({ files: [{ path: "/work/tet.pptx", name: "tet.pptx", size: 61910 }, { name: "x" }], notes: [] })))
      .toEqual([{ path: "/work/tet.pptx", name: "tet.pptx", size: 61910 }]);
  });
  it("anything else: none", () => {
    expect(presentedFiles("Not shown: gone")).toEqual([]);
    expect(presentedFiles(JSON.stringify({ cards: [] }))).toEqual([]);
  });
});

describe("parallelLabel", () => {
  it("counts what ran side by side, by kind", () => {
    const c = (name: string) => ({ id: name + Math.random(), name, arguments: {} });
    expect(parallelLabel([c("web_search"), c("web_search")])).toBe("2 searches");
    expect(parallelLabel([c("web_search"), c("bash"), c("bash"), c("bash")])).toBe("1 search, 3 bash");
    expect(parallelLabel([c("read"), c("web_fetch")])).toBe("1 read, 1 page");
  });
});
it("toolLabel: the agent's intent wins over the tool name", () => {
  expect(toolLabel(call("bash", { command: "python x.py", intent: "Checking the totals" }), true)).toBe("Checking the totals");
  expect(toolLabel(call("facebook__FACEBOOK_CREATE_POST", { message: "hi", intent: "Posting the launch note" }), false)).toBe("Posting the launch note");
  expect(toolLabel(call("bash", { command: "ls", intent: " " }), true)).toBe("Ran `ls`");  // blank: the usual label
});
