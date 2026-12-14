/* On-screen text of the explainer, Dutch (the default render). Every word costs reading time (CL-9: a text holds
   1 s + words / 2.5 s, at least 3 s) and the video stays under 60 s, so keep captions short: at most 2 lines per
   caption. strings.en.js has the same keys; render.mjs --lang en picks that file. */
window.STRINGS = {
  lang: "nl",
  title: "crewhub-loops",
  what: ["Eén inbox voor jou en je agents."],

  node: {
    browser: ["Browser", "jij"],
    tailscale: ["Tailscale Serve", "alleen tailnet"],
    nginx: ["nginx", "web + /api"],
    api: ["FastAPI", "één API"],
    db: ["SQLite", "WAL"],
    uploads: ["Uploads", "lokaal"],
    herdr: ["herdr", "leads"],
    cli: ["crewhub", "CLI"],
    socket: ["Unix-socket", "key per agent"],
    probe: ["team-probe", "elke 30 s"],
    postman: ["postman", "Haiku"],
  },
  edge: { events: "events · NDJSON", line: "één herdr-regel" },

  how1: ["Jij via de browser,", "de agents via het CLI."],
  how2: ["postman verwittigt de lead,", "de team-probe ziet wie bezig is."],

  use1: ["Vraag het op het dashboard:", "een ticket voor de lead."],
  use2: ["De lead antwoordt in de thread,", "de voortgang staat onder Progress."],
  use3: ["De agent zet het in Review.", "Goedkeuren? Sleep het naar Done."],
  use4: ["Wacht op jou: wat jouw antwoord vraagt."],
  use5: ["Team: wie waaraan werkt."],

  safe: ["Alleen tailnet, altijd met login.", "Keys blijven geheim, bijlagen lokaal."],

  end: ["Vragen? Quick-ask naar kite-lead."],
};
