/* Renders the CL-9 explainer to MP4: steps explainer.html's clock frame by frame (window.renderAt), screenshots each
   frame with Playwright and pipes the PNGs into ffmpeg (H.264, yuv420p, CRF 20, faststart). Deterministic: the page
   has no clock of its own, so the same inputs give the same video.
   Before rendering it checks the reading rule (CL-9) on the page as rendered, frame by frame, prints a table and
   stops when a text breaks it: every text fully on screen >= max(3 s, 1 s + words / 2.5 s); a caption fades in only
   after every transition before it has settled and is gone (fading out at most) before the next one starts; two
   captions appear at least 3 s apart; the video is at most 60 s.
     node docs/video/render.mjs                      # render out/explainer-nl.mp4 + poster from an existing screens/ folder
     node docs/video/render.mjs --lang en            # the English version (strings.en.js)
     node docs/video/render.mjs --check              # only the reading check (exit 1 when it fails)
   Options: --lang nl|en, --out <mp4>, --poster <png>, --poster-at <s> (default: the thread in scene 3),
   --skip-capture (accepted, no effect: render.mjs never captures; capture.mjs does), --samples <dir> (also save a PNG every --sample-every <s>, default 1, to check by
   eye), --from/--to <s> (a part, for a quick look).
   Needs a docs/video/screens/ folder (boxes.json and the PNGs) that capture.mjs made for the same language (CL-705),
   apps/web's node_modules (the Archivo font, Playwright), Playwright's Chromium and ffmpeg on PATH. */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import http from "node:http";
import { createRequire } from "node:module";
import { dirname, extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const root = fileURLToPath(new URL("../../", import.meta.url));
const { chromium } = createRequire(`${root}apps/web/package.json`)("@playwright/test");

const args = process.argv.slice(2);
const opt = (name, fallback) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : fallback;
};
const lang = opt("lang", "nl");
if (!["nl", "en"].includes(lang)) throw new Error("--lang is nl or en");
const out = opt("out", `${here}out/explainer-${lang}.mp4`);
const poster = opt("poster", out.replace(/\.mp4$/, "-poster.png"));
const samples = opt("samples", null);
const sampleEvery = Number(opt("sample-every", 1));
const checkOnly = args.includes("--check");

const run = (cmd, argv, cwd) =>
  new Promise((ok, fail) => spawn(cmd, argv, { cwd, stdio: "inherit" }).on("exit", (c) => (c === 0 ? ok() : fail(new Error(`${cmd} exited ${c}`)))));

if (!existsSync(`${here}screens/boxes.json`)) {
  console.error("No docs/video/screens/boxes.json: capture the screens first (docs/video/capture.mjs on a seeded throwaway server, see docs/video/README.md).");
  process.exit(1);
}

/* Serves the page, design/tokens.css and the Archivo font from the repo (fonts do not load from file://). */
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".png": "image/png", ".woff2": "font/woff2" };
const ALLOWED = ["docs/video/", "design/", "apps/web/node_modules/@fontsource-variable/archivo/"];
const server = http.createServer(async (req, res) => {
  const path = normalize(decodeURIComponent(new URL(req.url, "http://x").pathname)).replace(/^\/+/, "");
  if (!ALLOWED.some((p) => path.startsWith(p))) return res.writeHead(404).end();
  try {
    const body = await readFile(join(root, path));
    res.writeHead(200, { "Content-Type": TYPES[extname(path)] ?? "application/octet-stream" }).end(body);
  } catch {
    res.writeHead(404).end();
  }
});
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const base = `http://127.0.0.1:${server.address().port}`;

