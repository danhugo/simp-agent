// a helmet that covers the face down to the eyes: a shell over the whole head and forehead, eye holes, the mouth open
const c = "#3f6f8f";
let shell = H.shell(H.sphere(p, [0, 0.04, 0], 1.08), 0.06);  // over the head and the forehead
shell = Math.max(shell, -0.12 - p[1]);  // it ends at the cheeks, so the mouth stays open
for (const x of [-0.3, 0.3]) shell = Math.max(shell, -H.sphere(p, [x, 0.03, 1.02], 0.33));  // an eye hole each, a bit bigger than the eye
const crest = [Math.max(H.box(p, [0, 0.95, 0], [0.06, 0.25, 0.75]), -H.head(p) - 0.02), "#d9b54a"];  // a fin over the top
return H.union([shell, c], crest);
