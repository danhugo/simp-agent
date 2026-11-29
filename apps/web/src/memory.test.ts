import { expect, test } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ago, daysAgo, extra, matches, MemoryForm, MemoryList } from "./Memory";

test("ago: relative times, then a date", () => {
  const now = 1_800_000_000;
  expect(ago(now - 20, now)).toBe("just now");
  expect(ago(now - 5 * 60, now)).toBe("5 min ago");
  expect(ago(now - 3 * 3600, now)).toBe("3 hours ago");
  expect(ago(now - 30 * 3600, now)).toBe("yesterday");
  expect(ago(now - 4 * 86400, now)).toBe("4 days ago");
  expect(ago(now - 60 * 86400, now)).not.toMatch(/ago/);
});

test("daysAgo: today, days, weeks", () => {
  const now = new Date(2026, 10, 29);
  expect(daysAgo("2026-11-29", now)).toBe("today");
  expect(daysAgo("2026-11-28", now)).toBe("yesterday");
  expect(daysAgo("2026-11-08", now)).toBe("3 weeks ago");
});

test("extra: content hidden when it only repeats the description", () => {
  expect(extra({ description: "Sara is allergic to peanuts.", content: "sara is allergic to peanuts" })).toBe("");
  expect(extra({ description: "Allergy", content: "Sara: peanuts" })).toBe("Sara: peanuts");
});

test("MemoryList: description is the title, level 5 label, source chat, no slug", () => {
  const items = [
    { name: "zeta-rule", description: "last name rule", level: 5 as const, updated: "2026-11-29", content: "Use Nguyen.", provenance: ["c1"] },
    { name: "alpha-tone", description: "Be brief", level: 2 as const, updated: "2026-11-28", content: "be brief", provenance: [] },
  ];
  const html = renderToStaticMarkup(createElement(MemoryList, { items, chats: new Map([["c1", "Trip plan"]]) }));
  expect(html.indexOf("last name rule")).toBeLessThan(html.indexOf("Be brief"));
  expect(html).toContain("Diamond");
  expect(html).toContain("Silver");
  expect(html).not.toContain("Level");
  expect(html).not.toContain("zeta-rule");
  expect(html).toContain("Use Nguyen.");
  expect(html.match(/mem-text/g)).toHaveLength(1);  // "be brief" duplicates its description
  expect(html).toContain('href="#c1"');
  expect(html).toContain("From chat: Trip plan");
});

test("MemoryForm: create asks only for the text and importance, no name", () => {
  const html = renderToStaticMarkup(createElement(MemoryForm, { init: { name: "", description: "", level: 3, content: "" }, create: true, onSave: () => {}, onCancel: () => {} }));
  expect(html).not.toMatch(/aria-label="(Name|Title)"/);
  expect(html).toContain("Gold");
  expect(html).toContain("Bronze");
  expect(html).toContain('aria-label="Memory text"');
});

test("matches: search text AND importance", () => {
  const f = (name: string, level: 1 | 2 | 3 | 4 | 5, content: string) => ({ name, description: "", level, updated: "2026-11-29", content, provenance: [] });
  const items = [f("a", 5, "peanut allergy"), f("b", 4, "peanut butter ok"), f("c", 3, "likes peanut"), f("d", 5, "no driving")];
  expect(matches(items, "peanut").map((m) => m.name)).toEqual(["a", "b", "c"]);
  expect(matches(items, "peanut", 5).map((m) => m.name)).toEqual(["a"]);
  expect(matches(items, "", 5).map((m) => m.name)).toEqual(["a", "d"]);
  expect(matches(items, "PEANUT", 3).map((m) => m.name)).toEqual(["c"]);
  expect(matches(items, "tea", 4)).toEqual([]);
});
