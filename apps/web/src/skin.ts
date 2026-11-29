/**
 * Persona outfits: LLM-written JavaScript (the body of `wear(p, H)`), a signed-distance function in head space
 * (head = unit sphere, +y up, +x right of the picture, +z out of the face). Mascot3D ray-marches it into the same
 * pixel grid, 4-tone palette and outline as the head. The code is the model's, run in this page: the user accepted
 * that risk; we only hide the obvious globals and check the result's shape before using it.
 */
export type Part = [number, string] | null;
export type Box = { lo: number[]; hi: number[] };
/** An outfit; `boxes` (head space) hold all of it, one per slot, so the renderer marches only where a ray is inside one. */
export type Wear = ((p: number[]) => Part) & { boxes?: Box[]; grid?: number[]; solid?: { lo: number[]; n: number[]; dist: Float32Array } };
type V = number[];

const len = (x: number, y: number, z: number) => Math.sqrt(x * x + y * y + z * z);  // Math.hypot is several times slower
const sub = (p: V, c: V) => [p[0] - c[0], p[1] - c[1], p[2] - c[2]];

export const H = {
  sphere: (p: V, c: V, r: number) => len(p[0] - c[0], p[1] - c[1], p[2] - c[2]) - r,
  box: (p: V, c: V, h: V) => {
    const q = sub(p, c).map((v, i) => Math.abs(v) - h[i]);
    return len(Math.max(q[0], 0), Math.max(q[1], 0), Math.max(q[2], 0)) + Math.min(Math.max(q[0], q[1], q[2]), 0);
  },
  rbox: (p: V, c: V, h: V, r: number) => H.box(p, c, h.map((v) => Math.max(v - r, 0))) - r,
  cyl: (p: V, c: V, r: number, hh: number) => {
    const q = sub(p, c), dx = Math.hypot(q[0], q[2]) - r, dy = Math.abs(q[1]) - hh;
    return Math.min(Math.max(dx, dy), 0) + Math.hypot(Math.max(dx, 0), Math.max(dy, 0));
  },
  cone: (p: V, c: V, r: number, h: number) => {
    const q = sub(p, c), y = q[1], rr = Math.hypot(q[0], q[2]);
    // a cone as the intersection of its slanted side and the base plane (good enough for sphere tracing)
    const side = (rr * h - (h - y) * r) / Math.hypot(h, r);
    return Math.max(side, -y, y - h);
  },
  torus: (p: V, c: V, R: number, r: number) => {
    const q = sub(p, c);
    return Math.hypot(Math.hypot(q[0], q[2]) - R, q[1]) - r;
  },
  /** a tapered lock of hair (or spike, horn): from root a (thickness r) to the pointed tip b, bent toward m if given */
  lock: (p: V, a: V, b: V, r: number, m?: V) => {
    // hot path (called several times per sample, ~100k samples per bake): plain numbers, no arrays
    const mx = m ? m[0] : (a[0] + b[0]) / 2, my = m ? m[1] : (a[1] + b[1]) / 2, mz = m ? m[2] : (a[2] + b[2]) / 2;
    let best = 9, px = a[0], py = a[1], pz = a[2];
    for (let i = 1; i <= 8; i++) {
      const t = i / 8, u = 1 - t, A = u * u, B = 2 * u * t, C = t * t;
      const cx = A * a[0] + B * mx + C * b[0], cy = A * a[1] + B * my + C * b[1], cz = A * a[2] + B * mz + C * b[2];
      const dx = cx - px, dy = cy - py, dz = cz - pz, qx = p[0] - px, qy = p[1] - py, qz = p[2] - pz;
      const L = dx * dx + dy * dy + dz * dz || 1;
      let h = (qx * dx + qy * dy + qz * dz) / L;
      h = h < 0 ? 0 : h > 1 ? 1 : h;
      const ex = qx - dx * h, ey = qy - dy * h, ez = qz - dz * h;
      const d = Math.sqrt(ex * ex + ey * ey + ez * ez) - r * (1 - (i - 1 + h) / 8);
      if (d < best) best = d;
      px = cx; py = cy; pz = cz;
    }
    return best;
  },
  shell: (d: number, t: number) => Math.abs(d) - t,
  tilt: (p: V, c: V, ax: "x" | "y" | "z", deg: number) => {
    const a = (-deg * Math.PI) / 180, s = Math.sin(a), k = Math.cos(a), q = sub(p, c);
    const [i, j] = ax === "x" ? [1, 2] : ax === "y" ? [2, 0] : [0, 1];
    const r = [...q];
    r[i] = q[i] * k - q[j] * s; r[j] = q[i] * s + q[j] * k;
    return [r[0] + c[0], r[1] + c[1], r[2] + c[2]];
  },
  union: (...parts: Part[]): Part => {
    let best: Part = null;
    for (const x of parts) if (x && (!best || x[0] <= best[0])) best = x;  // a tie goes to the LATER part: it is drawn over
    return best;
  },
  cut: (a: Part, d: number): Part => (a ? [Math.max(a[0], -d), a[1]] : null),
  /** keep only the piece of part a above / below height y0 */
  above: (a: Part, p: V, y0: number): Part => (a ? [Math.max(a[0], y0 - p[1]), a[1]] : null),
  below: (a: Part, p: V, y0: number): Part => (a ? [Math.max(a[0], p[1] - y0), a[1]] : null),
  smooth: (a: Part, b: Part, k: number): Part => {
    if (!a || !b) return a ?? b;
    const h = Math.max(0, Math.min(1, 0.5 + (0.5 * (b[0] - a[0])) / k));
    return [b[0] * (1 - h) + a[0] * h - k * h * (1 - h), h > 0.5 ? a[1] : b[1]];
  },
  head: (p: V) => len(p[0], p[1], p[2]) - 1,
};

