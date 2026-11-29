import { expect, test } from "vitest";
import { ago } from "./Memory";

test("ago: relative times, then a date", () => {
  const now = 1_800_000_000;
  expect(ago(now - 20, now)).toBe("just now");
  expect(ago(now - 5 * 60, now)).toBe("5 min ago");
  expect(ago(now - 3 * 3600, now)).toBe("3 hours ago");
  expect(ago(now - 30 * 3600, now)).toBe("yesterday");
  expect(ago(now - 4 * 86400, now)).toBe("4 days ago");
  expect(ago(now - 60 * 86400, now)).not.toMatch(/ago/);
});

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryList } from "./Memory";

test("MemoryList: facts in the given order, with level, description, content; no old tabs", () => {
  const items = [
    { name: "zeta", description: "last name rule", level: 5 as const, updated: "2026-11-29", content: "Use Nguyen.", provenance: [] },
    { name: "alpha", description: "tone", level: 2 as const, updated: "2026-11-28", content: "Be brief.", provenance: ["run1"] },
  ];
  const html = renderToStaticMarkup(createElement(MemoryList, { items }));
  expect(html.indexOf("zeta")).toBeLessThan(html.indexOf("alpha"));
  expect(html).toContain("Level 5");
  expect(html).toContain("last name rule");
  expect(html).toContain("Use Nguyen.");
  expect(html).not.toContain("About you");
  expect(html).not.toContain("Simp's notes");
});
