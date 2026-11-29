// a hood: a thick shell over the head, open for the face, falling to the cheeks, a soft point at the back
// a hood: a thick shell over the whole head with an oval opening for the face; it falls down the back and sides
const c = "#6a4a8a";
let hood = H.shell(H.sphere(p, [0, 0.05, -0.05], 1.12), 0.07);
hood = Math.max(hood, -0.6 - p[1]);
// a hood (fabric wrapping the head) has an opening for the face: an oval around it. Hair never needs a cut like this:
// its locks end where they end.
hood = Math.max(hood, -H.sphere([p[0] * 1.15, p[1], p[2]], [0, -0.12, 1.05], 0.62));
const peak = [H.lock(p, [0, 1.05, -0.2], [0, 1.25, -0.75], 0.25, [0, 1.3, -0.4]), c];  // a soft point at the back
const rim = [Math.max(H.torus(H.tilt(p, [0, 0, 0.55], "x", 90), [0, 0, 0.55], 0.95, 0.07), -0.6 - p[1], H.sphere([p[0] * 1.15, p[1], p[2]], [0, -0.12, 1.05], 0.7)), "#8f6fb0"];  // a rim around the opening
return H.union([hood, c], peak, rim);