const HIDDEN = ["window", "document", "globalThis", "self", "fetch", "XMLHttpRequest", "WebSocket", "localStorage",
  "sessionStorage", "indexedDB", "navigator", "location", "importScripts", "Function"];

export type Slot = "hat" | "bottom";
/** Face paint: a color (or "skin" to clear the blush there, or null) at a point of the face, in degrees. */
export type Paint = (lon: number, lat: number) => string | null;

/** What a slot's code actually draws, measured by sampling: what the model gets back to "see" its work. */
export interface Report { bbox: [number[], number[]]; colors: string[]; touchesHead: boolean; volume: number }

/** Compile and check one slot's code. Throws a message the model can act on (with the measured report). */
export function compileSkin(code: string, slot?: Slot): Wear {
  let fn: (...a: unknown[]) => unknown;
  try {
    fn = new Function("p", "H", ...HIDDEN, `"use strict";\n${code}`) as typeof fn;
  } catch (e) {
    throw new Error(`syntax error: ${(e as Error).message}`);
  }
  const wear: Wear = (p) => fn(p, H) as Part;
  // shape and speed check on random points in the allowed box, measuring what is drawn
  let rnd = 12345;
  const r = () => ((rnd = (rnd * 16807) % 2147483647) / 2147483647);
  const t0 = performance.now();
  const lo = [9, 9, 9], hi = [-9, -9, -9], colors = new Set<string>();
  let inside = 0, touches = false, misplaced = 0, near = 0;
  const N = 4000;
  for (let i = 0; i < N; i++) {
    const p = [r() * 3.6 - 1.8, r() * 3.8 - 1.9, r() * 3.6 - 1.8];
    let out: unknown;
    try { out = wear(p); } catch (e) { throw new Error(`threw at p=${JSON.stringify(p.map((v) => +v.toFixed(2)))}: ${(e as Error).message}`); }
    if (out === null || out === undefined) continue;
    if (!Array.isArray(out) || typeof out[0] !== "number" || !Number.isFinite(out[0]) || typeof out[1] !== "string" || !/^#[0-9a-f]{6}$/i.test(out[1]))
      throw new Error(`must return null or [finiteNumber, "#rrggbb"], got ${JSON.stringify(out)?.slice(0, 120)}`);
    if (out[0] < 0.03) near++;  // the renderer draws a surface wherever the distance gets this small
    if (out[0] >= 0) continue;
    inside++; colors.add(out[1].toLowerCase());
    p.forEach((v, k) => { lo[k] = Math.min(lo[k], v); hi[k] = Math.max(hi[k], v); });
    if (Math.hypot(p[0], p[1], p[2]) < 1.2) touches = true;
    if ((slot === "hat" && p[1] < -1.5) || (slot === "bottom" && p[1] > -0.15)) misplaced++;
  }
  const ms = performance.now() - t0;
  if (ms > 160) throw new Error(`too slow: ${N} calls took ${ms.toFixed(0)} ms (budget 160 ms); simplify the code`);
  if (near > inside * 3 + 200) throw new Error(`the distance is near zero far away from any part (${near} of ${N} samples are under 0.03, only ${inside} inside), so it would cover the whole picture: return the real distance to each part, never a tiny constant like Math.min(d, 0.001)`);
  if (!inside) throw new Error("it is empty: no sampled point was inside any part (distance < 0). Parts are probably too thin (< 0.05) or outside the allowed box");
  const f = (v: number) => +v.toFixed(2);
  const report: Report = { bbox: [lo.map(f), hi.map(f)], colors: [...colors].slice(0, 8), touchesHead: touches, volume: f((inside / N) * 3.6 * 3.8 * 3.6) };
  const seen = `Measured: it fills x ${report.bbox[0][0]}..${report.bbox[1][0]}, y ${report.bbox[0][1]}..${report.bbox[1][1]}, z ${report.bbox[0][2]}..${report.bbox[1][2]}; colors ${report.colors.join(" ")}; volume ${report.volume}; ${touches ? "touches" : "does NOT touch"} the head.`;
  // the eyes must show: nothing may sit just in front of them (a small disc around each eye); the rest of the face is
  // free, so hair and headwear can fall over the forehead and the sides of the face
  for (let lat = -6; lat <= 10; lat += 4) for (let lon = 8; lon <= 28; lon += 4) for (const s of [-1, 1]) {
    if (Math.hypot(lon - 18, lat - 2) > 9) continue;
    const a = (s * lon * Math.PI) / 180, b = (lat * Math.PI) / 180, q = [1.04 * Math.cos(b) * Math.sin(a), 1.04 * Math.sin(b), 1.04 * Math.cos(b) * Math.cos(a)];
    const out = wear(q);
    if (out && out[0] < 0) throw new Error(`it covers the eyes: point [${q.map((v) => v.toFixed(2)).join(", ")}] just in front of an eye is inside the ${out[1]} part. The eyes (around (+-0.3, 0.03, 0.95)) must stay visible; give a mask or visor eye holes, or end the hair above them. ${seen}`);
  }
  if (slot && !touches) throw new Error(`it floats: no part touches the head (sphere of radius 1). ${seen}`);
  if (slot && misplaced / inside > 0.08) throw new Error(slot === "hat"
    ? `${Math.round((misplaced / inside) * 100)}% of the hat/hair is below y = -1.5; keep it above that. ${seen}`
    : `${Math.round((misplaced / inside) * 100)}% of the bottom is above y = -0.15, over the face; it stays below y = -0.3 (use H.below). ${seen}`);
  // sampled extent, padded by a few sample spacings so thin edges between samples stay inside
  const blo = lo.map((v) => v - 0.2), bhi = hi.map((v) => v + 0.2);
  // random samples can miss thin parts at the edges (a brim, a feather), and whatever sticks out of the box is
  // never drawn: push each face out while the outfit still crosses it
  const G = 24, LIM = [[-2, 2], [-2, 2.1], [-2, 2]];
  for (let k = 0; k < 3; k++) for (const side of [0, 1]) {
    for (let step = 0; step < 20; step++) {
      const b = side ? bhi : blo, i = (k + 1) % 3, j = (k + 2) % 3;
      if (side ? b[k] >= LIM[k][1] : b[k] <= LIM[k][0]) break;
      let crosses = false;
      for (let a = 0; a <= G && !crosses; a++) for (let c = 0; c <= G && !crosses; c++) {
        const p = [0, 0, 0];
        p[k] = b[k]; p[i] = blo[i] + ((bhi[i] - blo[i]) * a) / G; p[j] = blo[j] + ((bhi[j] - blo[j]) * c) / G;
        const out = wear(p);
        crosses = !!out && out[0] < 0.05;
      }
      if (!crosses) break;
      b[k] = side ? Math.min(LIM[k][1], b[k] + 0.15) : Math.max(LIM[k][0], b[k] - 0.15);
    }
  }
  wear.boxes = [{ lo: blo, hi: bhi }];
  if (report.volume < 0.02) throw new Error(`it is too small to see at 48 pixels (volume ${report.volume}); make the parts chunkier. ${seen}`);
  return wear;
}

/** One slot's code as a standalone object: checked, then baked into its own grid. Throws like compileSkin. */
// baking is the slow part (it calls the model's code ~100k times): the same code gives the same piece, so keep the
// last few, and going back to a version or a saved piece is instant
const items = new Map<string, Wear>();
/**
 * How the face paint meets the top: the skin seen through the top's openings, from the front and from the head turned
 * both ways (a top floats a little off the head, so a turned head shows skin further to the side). A mask painted only
 * over part of that leaves bare patches; returns a note for the model, or "" when it is all painted or none of it.
 */
export function faceThroughTop(top: Wear, paint: Paint | null): string {
  // the head turns up to about 40 degrees each way and tilts up to about 28 (see Mascot3D): look from all of those
  const rad = Math.PI / 180, seen = new Set<string>();
  for (const yaw of [-42, -21, 0, 21, 42]) for (const pitch of [-28, 0, 28]) {
    const view = [Math.sin(yaw * rad) * Math.cos(pitch * rad), Math.sin(pitch * rad), Math.cos(yaw * rad) * Math.cos(pitch * rad)];
    for (let lat = -40; lat <= 60; lat += 3) for (let lon = -120; lon <= 120; lon += 3) {
      const n = [Math.cos(lat * rad) * Math.sin(lon * rad), Math.sin(lat * rad), Math.cos(lat * rad) * Math.cos(lon * rad)];
      // faces away at this turn; grazing skin at the far edge counts too (that is where a turned head shows the far ear,
      // and the light from the upper left makes it stand out on that side)
      if (n[0] * view[0] + n[1] * view[1] + n[2] * view[2] < 0.03) continue;
      let blocked = false;
      for (let t = 0.02; t < 0.7 && !blocked; t += 0.03) blocked = (top([n[0] + view[0] * t, n[1] + view[1] * t, n[2] + view[2] * t])?.[0] ?? 1) < 0;
      if (!blocked) seen.add(`${lon},${lat}`);
    }
  }
  let painted = 0, behind = 0;
  for (const k of seen) {
    const [lon, lat] = k.split(",").map(Number);
    if (Math.abs(lon) > 88) { behind++; continue; }  // face paint only reaches the front half of the head
    const c = paint ? paint(lon, lat) : null;
    if (c && c !== "skin") painted++;
  }
  const share = seen.size ? painted / seen.size : 0;
  if (!paint || seen.size < 30 || share < 0.12) return "";
  // with a mask, bare skin beside or behind the ears shows as a white patch when the head turns, and paint cannot reach it
  if (behind > 4) return `with the head turned, skin beside or behind the ears shows through the top (about ${behind} spots, up to 40 degrees each way and 28 up and down); face paint cannot reach there, so close the top over that part (a smaller opening at the sides)`;
  if (share > 0.95) return "";
  const back = "";
  return `the face paint covers only ${Math.round(share * 100)}% of the skin that shows through the top's openings as the head turns (up to 40 degrees each way, 28 up and down; the top floats a little off the head, so skin beside each opening shows too)${back}; paint the mask well past the openings' edges, or drop the mask so all of it is plain skin`;
}

export const item = (code: string, slot: Slot): Wear => {
  const key = `${slot}\n${code}`;
  let w = items.get(key);
  if (!w) {
    w = attached(bake(compileSkin(code, slot)));
    items.set(key, w);
    if (items.size > 24) items.delete(items.keys().next().value!);
  }
  return w;
};

/** every part must hang together with the rest and the head: a piece floating on its own (a pom-pom, a ring) is an error */
function attached(w: Wear): Wear {
  const { lo, n, dist } = w.solid!, [nx, ny, nz] = n, N = nx * ny * nz, seen = new Uint8Array(N), stack: number[] = [];
  let inside = 0;
  for (let a = 0; a < N; a++) {
    if (dist[a] >= 0) continue;
    inside++;
    const i = Math.floor(a / (ny * nz)), j = Math.floor(a / nz) % ny, k = a % nz;
    const x = lo[0] + i * CELL, y = lo[1] + j * CELL, z = lo[2] + k * CELL;
    if (Math.hypot(x, y, z) < 1.1) { seen[a] = 1; stack.push(a); }  // touches the head
  }
  while (stack.length) {
    const a = stack.pop()!, i = Math.floor(a / (ny * nz)), j = Math.floor(a / nz) % ny, k = a % nz;
    for (const [di, dj, dk] of [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]]) {
      const I = i + di, J = j + dj, K = k + dk;
      if (I < 0 || J < 0 || K < 0 || I >= nx || J >= ny || K >= nz) continue;
      const b = (I * ny + J) * nz + K;
      if (!seen[b] && dist[b] < 0) { seen[b] = 1; stack.push(b); }
    }
  }
  let loose = 0, at: number[] | null = null;
  for (let a = 0; a < N; a++) if (dist[a] < 0 && !seen[a]) {
    loose++;
    if (!at) at = [lo[0] + Math.floor(a / (ny * nz)) * CELL, lo[1] + (Math.floor(a / nz) % ny) * CELL, lo[2] + (a % nz) * CELL];
  }
  // a few loose cells are crumbs (a knife-thin sliver left between two cut holes), not a part: erase them so they are not
  // drawn as specks over the face
  if (loose && loose <= Math.max(8, inside * 0.01)) for (let a = 0; a < N; a++) if (dist[a] < 0 && !seen[a]) dist[a] = CELL;
  if (loose > Math.max(8, inside * 0.01)) throw new Error(`a part floats on its own near [${at!.map((v) => v.toFixed(2)).join(", ")}]: every part must touch the rest of the piece (or the head), like a pom-pom sewn onto the hat; move it in or make it bigger so it overlaps`);
  return w;
}

