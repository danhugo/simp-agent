---
name: pptx
label: PowerPoint
description: "Create or edit PowerPoint decks (.pptx): slides, presentations, decks of any length, in any language."
version: 18
---

# Slides

Every deck is a **React deck**: one `/work/<name>.jsx` file (components + CSS, reference below). `office_build` lays it
out in a browser and turns it into an editable .pptx plus a preview. Never write pptxgenjs/python-pptx code.

## Fast path (plain deck: 4–8 tool calls; designed deck: 15–25)

1. **Content.** If the user gave the material, use it. Otherwise research only what the content needs (the web
   tools say how). No photos unless the user asks for them or the design brief calls for them.
2. **Pick a look**: a theme below for a plain deck, or a design brief (Designed decks) when the user wants a
   designed, illustrated or branded look. Icons or artwork: save them all in ONE `office_run` first.
3. **Write the deck.** Up to about 12 slides: the whole deck in ONE `write` of `/work/<name>.jsx`. Longer: in parts,
   so the user has a first .pptx early. `/work/<name>.jsx` holds the CSS, the shared components and `export default`
   rendering the parts it imports (`import Part1 from "./<name>-1.jsx"`); each part, `/work/<name>-1.jsx`,
   `-2.jsx`…, holds 8–10 slides as `export default function Part1() { return <>…</>; }`. Plan how many slides each
   part has so they add up to exactly the count asked for. Write the main file importing ONLY part 1, write part 1,
   build at once; then write each next part and add its import, building after each. A part, once written, is never
   written again: only `edit` what a build names. The build reports the slide count: say that number in your answer.
4. `office_build(source="/work/<name>.jsx")` → `/work/<name>.pptx` + `/work/<name>.html`. Problems come one line per
   slide: fix them all in ONE `edit`, build once more, then go on. "Content taller than the slide" means the slide says
   too much: shorten it or split it in two.
5. **Look once, for the design only**: one `office_run` with `office.open(path).screenshot(grid=True)`. Judge the
   look (balance, colour, empty areas, text over a busy picture), not text fit: the build measured every text box,
   and the small grid makes the helper see overflow and clipping that are not there. Fix real design faults in ONE
   edit, build once more. No second look. If the screenshot fails or comes back blank, skip the look.
6. Answer in 2–3 lines: the file path, slide count, look. No slide-by-slide recap.

**First version first.** The user wants to see a result before asking for changes. Deliver the first complete deck as
soon as it builds clean (plus the one look). Do not polish further on your own: in the answer, offer 2–3 concrete
improvements they can ask for.

**Done rule:** `office_build` already validates and checks the file. After a clean build and the one look, answer.
Never unpack the file or run other checks (no `office_read` to check it: it only reads). Never debug the tools (no
test builds in /tmp). Pictures from .svg files are fine; never redraw them as PNG.

## Themes (plain decks)

Pick by topic; the user's wish wins. Put the colours in the CSS (bg = slide background, ink = text, primary =
headings and the dark band, accent = the one thing that matters, surface = a tint, rarely needed). Dark themes may run
dark throughout or as a sandwich: dark cover, section and closing slides, white body slides.

| theme | for | bg | surface | ink | primary | accent | heading + body |
|---|---|---|---|---|---|---|---|
| paper | reports, consulting, finance | #FFFFFF | #F2F2EF | #141414 | #141414 | #D0402B | Georgia + Calibri |
| signal | tech, SaaS, data | #FFFFFF | #EEF1F4 | #0E1A26 | #0E1A26 | #0A7C66 | Segoe UI |
| ink | strategy, keynote, dark tech | #111418 | #1C2127 | #ECEDEE | #FFFFFF | #F2B705 | Segoe UI |
| bottle | ESG, health, education | #0F2E26 | #173D33 | #EAF2EE | #FFFFFF | #E8B04B | Cambria + Calibri |
| oxblood | history, culture, law | #FFFFFF | #F3EEEC | #221614 | #6E1E21 | #1F5E7A | Palatino Linotype + Calibri |
| cobalt | marketing, launch, pitch | #1B2CC1 | #2A3BD0 | #FFFFFF | #FFFFFF | #FFD23F | Arial (headings 800) |
| slate | engineering, ops, internal | #E6E8EB | #FFFFFF | #1D232B | #2B4A6F | #E4572E | Calibri |
| clay | food, lifestyle, craft only | #F4EFE8 | #FFFFFF | #2B211B | #8C3B22 | #3D6B5A | Georgia + Corbel |

