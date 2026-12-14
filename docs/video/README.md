# Explainer video (CL-9)

A motion video of just under 60 s: what crewhub-loops is, how it works technically and how you use it. 1920x1080,
30 fps, no audio, on-screen text in Dutch or English (`--lang en`). The MP4 is not in the repo; render it from this
folder.

## The reading rule

Every text on screen stays fully visible for at least `max(3 s, 1 s + words / 2.5 s)`, a caption fades in only once
the motion under it has settled (it is never up during a scene change, a new screen fading in, a camera move or the
diagram building; it may only be fading out as the next transition starts), and two captions appear at least 3 s
apart. The whole video stays at most 60 s. So the timeline is laid out from the text: each caption's hold comes from
its own word count, and the Dutch and English renders each get their own timings. `render.mjs` measures the page as
rendered, frame by frame, prints a table (words, needed, hold, when it appears, time since the previous caption, time
since the last transition) and stops before rendering when anything breaks the rule. Every word costs 0.4 s, so keep
captions short. Diagram labels count too (their hold is how long the diagram stays up); the app screens' own UI text
does not.

| Scene | Beat | What |
|---|---|---|
| 1 What | 1 | brand mark, title, one line |
| 2 How it works | 2 | the architecture in two beats: your way and the agents' way in (browser → Tailscale Serve → nginx → FastAPI + SQLite; herdr → `crewhub` CLI → Unix socket), then the loops back (API events → postman → one herdr line; herdr → team probe → API) |
| 3 How you use it | 5 | real app screens (captured on a seeded throwaway server, made-up data only), the camera only moves between captions: the quick ask and its ticket; the lead's reply in the thread and the Progress tab; the agent's spinner stops, it moves its card to Review (waiting on you) and you approve by dragging it to Done; Waiting on you; Team |
| 4 Safe | 1 | tailnet only, login, keys secret, local attachments |
| 5 End card | 1 | brand mark, where to ask |

## Files

| File | Purpose |
|---|---|
| `explainer.html` | The stage and the timeline (`SHOTS`, laid out from the text). Every frame is a pure function of time (`window.renderAt(seconds)`); no CSS animation, no `requestAnimationFrame`, so renders are identical. Colours only from `design/tokens.css`, font Archivo from `apps/web`'s `@fontsource-variable/archivo`. |
| `strings.nl.js`, `strings.en.js` | All on-screen text, same keys. |
| `capture.mjs` | Captures the app screens (`screens/*.png`, `screens/boxes.json`) from a seeded THROWAWAY server: see "Capture" below. |
| `render.mjs` | Needs an existing `screens/` folder, serves the page, checks the reading rule, steps the clock frame by frame with Playwright and pipes PNG frames into `ffmpeg` (H.264, yuv420p, CRF 20, faststart). Also writes a poster PNG. |

`screens/` and `out/` are git-ignored: the captured screens are about 2.5 MB.

## Capture (CL-705): made-up data only

The screens come from the real app on a THROWAWAY server that `scripts/shots/seed.py` starts in a new folder of its own (world
`board`: the owner alice, the member bob, the lead cards-lead, the projects Acme Cards and Acme Routes; every name in it is made up).
`capture.mjs` adds the agents' side through that server's public API only: it registers three keys there (team-probe,
cards-lead, postman; made in memory, never printed or written), dismisses the seeded setup wizard, lets the postman forward
the ask, the lead reply and report progress, and the team probe report two made-up sessions (studio, night-shift). No name
of a real person, agent, session, project or board is on any screen; the diagram's lead names and the end card's name are
made up too. The question typed into the dashboard, the lead's reply and the progress lines follow `--lang`; the app's own
UI stays English.

One capture per language, each on a FRESH seed (the ask it sends becomes a ticket). Start the two servers yourself and stop
them by their own pids (never by name):

```sh
services/api/.venv/bin/python scripts/shots/seed.py up --dir <new folder> --world board --port 47401 >seed.log 2>&1 &
echo $! >seed.pid                                  # wait for <new folder>/ready
cd apps/web && CHL_PREVIEW_PORT=47402 CHL_API_PORT=47401 node_modules/.bin/vite preview --strictPort >web.log 2>&1 &
echo $! >web.pid; cd ../..
node docs/video/capture.mjs --lang nl --dir <new folder>   # -> docs/video/screens/
node docs/video/render.mjs --lang nl                        # render this language before the next capture overwrites screens/
kill $(cat web.pid) $(cat seed.pid)
```

The seed needs both ports free (start it before vite), and apps/web built (`npm run build`). The cameras of the thread and
Team shots follow the captured boxes, so a layout change in the app stays in view after a new capture.

## Render

Once: `cd apps/web && npm ci --ignore-scripts && npm run build && npx playwright install chromium`, and `ffmpeg` on PATH; then a capture (above).

```sh
node docs/video/render.mjs                    # -> docs/video/out/explainer-nl.mp4 and explainer-nl-poster.png (~1 min), from screens/
node docs/video/render.mjs --check            # only the reading check and its table (exit 1 when it fails)
node docs/video/render.mjs --samples /tmp/f   # also save a PNG every second (--sample-every <s>) to check by eye
node docs/video/render.mjs --from 20 --to 30  # a part, for a quick look
```

Other options: `--out <mp4>`, `--poster <png>`, `--poster-at <seconds>` (default: the thread in scene 3).
The page server takes a free port.

## English version

```sh
node docs/video/render.mjs --lang en          # -> docs/video/out/explainer-en.mp4
```

`--lang en` loads `strings.en.js` instead of `strings.nl.js` (the page reads `?lang=`). To change a text, edit
both files and run `--check` for both languages: a longer text makes its shot longer, and the video must stay at most
60 s. The app screens stay English (the UI has no Dutch yet).

## Changing the timeline

The timeline is `SHOTS` in `explainer.html`: per shot its text, its `lead` (the transition before the text may fade
in: a scene fading in, a new screen, a camera move, the diagram's beat building) and optionally `min` (the seconds the
action under the caption needs). Each shot's hold is the larger of the reading rule and `min`; the next shot's
transition starts when the text starts to fade out. The diagram's beats are `BEATS`, the screen shots `CUTS`, both
timed relative to their shot (`s` the transition starts, `h` the caption is fully up, `e` it starts to fade out). A
cut has its own camera (`cam`: centre in screen pixels and zoom, 1 = full width), highlights (`hl`, `spot: true` dims
the rest), a cursor path with clicks, and for a card move (the agent's or your drag) a lifted copy of the card. A
`step` cut is the same view a moment later (the text typed, the tab clicked, the card moved): the action under a
caption, not a transition. Every other cut and every camera move is registered as motion, and the check keeps
captions off it. Boxes come from `screens/boxes.json`, so a layout change in the app moves the highlights with it
after a new capture.
