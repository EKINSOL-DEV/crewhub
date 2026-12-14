/* Captures the app screens the explainer animates (CL-9; CL-705: made again on a seeded THROWAWAY server, with made-up data only).
   It drives a server you started yourself with scripts/shots/seed.py (world "board": the owner alice, the member bob, the lead cards-lead,
   the projects Acme Cards and Acme Routes; every name in it is made up) and `vite preview` in front of it, and adds the agents' side through the
   PUBLIC API of that server only: three agent keys it makes there (team-probe, cards-lead, postman), the postman's forward, the lead's reply
   and progress, the team probe's snapshots. The keys are made in memory, registered by their digest, and never printed or written.
     # 1. a seeded server (its own new folder, its own port; stop it by its own pid):
     services/api/.venv/bin/python scripts/shots/seed.py up --dir <new folder> --world board --port 47401 >log 2>&1 &  echo $! >pid
     # 2. the web in front of it (apps/web built; stop it by its own pid):
     (cd apps/web && CHL_PREVIEW_PORT=47402 CHL_API_PORT=47401 npx vite preview --strictPort) >log 2>&1 &  echo $! >pid
     # 3. this script, once per language (a FRESH seeded server each time: the ask it sends becomes a ticket):
     node docs/video/capture.mjs --lang nl --dir <the seed's folder>     # writes docs/video/screens/*.png and screens/boxes.json
   Options: --api-port (47401), --web-port (47402). It refuses any other port and never touches anything but those two.
   Dark theme, 1920x1080 at device scale 2 (crisp when the video zooms in). The question typed into the dashboard is in the language of
   the render (--lang), and so are the lead's reply and progress lines; the app's own UI stays English. */
import { createHash, randomBytes } from "node:crypto";
import { mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const web = fileURLToPath(new URL("../../apps/web/", import.meta.url));
const { chromium } = createRequire(`${web}package.json`)("@playwright/test");

const args = process.argv.slice(2);
const opt = (name, fallback) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : fallback;
};
const lang = opt("lang", "nl");
if (!["nl", "en"].includes(lang)) throw new Error("--lang is nl or en");
const seedDir = opt("dir", null);
if (!seedDir) throw new Error("--dir <the seed's folder> is needed (its session.cookie signs in as alice)");
const API_PORT = Number(opt("api-port", 47401));
const WEB_PORT = Number(opt("web-port", API_PORT + 1));
if (![47401, 47402].includes(API_PORT) || WEB_PORT !== API_PORT + 1) throw new Error("the ports are the seed's own: --api-port 47401 or 47402, the web on the next one");
const API = `http://127.0.0.1:${API_PORT}`;
const BASE = `http://127.0.0.1:${WEB_PORT}`;
const OUT = `${here}screens/`;
const PROJECT = "acme-cards";
const LEAD = "cards-lead";
const OWNER = "alice";

/* Every text this script puts into the made-up world, per language. No real name, place, URL or folder. */
const TEXT = {
  nl: {
    ask: "Waarom is de export zo traag?",
    reply: "Nagespeeld: de export rendert elke pagina twee keer. De fix is onderweg.",
    start: "start: ik zoek waar de export zijn tijd verliest",
    dev1: (k) => `bezig: ${k} meet de export per pagina`,
    dev2: (k) => `bezig: ${k} test de fix op honderd kaarten`,
    question: "Mogen de standaardwaarden per gebruiker de projectinstelling overschrijven?",
    leadLine: "bezig: kijkt de review van de export na",
    devIdle: "wacht op de volgende taak",
    devFix: "bezig: zet de fix klaar voor review",
    moss: "bezig: zet de nachtelijke export klaar",
  },
  en: {
    ask: "Why is the export so slow?",
    reply: "Reproduced: the export renders every page twice. A fix is on its way.",
    start: "start: finding where the export loses its time",
    dev1: (k) => `working: ${k} timing the export per page`,
    dev2: (k) => `working: ${k} testing the fix on a hundred cards`,
    question: "May the per-user defaults override the project setting?",
    leadLine: "working: reviewing the export fix",
    devIdle: "waiting for the next task",
    devFix: "working: getting the fix ready for review",
    moss: "working: preparing the nightly export",
  },
}[lang];

const FREEZE_CSS = `*, *::before, *::after { transition: none !important; caret-color: transparent !important; }
  html { scrollbar-width: none !important; } ::-webkit-scrollbar { display: none !important; }`;

const cookie = (await readFile(`${seedDir}/session.cookie`, "utf8")).trim();
if (!/^[A-Za-z0-9._~:-]+$/.test(cookie)) throw new Error("the seed's session.cookie does not look like a session value");