/** Assemble: all objects merged into ONE grid (one unified 3D object), built once. Cheap on baked items. */
export const combine = (ws: (Wear | null)[]): Wear | null => {
  const list = ws.filter((w): w is Wear => !!w);
  if (!list.length) return null;
  const w: Wear = (p) => H.union(...list.map((x) => x(p)));
  if (!list.every((x) => x.boxes)) return w;
  // each piece is baked already: re-baking the union skipped thin shells (the coarse pass) and opened holes
  w.boxes = list.flatMap((x) => x.boxes!);
  return w;
};

const CELL = 0.05;  // grid spacing in head units; a screen pixel is ~0.036 at the outfit view

/**
 * Sample an outfit once on a grid over its boxes; the result answers with trilinear distance and the nearest
 * sample's color. The model's code can be slow (it is called ~30k times a frame otherwise): this makes the cost
 * one-off (~100k calls when the outfit changes) and each frame cheap.
 */
export function bake(w: Wear): Wear {
  const boxes = w.boxes!;
  const lo = [0, 1, 2].map((k) => Math.max(-2, Math.min(...boxes.map((b) => b.lo[k]))));
  const hi = [0, 1, 2].map((k) => Math.min(2.1, Math.max(...boxes.map((b) => b.hi[k]))));
  const n = lo.map((v, k) => Math.max(2, Math.ceil((hi[k] - v) / CELL) + 1));
  const [nx, ny, nz] = n, dist = new Float32Array(nx * ny * nz), col = new Uint8Array(nx * ny * nz), colors: string[] = [];
  const colorIdx = new Map<string, number>();
  const sample = (i: number, j: number, k: number) => {
    const out = w([lo[0] + i * CELL, lo[1] + j * CELL, lo[2] + k * CELL]), at = (i * ny + j) * nz + k;
    dist[at] = out ? out[0] : 1;
    if (out) {
      let c = colorIdx.get(out[1]);
      if (c === undefined) { c = colors.length; colors.push(out[1]); colorIdx.set(out[1], c); }
      col[at] = Math.min(c, 255);
    }
  };
  // coarse to fine: the model's code is slow (~30 us a call), so first sample every other grid point, then call it
  // again only near a surface; far from one (all 8 coarse corners agree and are far) the coarse values are blended
  const coarse = (m: number) => { const xs: number[] = []; for (let v = 0; v < m; v += 2) xs.push(v); if (xs[xs.length - 1] !== m - 1) xs.push(m - 1); return xs; };
  const cx = coarse(nx), cy = coarse(ny), cz = coarse(nz);
  for (const i of cx) for (const j of cy) for (const k of cz) sample(i, j, k);
  const below = (cs: number[], v: number) => { let a = 0; while (a < cs.length - 2 && cs[a + 1] <= v) a++; return a; };
  const FAR = 2.2 * CELL;  // a point is at most ~1.7 CELL from a coarse corner: past this, the corner cannot be on the other side
  for (let i = 0; i < nx; i++) {
    const ai = below(cx, i), i0 = cx[ai], i1 = cx[ai + 1] ?? i0, ti = i1 > i0 ? (i - i0) / (i1 - i0) : 0;
    for (let j = 0; j < ny; j++) {
      const aj = below(cy, j), j0 = cy[aj], j1 = cy[aj + 1] ?? j0, tj = j1 > j0 ? (j - j0) / (j1 - j0) : 0;
      for (let k = 0; k < nz; k++) {
        const ak = below(cz, k), k0 = cz[ak], k1 = cz[ak + 1] ?? k0;
        if ((i === i0 || i === i1) && (j === j0 || j === j1) && (k === k0 || k === k1)) continue;  // sampled already
        const tk = k1 > k0 ? (k - k0) / (k1 - k0) : 0;
        let far = true, pos = 0, v = 0, near = 0, best = 9;
        for (const [I, wi] of [[i0, 1 - ti], [i1, ti]]) for (const [J, wj] of [[j0, 1 - tj], [j1, tj]]) for (const [K, wk] of [[k0, 1 - tk], [k1, tk]]) {
          const at = (I * ny + J) * nz + K, d = dist[at];
          if (Math.abs(d) < FAR) far = false;
          if (d > 0) pos++;
          v += d * wi * wj * wk;
          const wt = wi * wj * wk; if (1 - wt < best) { best = 1 - wt; near = at; }
        }
        if (far && (pos === 0 || pos === 8)) { const at = (i * ny + j) * nz + k; dist[at] = v; col[at] = col[near]; }
        else sample(i, j, k);
      }
    }
  }
  const baked: Wear = (p) => {
    const fx = (p[0] - lo[0]) / CELL, fy = (p[1] - lo[1]) / CELL, fz = (p[2] - lo[2]) / CELL;
    if (fx < 0 || fy < 0 || fz < 0 || fx > nx - 1 || fy > ny - 1 || fz > nz - 1) return null;
    const i = Math.min(nx - 2, fx | 0), j = Math.min(ny - 2, fy | 0), k = Math.min(nz - 2, fz | 0);
    const x = fx - i, y = fy - j, z = fz - k, a = (i * ny + j) * nz + k, sy = nz, sx = ny * nz;
    const c00 = dist[a] * (1 - z) + dist[a + 1] * z, c01 = dist[a + sy] * (1 - z) + dist[a + sy + 1] * z;
    const c10 = dist[a + sx] * (1 - z) + dist[a + sx + 1] * z, c11 = dist[a + sx + sy] * (1 - z) + dist[a + sx + sy + 1] * z;
    const d = (c00 * (1 - y) + c01 * y) * (1 - x) + (c10 * (1 - y) + c11 * y) * x;
    const near = a + (x > 0.5 ? sx : 0) + (y > 0.5 ? sy : 0) + (z > 0.5 ? 1 : 0);
    return [d, colors[col[near]] ?? colors[0] ?? "#888888"];
  };
  baked.boxes = boxes;
  baked.grid = n;
  baked.solid = { lo, n, dist };
  return baked;
}

