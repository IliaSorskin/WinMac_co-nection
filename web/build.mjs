// Сборка клиента: node web/build.mjs  (esbuild). Готовая сборка web/dist входит в поставку,
// поэтому на компьютере пациента и для запуска сервиса Node.js не нужен.
import { build } from "esbuild";
import { cpSync, mkdirSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const dist = join(here, "dist");
rmSync(dist, { recursive: true, force: true });
mkdirSync(join(dist, "assets"), { recursive: true });
const common = { bundle: true, minify: true, sourcemap: false, target: ["chrome110", "edge110"], logLevel: "info",
  define: { "process.env.NODE_ENV": '"production"' } };
await build({ ...common, entryPoints: [join(here, "src/main.tsx")], outfile: join(dist, "assets/app.js"), format: "esm", jsx: "automatic" });
await build({ ...common, entryPoints: [join(here, "src/face/worker.ts")], outfile: join(dist, "assets/face-worker.js"), format: "iife" });
cpSync(join(here, "public/index.html"), join(dist, "index.html"));
cpSync(join(here, "public/styles.css"), join(dist, "assets/styles.css"));
cpSync(join(here, "public/audio-worklet.js"), join(dist, "assets/audio-worklet.js"));
console.log("web/dist готов");