/* The reading rule, measured on the rendered page: steps every frame and reads the on-screen opacity of each text. */
const MAX_DURATION = 60, MIN_GAP = 3, FULL = 0.999, SEEN = 0.01, EPS = 1e-6;
async function checkReading(page) {
  const { fps, duration, motion, texts, shots } = await page.evaluate(() => window.TIMELINE());
  const frames = await page.evaluate((n) => {
    const out = [];
    for (let f = 0; f < n; f++) {
      window.renderAt(f / window.FPS);
      out.push(window.textOpacities());
    }
    return out;
  }, Math.round(duration * fps));
  const rows = texts.map((x) => {
    const seen = [], full = [];
    frames.forEach((o, f) => { if (o[x.key] > SEEN) seen.push(f); if (o[x.key] >= FULL) full.push(f); });
    const r = { ...x, appears: seen[0] / fps, fullFrom: full[0] / fps, fullTo: full.at(-1) / fps, hold: full.length / fps, problems: [] };
    if (!full.length) r.problems.push("never fully on screen");
    else if (full.at(-1) - full[0] + 1 !== full.length) r.problems.push("not one continuous hold");
    if (r.hold + EPS < x.need) r.problems.push(`hold ${r.hold.toFixed(2)} s < ${x.need.toFixed(2)} s`);
    if (x.kind === "caption") {
      /* to the frame: an eased fade-out is still at >= 0.999 on its first frame */
      const clash = motion.filter((m) => m.a < r.fullTo - 1 / fps - EPS && m.b > r.appears + EPS);
      if (clash.length) r.problems.push(`on screen during ${clash.map((m) => m.what).join(", ")}`);
      const before = motion.filter((m) => m.b <= r.appears + EPS).map((m) => m.b);
      r.settled = before.length ? r.appears - Math.max(...before) : r.appears;
    }
    return r;
  });
  const caps = rows.filter((r) => r.kind === "caption").sort((a, b) => a.appears - b.appears);
  caps.forEach((r, i) => {
    r.gap = i ? r.appears - caps[i - 1].appears : null;
    if (r.gap !== null && r.gap + EPS < MIN_GAP) r.problems.push(`${r.gap.toFixed(2)} s after ${caps[i - 1].key}`);
  });
  const f2 = (v) => (v === null || v === undefined || Number.isNaN(v) ? "" : v.toFixed(2));
  console.log(`\nreading check (${lang}): ${duration.toFixed(2)} s, ${frames.length} frames at ${fps} fps`);
  console.table(rows.map((r) => ({ text: r.key, kind: r.kind, words: r.words, "need s": f2(r.need), "hold s": f2(r.hold),
    "in at": f2(r.appears), "full to": f2(r.fullTo), "after prev s": f2(r.gap), "settled s": f2(r.settled), ok: r.problems.length ? `NO: ${r.problems.join("; ")}` : "yes" })));
  const problems = rows.flatMap((r) => r.problems.map((p) => `${r.key}: ${p}`));
  if (duration > MAX_DURATION + EPS) problems.push(`duration ${duration.toFixed(2)} s > ${MAX_DURATION} s`);
  const minHold = Math.min(...rows.map((r) => r.hold));
  console.log(`min hold ${minHold.toFixed(2)} s, min caption hold ${Math.min(...caps.map((r) => r.hold)).toFixed(2)} s, shots ${shots.map((s) => `${s.key}@${s.in.toFixed(1)}`).join(" ")}`);
  if (problems.length) throw new Error(`reading check failed:\n  ${problems.join("\n  ")}`);
  console.log("reading check ok\n");
}

const browser = await chromium.launch({ args: ["--disable-partial-raster"] });
try {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1, colorScheme: "dark" });
  page.on("pageerror", (e) => { throw e; });
  await page.goto(`${base}/docs/video/explainer.html?lang=${lang}`);
  await page.evaluate(() => window.ready);
  const fps = await page.evaluate(() => window.FPS);
  const duration = await page.evaluate(() => window.DURATION);
  const posterAt = Number(opt("poster-at", await page.evaluate(() => window.POSTER)));
  await checkReading(page);
  if (checkOnly) process.exit(0);
  const from = Number(opt("from", 0)), to = Number(opt("to", duration));
  const frameAt = async (t) => {
    await page.evaluate((s) => window.renderAt(s), t);
    return page.screenshot({ type: "png", animations: "disabled", caret: "hide" });
  };

  await mkdir(dirname(out), { recursive: true });
  if (samples) await mkdir(samples, { recursive: true });
  const ff = spawn("ffmpeg", ["-loglevel", "error", "-y", "-f", "image2pipe", "-framerate", String(fps), "-i", "-",
    "-c:v", "libx264", "-preset", "slow", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out], { stdio: ["pipe", "inherit", "inherit"] });
  const done = new Promise((ok, fail) => ff.on("exit", (c) => (c === 0 ? ok() : fail(new Error(`ffmpeg exited ${c}`)))));
  const first = Math.round(from * fps), last = Math.round(to * fps);
  for (let f = first; f < last; f++) {
    const t = f / fps;
    const png = await frameAt(t);
    if (!ff.stdin.write(png)) await new Promise((r) => ff.stdin.once("drain", r));
    if (samples && f % Math.round(sampleEvery * fps) === 0) await writeFile(join(samples, `t${t.toFixed(1).padStart(4, "0")}.png`), png);
    if (f % (5 * fps) === 0) process.stdout.write(`  ${t}s\n`);
  }
  ff.stdin.end();
  await done;
  await writeFile(poster, await frameAt(posterAt));
  console.log(`wrote ${out} (${last - first} frames) and ${poster}`);
} finally {
  await browser.close();
  server.close();
}
