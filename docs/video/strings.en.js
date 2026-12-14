/* On-screen text of the explainer, English. Same keys as strings.nl.js; render with `node render.mjs --lang en`. */
window.STRINGS = {
  lang: "en",
  title: "crewhub-loops",
  what: ["One inbox for you and your agents."],

  node: {
    browser: ["Browser", "you"],
    tailscale: ["Tailscale Serve", "tailnet only"],
    nginx: ["nginx", "web + /api"],
    api: ["FastAPI", "one API"],
    db: ["SQLite", "WAL"],
    uploads: ["Uploads", "local"],
    herdr: ["herdr", "leads"],
    cli: ["crewhub", "CLI"],
    socket: ["Unix socket", "key per agent"],
    probe: ["team probe", "every 30 s"],
    postman: ["postman", "Haiku"],
  },
  edge: { events: "events · NDJSON", line: "one herdr line" },

  how1: ["You through the browser,", "the agents through the CLI."],
  how2: ["postman pings the lead,", "the team probe sees who is working."],

  use1: ["Ask on the dashboard:", "it becomes a ticket for the lead."],
  use2: ["The lead replies in the thread", "and reports under Progress."],
  use3: ["The agent moves it to Review.", "Approve? Drag it to Done."],
  use4: ["Waiting on you: what needs your answer."],
  use5: ["Team: who works on what."],

  safe: ["Tailnet only, login required.", "Keys stay secret, attachments local."],

  end: ["Questions? Ask kite-lead."],
};
