// pnpm build:xlsx-editor -> apps/server/src/simp_server/static/xlsx-editor.js (one self-contained script, committed:
// the server image has no node). The preview origin serves it to spreadsheet previews (see server.py XLSX_EDIT).
import { fileURLToPath } from "node:url";
const here = (p) => fileURLToPath(new URL(p, import.meta.url));
export default {
  configFile: false,
  publicDir: false,
  build: {
    outDir: here("../../server/src/simp_server/static"),
    emptyOutDir: false,
    lib: { entry: here("./editor.js"), formats: ["iife"], name: "simpXlsxEditor", fileName: () => "xlsx-editor.js" },
    minify: true,
  },
};