const PSTEP = 1.5;  // face paint table spacing in degrees (a face pixel is ~3 degrees wide)
type Pt = [number, number];
// distance on the face in degrees: lon shrinks with cos(lat) on the sphere, so strokes keep their width up and down
const fdist = (lon: number, lat: number, x: number, y: number) => Math.hypot((lon - x) * Math.cos((lat * Math.PI) / 180), lat - y);
/** Is (lon, lat) on the segment a-b, with the width going from w1 at a to w2 at b (degrees)? Returns 0..1 along it, or -1. */
function onSeg(lon: number, lat: number, a: Pt, b: Pt, w1: number, w2: number): number {
  const dx = b[0] - a[0], dy = b[1] - a[1], L = dx * dx + dy * dy;
  const t = L ? Math.max(0, Math.min(1, ((lon - a[0]) * dx + (lat - a[1]) * dy) / L)) : 0;
  return fdist(lon, lat, a[0] + dx * t, a[1] + dy * t) <= (w1 + (w2 - w1) * t) / 2 ? t : -1;
}
/** Drawing helpers for face paint: true where (lon, lat) is on the stroke. Widths are full widths in degrees. */
export const D = {
  line: (lon: number, lat: number, a: Pt, b: Pt, w1 = 4, w2 = w1) => onSeg(lon, lat, a, b, w1, w2) >= 0,
  /** a smooth curve from a to b bending toward c (a quadratic curve), width w1 -> w2; e.g. a brow tapered at both ends: w1 = w2 = 1 and wMid */
  curve: (lon: number, lat: number, a: Pt, c: Pt, b: Pt, w1 = 4, w2 = w1, wMid = (w1 + w2) / 2) => {
    const N = 12;
    let prev = a;
    for (let i = 1; i <= N; i++) {
      const t = i / N, u = 1 - t, p: Pt = [u * u * a[0] + 2 * u * t * c[0] + t * t * b[0], u * u * a[1] + 2 * u * t * c[1] + t * t * b[1]];
      const w = (k: number) => (k < 0.5 ? w1 + (wMid - w1) * k * 2 : wMid + (w2 - wMid) * (k - 0.5) * 2);
      if (onSeg(lon, lat, prev, p, w((i - 1) / N), w(t)) >= 0) return true;
      prev = p;
    }
    return false;
  },
  dot: (lon: number, lat: number, c: Pt, r = 3) => fdist(lon, lat, c[0], c[1]) <= r,
  /** a round outline: radius r (to the middle of the line), line width w; glasses rims, halos */
  ring: (lon: number, lat: number, c: Pt, r: number, w = 3) => Math.abs(fdist(lon, lat, c[0], c[1]) - r) <= w / 2,
};
/**
 * Compile and check face paint: the body of `paint(lon, lat, D)` (D: stroke helpers), lon/lat in degrees on the head sphere (lon 0 = the
 * middle of the face, + toward the picture's right; lat 0 = eye level, + up). Baked once into a table, so drawing is
 * a lookup. Throws a message the model can act on.
 */