Fonts: from the ones Office installs, so every viewer sees them. Any language, Vietnamese included: Calibri, Calibri
Light, Cambria, Georgia, Palatino Linotype, Segoe UI, Candara, Corbel, Arial. English only (may lack Vietnamese marks):
Garamond, Century Gothic, Gill Sans MT, Franklin Gothic. Good pairs: Georgia + Calibri (classic), Segoe UI + Calibri
(modern), Palatino Linotype + Calibri (elegant). Korean: Malgun Gothic; Japanese: Yu Gothic; Chinese: Microsoft
YaHei.

## Plain deck: layouts as components

Write these once at the top of the .jsx and build every slide from them. Change the theme by changing the CSS only.

```jsx
import { Slide, Art, Chart } from "deck";

const T = { bg: "#FFFFFF", surface: "#F2F2EF", ink: "#141414", primary: "#141414", accent: "#D0402B", muted: "#55595E" };
export const css = `
.slide { background:${T.bg}; color:${T.ink}; font-family:Calibri; padding:64px; display:flex; flex-direction:column; gap:40px }
h1, h2 { font-family:Georgia; letter-spacing:-0.02em; line-height:1.1 }
h1 { font-size:96px; font-weight:700 } h2 { font-size:52px; font-weight:700 }
.rule { height:6px; background:${T.ink}; margin-bottom:-16px }  /* the motif, over every title (a border would become a box) */
.lead { font-size:32px; line-height:1.35; color:${T.muted} }
ul, p { font-size:26px; line-height:1.4 } ul { display:flex; flex-direction:column; gap:16px }
.split { display:grid; grid-template-columns:5fr 7fr; gap:40px; flex:1; align-items:center }
.rows .r { display:grid; grid-template-columns:5fr 7fr; gap:24px; padding:24px 0 } .rows hr { height:1px; background:#D6D6D2; border:0 }
.rows b { font-size:32px }
.hero { font-size:160px; font-weight:700; line-height:1; color:${T.accent} }
.cover { background:${T.primary}; color:#fff; justify-content:flex-end } .cover .lead { color:#C9CBCF }
table { border-collapse:collapse; font-size:26px } th { background:${T.surface}; text-align:left }
th, td { padding:12px 16px; border-bottom:1px solid #D6D6D2 }
`;

const Cover = ({ title, sub, meta }) => (
  <Slide className="cover">
    <h1>{title}</h1>
    <p className="lead">{sub}</p>
    <p className="lead">{meta}</p>
  </Slide>
);
const Title = ({ children }) => <><div className="rule"/><h2>{children}</h2></>;
const Bullets = ({ title, items, notes }) => (
  <Slide notes={notes}>
    <Title>{title}</Title>
    <ul>{items.map((t) => <li key={t}>{t}</li>)}</ul>
  </Slide>
);
// 3–5 parallel items: rows split by hairlines, not a grid of cards
const Rows = ({ title, rows }) => (
  <Slide>
    <Title>{title}</Title>
    <div className="rows">{rows.map((r, i) => <div key={r.t}>{i > 0 && <hr/>}<div className="r"><b>{r.t}</b><p>{r.body}</p></div></div>)}</div>
  </Slide>
);
const ChartSlide = ({ title, chart, points }) => (
  <Slide>
    <Title>{title}</Title>
    <div className="split">
      <ul>{points.map((p) => <li key={p}>{p}</li>)}</ul>
      <Chart {...chart} colors={[T.accent, "#A7AAAE"]} fontSize={20} style={{ height: 440 }}/>
    </div>
  </Slide>
);
// a focal slide: one number (or one figure, one sentence) carries the slide
const BigNumber = ({ title, value, says }) => (
  <Slide>
    <Title>{title}</Title>
    <div className="split"><div className="hero">{value}</div><p className="lead">{says}</p></div>
  </Slide>
);
const Table = ({ title, rows }) => (
  <Slide>
    <Title>{title}</Title>
    <table>
      <thead><tr>{rows[0].map((h) => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>{rows.slice(1).map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
    </table>
  </Slide>
);

export default function Deck() {
  return <>
    <Cover title="Q3 review" sub="Revenue up, churn down: what worked" meta="Finance team, October 2026"/>
    <Bullets title="Sales doubled in 2024" items={["Concrete fact, number or example", "…"]}/>
    <BigNumber title="Tickets close faster" value="38%" says="Median time to close fell from 5 days to 3 after the new triage."/>
    <Rows title="Three wins" rows={[{ t: "Faster tickets", body: "…" } /* 3–5 parallel items */]}/>
    <ChartSlide title="Revenue by year (USD M)" chart={{ type: "column", categories: ["2023", "2024"],
      series: [{ name: "Revenue", values: [120, 260] }], legend: "none" }} points={["Insight the chart proves"]}/>
    <Table title="Plans compared" rows={[["Plan", "Price", "Seats"], ["Team", "$20", "10"]]}/>
  </>;
}
```

Other layouts are a few lines each in the same way: two columns (`.split`: text beside a figure, photo or chart),
steps (a numbered `ol`), quote (one sentence at 96 px), section (`Slide` with `cover` class and a 160 px number),
closing (like the cover, with the takeaway).

## What makes a deck good (every deck)

- **Count**: exactly the number of slides the user asked for, cover and closing included (default 10).
- **Arc**: cover → 1 agenda or context slide → body → takeaway/recommendation → closing. 15+ slides: add section slides.
- **Variety**: never more than 2 bullet slides in a row. Numbers → big numbers or a chart; comparisons → two columns or
  a table; processes/history → steps; 2–4 parallel ideas → cards.
- **Density**: every body slide carries specifics (names, numbers, dates, examples), not generic phrases. Titles are
  short claims ("Sales doubled in 2024"), not labels ("Sales"). ≤ 6 bullets, each ≤ 2 lines.
- **Truth**: real numbers from research or the user; never invent statistics. Say "approx." when unsure. Facts only
  the user can know (their team, prices, results, dates, targets, contacts) that they did not give: write a clearly
  marked placeholder in their language, e.g. `[Tên CEO]`, `[X tỷ VND]`, `[ngày áp dụng]`, never a made-up value, and
  list in your answer what they need to fill in.
- **Language**: write every slide in the language of the user's request, even when the source, the course or a given
  title is in another language (Vietnamese text is fine in every theme). Korean/Japanese/Chinese: add
  `word-break:keep-all` to the CSS so words never break in the middle.

## Design system (every deck)

- **Type scale**, px, nothing in between: caption 20, body 26, lead 32, slide title 52, focal line 96, hero number
  160. Hierarchy by weight (700 vs 400) and colour, not more sizes. Titles: letter-spacing -0.02em, left-aligned.
- **Spacing scale**: 8, 16, 24, 40, 64, 96. Slide padding 64; the title starts at the same place on every body slide.
- **Grid**: 12 columns across 1152 px with 24 px gutters; blocks start and end on columns. Splits 5/7 or 4/8.
- **Compose without boxes.** Body layouts: an asymmetric split (text beside a figure, chart or photo), a hero number
  beside its sentence, rows split by 1 px rules (title on columns 1–5, detail on 6–12). Separate groups by space
  first, then a hairline, then a tint; a card last, never a card in a card. Tiles only when needed: 2–3 of different
  sizes, one clearly leading.
- **Rhythm**: never the same layout twice in a row; about every 4th slide is a focal slide (one number, one figure,
  or one sentence at 96 px).
- **Accent has one job**: one number, one series or one word per slide; text never takes a data colour.
- **Charts**: one value → a hero number with a qualifier, not a chart; 2–5 values → bars; a trend → line; more than 7
  categories → a table. Key series in the accent, the rest grey; label the data, no legend for one series.
- **Tables**: a tinted header row, thin horizontal rules only.
- **Per slide**: one point, and it is the biggest thing there; at most 6 elements; body 3–5 lines of 45–75
  characters. More than that: split the slide.
- **One motif** from the theme on every slide (e.g. a 6 px ink rule over the title, or a full primary band on section
  slides). Photos only when the user gave or asked for them (no photo hunting); then one treatment for all of them.
- **Fit first time**: at 26 px a body slide holds about 60 words. Write to that budget instead of trimming after
  the build.
- **No template tells**: no small label or ALL-CAPS line above titles (not even "Day 1" or a time), no accent line
  under titles, no colour band along any edge (cover and closing included), no emoji, no " · " or " | " strings, no
  "Thank you" slide (close on the takeaway or next step).
- **Artwork earns its place**: at most one illustration on a slide, only where it shows the slide's point; never the
  same icon repeated on slide after slide, never an icon parked in a corner as decoration.
- **Contrast**: text on its own background at least 4.5:1 (big headings 3:1).

## Designed decks: illustrations, shapes, photos

When the user asks for a designed or illustrated look (a template feel, a playful lesson, a brand style, a pitch),
write your own components and CSS from a design brief instead of the plain layouts.

**Write the design brief first** (in your head or a short note, never as a question to the user; when the user wants
to see or edit the brief before building, use the `slide-design-brief` skill), concrete enough that
two designers would build the same deck from it. Fill each line from what the user said; where they gave nothing,
choose from the topic and audience:
- **Mood**: 3 words (e.g. playful, bold, flat).
- **Palette**: background, dark, 1–2 accents, text colour, as hex. One family, high contrast for text.
- **Type**: heading style (uppercase? weight, size about 44–60px) and body size (≥ 20px); one font family is enough.
- **Motif**: 5–8 subjects from the topic, drawn the same way every time (two-tone flat art in the palette via
  `office.art(..., tint=(light, dark))`, or line icons), plus one shape language: waves, blobs, circles or angles.
- **Decoration rules**: where motifs sit (a band along the top or bottom, blobs bleeding off two corners), how many per
  slide (2–4), and that text never sits on them.
- **Images**: none, or one treatment kept everywhere (black-and-white photos cropped to circles or half-slide panels).
- **Slide plan**: for each slide, one line: what it says and its composition (cover scene, 3 cards, big numbers, chart
  with a side note, timeline, closing scene).
When the user brings a reference (a picture, a .pptx, a brand), take the brief from it: look at it once
(`read` an image, or `office_run` with `screenshot(grid=True)` for a deck) and write down its palette, type, motifs and
decoration rules before building.

- **Illustrations and icons**: `office.art_search("fish")` lists artwork names; `office.art("fish", out="/work/<name>/assets/fish.svg",
  tint=("#9EEFBC", "#1E2A8A"))` saves one as SVG in the deck's colours (light parts, dark parts); no tint keeps its own
  colours. `kind="icon"` gives one-colour line icons (`color="#9EEFBC"`). Thousands exist: objects, animals, plants,
  buildings, vehicles, weather, food, people, symbols. Save them all in ONE `office_run`, then `<Art src=...svg/>`.
- **Waves, blobs, bands, custom drawings**: inline `<svg>` in the JSX (a component, e.g. `<Wave/>`), placed with CSS;
  decorations may run off the slide edge (it clips them), text stays inside.
- **Photos**: only when the user wants them. `web_search(query, images=true)` (short English query, place +
  subject, all slides' queries in one turn), then ONE `web_download` of the picks; each credit goes in its slide's notes.
- Repeat a motif and the palette on every slide; 2–4 accent colours at most; big headings; plenty of space.
- Keep text clear of decorations: a heading box tall enough for two lines, and cards below the heading's box.
- Readable from the back of a room: body ≥ 24 px (32 px for a talk), headings ≥ 44 px, text contrast at least 4.5:1;
  one idea per slide and about a third of it empty (the `slide-design-brief` skill has the full rules and sources).
- ONE `office_run` that saves all the artwork, then ONE `write` of the whole .jsx, then `office_build`.

## React deck (.jsx): complete reference, there is nothing else to look up (designed example)

A React module: CSS lays the slides out (flex, grid, gap, padding), a browser measures every text box, and the build
turns each box into a real PowerPoint shape, text box, picture or chart (all editable). Write components once and
reuse them; never compute coordinates.

```jsx
import { Slide, Art, Chart } from "deck";

export const css = `
.slide { background:#F2F4F6; color:#191F28; font-family:Arial; padding:64px; display:flex; flex-direction:column; gap:32px }
h1 { font-size:60px; font-weight:800; color:#3182F6 }
h2 { font-size:44px; font-weight:700 }
.lead { font-size:28px; color:#4E5968 }
.row { display:flex; gap:32px; flex:1 }
.card { flex:1; background:#fff; border-radius:24px; padding:32px; display:flex; flex-direction:column; gap:12px }
.card h3 { font-size:30px; font-weight:700 }
.card p { font-size:24px; line-height:1.4; color:#4E5968 }
.big { font-size:72px; font-weight:800; color:#3182F6 }
.wave { position:absolute; left:0; bottom:0; width:1280px; height:120px }
`;

const Wave = () => <svg className="wave" viewBox="0 0 1280 120"><path d="M0 60 C320 0 640 120 1280 40 V120 H0Z" fill="#3182F6" opacity=".15"/></svg>;
const Card = ({ icon, title, children }) => (
  <div className="card"><Art src={icon} style={{ width: 56, height: 56 }}/><h3>{title}</h3><p>{children}</p></div>
);

export default function Deck() {
  return <>
    <Slide notes="Speaker notes for this slide."><h1>Helpy Code</h1><p className="lead">One line that says why.</p><Wave/></Slide>
    <Slide>
      <h2>Three problems</h2>
      <div className="row">{problems.map((p) => <Card key={p.t} icon={p.icon} title={p.t}>{p.body}</Card>)}</div>
      <Wave/>
    </Slide>
    <Slide>
      <h2>Pilot results</h2>
      <div className="row">
        <div className="card"><div className="big">38%</div><h3>Faster tickets</h3></div>
        <Chart type="column" categories={["W1","W2","W3","W4"]} series={[{ name: "PRs", values: [42,51,60,68] }]}
               colors={["#3182F6"]} legend="none" fontSize={18} style={{ flex: 2, background: "#fff", borderRadius: 24 }}/>
      </div>
    </Slide>
  </>;
}
const problems = [{ t: "Security", icon: "/work/helpy/assets/lock.svg", body: "…" } /* … */];
```

- Every slide is a `<Slide>` (1280×720 px; `bg`, `notes`). Sizes are px. Text: `h1`–`h3`, `p`, `div`, `li`; inline
  `<b>`, `<i>`, `<span style={{color}}>` keep their style in PowerPoint. `<Art src>` places an .svg/.png/.jpg; inline
  `<svg>` becomes a picture; `<Chart>` becomes a real chart (`type`: column, bar, line, area, pie, doughnut, scatter;
  `labels="percent"`, `"category,percent"` or `"value"` writes data labels on it; a pie stays round in any box).
- Carried into PowerPoint: background colours, borders, border-radius, opacity, font family/size/weight/style/colour,
  text-align, line-height, letter-spacing, uppercase, pictures, charts, speaker notes. **Not carried** (the build says so):
  gradients and background images (use an `<Art>` picture), box-shadow, transforms, CSS animation.
- `office_build(source="/work/<name>.jsx")` → `/work/<name>.pptx` and `/work/<name>.html` (the preview). It reports
  JSX errors with their line, and text under 18 px. Fix the .jsx and build again.

Fonts: the file names a family; PowerPoint uses it if the viewer has it (preview and screenshots use what the sandbox
has, with lookalikes for the Office fonts above). Use the fonts listed under Themes; never a web font. Do not list or
test the sandbox's fonts.

## Editing

- A deck you built (it has a `.jsx` source, or an older `.deck` folder): change the source, never the .pptx: `edit`
  the .jsx (or the slide/design.xml files of a .deck folder), then `office_build` once. Never inspect or patch the
  built .pptx with bash, officecli or office_run.
- A .pptx the user brought (no source): one `office_run` script does the whole job. Find what to change
  with `d.query(...)` or `d.view("annotated")`, change it, and end with `d.screenshot(grid=True)` to see the result:
  ```python
  d = office.open("/work/q3.pptx")
  for s in d.query('shape:contains("2025")'):
      d.set(s.path, text=s.text.replace("2025", "2026"))
  t = "/slide[4]/table[1]"
  for name, v in rows:                      # rows from the user's data
      d.add(t, "row", c1=name, c2=v)        # unsure of a prop? print(office.help("pptx", "row"))
  d.screenshot(grid=True)
  ```
- If `office_build` says the .pptx changed outside its source (the user edited it), edit it with `office_run`
  instead of rebuilding, unless the user wants it rebuilt.