/* The throwaway API: as the owner (its session cookie) or as an agent (a key made here). */
async function call(method, path, body, key = null) {
  const headers = { "Content-Type": "application/json", Origin: API };
  if (key) headers.Authorization = `Bearer ${key}`;
  else headers.Cookie = `chl_session=${cookie}`;
  const r = await fetch(`${API}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (r.status === 204) return null;
  const text = await r.text();
  if (!r.ok) throw new Error(`${method} ${path}: ${r.status} ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : null;
}
async function keyFor(agent) {
  const key = `chl_${randomBytes(32).toString("base64url")}`;
  await call("POST", `/api/agents/${agent}/keys`, { digest: createHash("sha256").update(key).digest("hex") });
  return key; // kept in memory only
}
const ticket = async (ref) => (await call("GET", `/api/tickets/${ref}`)).ticket;
async function snapshot(probe, sessions) {
  const agent = (name, status, contextLine, i) => ({ name, status, paneId: `p${i}`, workspaceId: "w1", contextLine });
  await call("PUT", "/api/team/snapshot", {
    v: 1,
    ts: new Date().toISOString(),
    sessions: sessions.map(([name, agents]) => ({ name, agents: agents.map((a, i) => agent(...a, i + 1)) })),
  }, probe);
}

const boxes = {};
await rm(OUT, { recursive: true, force: true });
await mkdir(OUT, { recursive: true });
const browser = await chromium.launch({ args: ["--disable-partial-raster"] });
try {
  const context = await browser.newContext({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 2, colorScheme: "dark", reducedMotion: "no-preference" });
  await context.addCookies([{ name: "chl_session", value: cookie, url: BASE }]);
  const page = await context.newPage();
  async function open(path, ready) {
    await page.goto(`${BASE}${path}`);
    await page.addStyleTag({ content: FREEZE_CSS });
    await page.locator(ready).first().waitFor();
    await page.evaluate(() => document.fonts.ready);
    await page.mouse.move(1919, 1079);
    await page.waitForTimeout(800);
  }
  async function shot(name, fullPage = false) {
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))));
    await page.screenshot({ path: `${OUT}${name}.png`, animations: "disabled", caret: "hide", fullPage });
    if (fullPage) boxes[`${name}Height`] = await page.evaluate(() => document.documentElement.scrollHeight);
  }
  async function box(name, locator) {
    const b = await locator.first().boundingBox();
    if (!b) throw new Error(`no box for ${name}`);
    boxes[name] = { x: Math.round(b.x), y: Math.round(b.y), w: Math.round(b.width), h: Math.round(b.height) };
  }

  /* the seeded install still has its setup wizard open (its lead step pending), which turns the quick ask off: dismissed, as the owner would */
  await call("POST", "/api/onboarding/dismiss");
  const probe = await keyFor("team-probe");
  const lead = await keyFor(LEAD);
  const postman = await keyFor("postman");
  await call("POST", "/api/agents", { name: "moss-lead", displayName: "moss-lead", herdrSession: "night-shift", role: "lead" });
  /* the lead asks alice a question on a planned ticket (it shows under Waiting on you) */
  const columns = (await call("GET", `/api/board/${PROJECT}`)).columns;
  const planned = columns.find((c) => c.status === "planned").tickets.find((c) => c.title === "Per-user export defaults");
  await call("POST", `/api/tickets/${planned.key}/progress`, { kind: "question", text: TEXT.question, addressee: OWNER }, lead);

  /* 1. Dashboard: the quick ask, typed and sent to the Acme Cards lead */
  await open("/", "form.quickask");
  await box("ask", page.locator("form.quickask"));
  await box("askText", page.getByLabel("Your question or request"));
  await box("askSend", page.getByRole("button", { name: "Send" }));
  await box("waitingNav", page.getByRole("navigation", { name: "Workspace" }).getByRole("link", { name: "Waiting on you" }));
  await shot("dashboard");
  await page.getByLabel("To", { exact: true }).selectOption(PROJECT);
  await page.getByLabel("Your question or request").fill(TEXT.ask);
  await page.waitForTimeout(300);
  await box("askResolved", page.getByTestId("ask-resolved"));
  await shot("dashboard-typed");
  await page.getByRole("button", { name: "Send" }).click();
  await page.locator(".toast").waitFor();
  await page.waitForTimeout(300);
  await box("toast", page.locator(".toast"));
  await box("askSent", page.locator("p.ask-sent"));
  await shot("dashboard-sent");
  const key = (await page.getByTestId("ask-ticket-link").textContent()).trim();
  if (!/^CD-\d+$/.test(key)) throw new Error(`the ask did not become an Acme Cards ticket (${key})`);
  const asked = await ticket(key);

  /* 2. The agents' side, on this throwaway server only: the postman forwards the ask, the lead takes it, replies and reports */
  let forwarded = false;
  for (let i = 0; i < 60 && !forwarded; i++) {
    const claim = await call("POST", "/api/deliveries/claim", undefined, postman);
    if (!claim) break;
    await call("POST", `/api/deliveries/${claim.delivery.id}/forwarded`, { attemptId: claim.attemptId }, postman);
    forwarded = JSON.stringify(claim.delivery).includes(asked.id);
  }
  if (!forwarded) throw new Error(`no delivery of ${key} was forwarded`);
  let t = await ticket(key);
  await call("POST", `/api/tickets/${key}/move`, { status: "in_progress", afterId: null, version: t.version }, lead);
  await call("POST", `/api/tickets/${key}/comments`, { bodyMarkdown: TEXT.reply }, lead);
  await call("POST", `/api/tickets/${key}/progress`, { text: TEXT.start }, lead);
  const working = () =>
    snapshot(probe, [["acme-shots", [[LEAD, "working", TEXT.leadLine], ["cards-dev-1", "working", TEXT.dev1(key)], ["cards-dev-2", "working", TEXT.dev2(key)]]]]);
  await working();

  /* 3. Ticket: the thread (the postman's "forwarded", the lead's reply) and the Progress tab, the agent working */
  await open(`/t/${key}`, "h1"); /* the working chip sits in a row that only the phone layout shows (ticket.css); the video does not point at it */
  await box("tabs", page.getByRole("tablist", { name: "Activity filter" }));
  await box("thread", page.getByRole("tabpanel"));
  await box("forwarded", page.getByText(`Forwarded to ${LEAD}`));
  await box("leadReply", page.locator(".comment-main").filter({ hasText: TEXT.reply }));
  await shot("ticket", true);
  await page.getByRole("tab", { name: "Progress" }).click();
  await page.getByTestId("progress-item").nth(2).waitFor();
  await page.mouse.move(1919, 1079);
  await page.waitForTimeout(300);
  await box("progressFirst", page.getByTestId("progress-item").nth(0));
  await box("progressThird", page.getByTestId("progress-item").nth(2));
  await shot("ticket-progress", true);

  /* 4. Board: the card with the working agent (spinner); the agent is done and moves it to Review, waiting on alice; alice drags it to Done */
  await working();
  await open(`/p/${PROJECT}`, `[data-card-id="${asked.id}"] .spinner`);
  await box("cardWorking", page.locator(`[data-card-id="${asked.id}"]`));
  await box("spinner", page.locator(`[data-card-id="${asked.id}"] .spinner`));
  await box("colDone", page.locator(".column[data-status=done]"));
  await shot("board");
  await snapshot(probe, [["acme-shots", [[LEAD, "idle", TEXT.devIdle], ["cards-dev-1", "idle", TEXT.devIdle], ["cards-dev-2", "idle", TEXT.devIdle]]]]);
  await open(`/p/${PROJECT}`, `[data-card-id="${asked.id}"]`);
  if (await page.locator(`[data-card-id="${asked.id}"] .spinner`).count()) throw new Error("the spinner is still there after the idle snapshot");
  await box("cardFrom", page.locator(`[data-card-id="${asked.id}"]`));
  await shot("board-idle");
  t = await ticket(key);
  await call("POST", `/api/tickets/${key}/move`, { status: "review", afterId: null, version: t.version }, lead);
  t = await ticket(key);
  await call("PATCH", `/api/tickets/${key}`, { version: t.version, waitingOnId: OWNER }, lead);
  await open(`/p/${PROJECT}`, `.column[data-status=review] [data-card-id="${asked.id}"]`);
  await box("cardReview", page.locator(`[data-card-id="${asked.id}"]`));
  await box("reviewChip", page.locator(`[data-card-id="${asked.id}"] .chip-waiting[data-me]`));
  await box("colReview", page.locator(".column[data-status=review]"));
  await shot("board-review");
  /* dnd-kit needs a real pointer path: press, nudge, move, release */
  const a = boxes.cardReview;
  const b = boxes.colDone;
  await page.mouse.move(a.x + a.w / 2, a.y + a.h / 2);
  await page.mouse.down();
  await page.mouse.move(a.x + a.w / 2 + 12, a.y + a.h / 2 + 12, { steps: 4 });
  await page.mouse.move(b.x + b.w / 2, b.y + b.h / 2, { steps: 20 });
  await page.mouse.up();
  await page.locator(`.column[data-status=done] [data-card-id="${asked.id}"]`).waitFor();
  await page.waitForTimeout(800);
  await page.mouse.move(1919, 1079);
  await box("cardDone", page.locator(`[data-card-id="${asked.id}"]`));
  await shot("board-done");

  /* 5. Waiting on you: the seeded ticket that waits on alice, and the lead's question (asked at the start) */
  await open("/waiting", "[data-testid=waiting-table] tbody tr");
  await box("waitingTable", page.getByTestId("waiting-table"));
  await shot("waiting");

  /* 6. Team: two made-up herdr sessions with their lanes */
  await snapshot(probe, [
    ["acme-shots", [[LEAD, "working", TEXT.leadLine], ["cards-dev-1", "working", TEXT.devFix], ["cards-dev-2", "idle", TEXT.devIdle]]],
    ["night-shift", [["moss-lead", "working", TEXT.moss], ["moss-dev-1", "idle", TEXT.devIdle]]],
  ]);
  await open("/team", "[data-testid=team-sessions] .card");
  await box("teamSessions", page.getByTestId("team-sessions"));
  await shot("team");

  await writeFile(`${OUT}boxes.json`, `${JSON.stringify(boxes, null, 2)}\n`);
  console.log(`captured ${Object.keys(boxes).length} boxes (${lang}, the ask is ${key}) into docs/video/screens/`);
} finally {
  await browser.close();
}
