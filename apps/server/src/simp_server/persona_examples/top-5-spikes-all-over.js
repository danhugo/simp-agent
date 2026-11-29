// TECHNIQUE, hair whose flow is up and out: spikes rise from the whole upper head (sides and back too), roots blended
const C = "#8a6a4c", D = "#64482f", L = "#b08c66";
const r = (i) => { const s = Math.sin(i * 29.3 + 1.7) * 43758.5453; return s - Math.floor(s); };
// a base over the top and back only, under the spikes; the spikes themselves make the edge over the face
let d = Math.max(H.shell(H.sphere(p, [0, 0.05, -0.03], 1.04), 0.06), 0.55 * p[2] - 0.85 * p[1] + 0.25, -0.05 - p[1]);
for (let i = 0; i < 18; i++) {
  const u = 0.15 + r(i) * 0.83, t = (r(i + 40) - 0.5) * 2 * Math.PI, s = Math.sqrt(1 - u * u);
  const n = [s * Math.sin(t), u, s * Math.cos(t) - 0.05];
  if (n[2] > 0.6 && n[1] < 0.5) continue;  // no spike starts on the face itself
  const len = 0.45 + r(i + 70) * 0.4, lift = 0.4 + u * 0.6;
  const root = [n[0] * 0.95, n[1] * 0.95, n[2] * 0.95];
  const tip = [n[0] * (1 + len), n[1] + len * lift, n[2] * (1 + len) - 0.15];
  d = H.smooth([d, C], [H.lock(p, root, tip, 0.25 + r(i + 90) * 0.06), C], 0.05)[0];
}
return [d, p[1] < 0.6 ? D : p[1] > 1.35 ? L : C];
