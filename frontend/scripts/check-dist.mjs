// Build-time guard (docs/RULINGS.md C1): the shipped bundle must default to the backend, never to demo data.
// Bundles the source-selection module for production and checks what it picks with no ?data= parameter.
import { build } from "vite";
import { pathToFileURL } from "node:url";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const out = mkdtempSync(join(tmpdir(), "finboard-check-"));
try {
  await build({
    configFile: false, logLevel: "silent", mode: "production",
    build: { outDir: out, lib: { entry: "src/api/source.ts", formats: ["es"], fileName: "source" }, rollupOptions: { external: [/\.\/(http|mock)/] } },
  });
  globalThis.location = { search: "" };
  const m = await import(pathToFileURL(join(out, "source.js")).href);
  const picked = m.selectedSource();   // the real selection path, compiled for production, with no ?data= parameter
  if (picked !== "http") { console.error(`check-dist: production default is "${picked}", expected "http"`); process.exit(1); }
  console.log("check-dist: production build defaults to the backend data source");
} finally { rmSync(out, { recursive: true, force: true }); }
