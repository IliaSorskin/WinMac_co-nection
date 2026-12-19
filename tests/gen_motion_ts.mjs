// Прогон тех же последовательностей через TypeScript-реализацию (web/src/face/motion.ts).
// Требует Node.js и esbuild (только на машине разработки): node tests/gen_motion_ts.mjs cases.json out.json
import { build } from "esbuild";
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
const here = dirname(fileURLToPath(import.meta.url));
const r = await build({ entryPoints: [join(here, "../web/src/face/motion.ts")], bundle: true, write: false, format: "esm", platform: "node" });
const mod = await import("data:text/javascript;base64," + Buffer.from(r.outputFiles[0].text).toString("base64"));
const cases = JSON.parse(readFileSync(process.argv[2], "utf8"));
const out = {};
for (const [name, seq] of Object.entries(cases)) {
  const m = new mod.MotionTracker();
  out[name] = seq.map((s) => {
    const st = m.update({ yaw: s.yaw, pitch: s.pitch, roll: s.roll }, s.t);
    return { cal: st.calibrated, dir: st.direction, nods: st.nods, shakes: st.shakes, ev: st.events,
      a: st.angles ? [st.angles.yaw, st.angles.pitch, st.angles.roll].map((x) => Math.round(x * 1e6) / 1e6) : null };
  });
}
writeFileSync(process.argv[3], JSON.stringify(out));