export function compilePaint(code: string): Paint {
  let fn: (...a: unknown[]) => unknown;
  try { fn = new Function("lon", "lat", "D", ...HIDDEN, `"use strict";\n${code}`) as typeof fn; }
  catch (e) { throw new Error(`syntax error: ${(e as Error).message}`); }
  const n = Math.round(180 / PSTEP) + 1, table: (string | null)[] = new Array(n * n), t0 = performance.now();
  const colors = new Set<string>();
  let painted = 0;
  for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) {
    const lon = -90 + i * PSTEP, lat = -90 + j * PSTEP;
    let out: unknown;
    try { out = fn(lon, lat, D); } catch (e) { throw new Error(`threw at lon=${lon}, lat=${lat}: ${(e as Error).message}`); }
    if (out === null || out === undefined) { table[i * n + j] = null; continue; }
    if (typeof out !== "string" || !(out === "skin" || /^#[0-9a-f]{6}$/i.test(out)))
      throw new Error(`must return null, "skin" or "#rrggbb", got ${JSON.stringify(out)?.slice(0, 80)}`);
    table[i * n + j] = out.toLowerCase();
    if (out !== "skin") { painted++; colors.add(out.toLowerCase()); }
  }
  if (performance.now() - t0 > 300) throw new Error("too slow; simplify the code");
  if (painted < 6) throw new Error("it paints (almost) nothing: return a color where the marks are; strokes at least 4 degrees wide");
  const paint: Paint = (lon, lat) => {
    const i = Math.round((lon + 90) / PSTEP), j = Math.round((lat + 90) / PSTEP);
    return i < 0 || j < 0 || i >= n || j >= n ? null : table[i * n + j];
  };
  return paint;
}

// the saved persona's outfit and face paint, shown by every Mascot3D unless passed explicitly
let current: Wear | null = null, currentPaint: Paint | null = null;
const subs = new Set<() => void>();
export const getSkin = () => current;
export const getPaint = () => currentPaint;
export function setSkin(w: Wear | null, paint: Paint | null = currentPaint) { current = w; currentPaint = paint; subs.forEach((f) => f()); }
export function onSkin(f: () => void) { subs.add(f); return () => { subs.delete(f); }; }
