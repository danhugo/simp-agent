// TECHNIQUE, hair that flows from a parting: locks start at the part line and arc out and down in one piece, seams follow them
const C = "#6a7a8c", D = "#4c5866", L = "#93a3b4";
const r = (i) => { const s = Math.sin(i * 47.9 + 2.3) * 43758.5453; return s - Math.floor(s); };
// a thin base over the top and back only (under the locks, so no scalp shows); the locks make the edge over the face
let d = Math.max(H.shell(H.sphere(p, [0, 0.04, -0.04], 1.02), 0.04), 0.55 * p[2] - 0.85 * p[1] + 0.2, -0.15 - p[1]);
for (const side of [-1, 1]) for (let i = 0; i < 6; i++) {  // each side: locks along the part, every one different
  const z = 0.7 - i * 0.3 + (r(i + side) - 0.5) * 0.06, y0 = Math.sqrt(Math.max(0.05, 1.04 - z * z));
  const root = [side * 0.05, y0 + 0.02, z];
  const tip = [side * (1.05 + r(i + 10 + side) * 0.15), (z > 0.4 ? 0.38 : 0.0) + r(i + 20 + side) * 0.2, z * 0.9 - 0.05];
  d = H.smooth([d, C], [H.lock(p, root, tip, 0.22 + r(i + 30 + side) * 0.06, [side * 0.75, y0 + 0.25, z * 0.95]), C], 0.03)[0];
}
const part = p[1] > 0.5 && Math.abs(p[0]) < 0.05;  // the parting: a dark seam
const lane = (0.7 - p[2]) / 0.3 - Math.round((0.7 - p[2]) / 0.3);  // between neighbouring locks
const seam = p[1] > 0.5 && Math.abs(p[0]) > 0.12 && Math.abs(lane) > 0.38;
d += seam ? 0.02 : part ? 0.03 : 0;
return [d, part || seam ? D : p[1] < 0.15 ? D : p[1] > 0.95 && p[2] > 0 ? L : C];
