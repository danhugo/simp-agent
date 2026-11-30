import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import { Md } from "./Markdown";

test("markdown images are not loaded", () => {
  const html = renderToStaticMarkup(<Md text="![x](https://evil.example/?d=secret)" />);
  expect(html).not.toContain("<img");
  expect(html).toContain("[image: x] https://evil.example/?d=secret");
  expect(html).toContain('rel="noopener noreferrer"');
});

test("links open in a new tab; javascript: urls are dropped", () => {
  const html = renderToStaticMarkup(<Md text="[a](https://ok.example) [b](javascript:alert(1)) ![c](javascript:alert(1))" />);
  expect(html).toContain('<a href="https://ok.example" target="_blank" rel="noopener noreferrer">a</a>');
  expect(html).not.toContain("javascript:");
});

test("a dollar before a number is money, not math", () => {
  const html = renderToStaticMarkup(<Md text="The first year earns $70, and by year 10 it has grown to $128.69." />);
  expect(html).not.toContain("katex");
  expect(html).toContain("$70, and by year 10 it has grown to $128.69.");
});

test("inline and block math still render; code keeps its dollars", () => {
  const html = renderToStaticMarkup(<Md text={"Area is $x^2$.\n\n$$a+b$$\n\n`echo $1`"} />);
  expect(html).toContain("katex");
  expect(html).toContain("echo $1");
});
