#!/usr/bin/env python3
"""The Mac app icon proposals of CL-454 (D, loop on paper, is icons/icon.png): the SVGs, PNGs and a contact sheet.

Run: python3 apps/desktop/scripts/make_icons.py design/tokens.css <out dir outside the repo>  (needs rsvg-convert, magick)

Every colour is read from design/tokens.css (the :root palette) at run time; none is typed in here. The SVGs it writes
hold those colours as hex, so they stay out of the repo: copy only <out>/d-loop-paper/d-loop-paper-1024.png to
src-tauri/icons/icon.png.
"""
import math
import re
import subprocess
import sys
from pathlib import Path

if len(sys.argv) != 3:
    sys.exit("usage: make_icons.py <design/tokens.css> <out dir>")
TOKENS = Path(sys.argv[1])
OUT = Path(sys.argv[2]).resolve()
OUT.mkdir(parents=True, exist_ok=True)

css = TOKENS.read_text()
root = css[css.index(":root {"):]
root = root[: root.index("}")]
P = dict(re.findall(r"--([a-z-]+):\s*(#[0-9a-fA-F]{6})\s*;", root))
for k in ("ink", "ink-soft", "ink-card", "paper", "mist", "mist-dark", "mist-text", "coral", "tangerine"):
    assert k in P, f"token --{k} missing from {TOKENS}"

# macOS icon grid (1024 canvas): the body is 824 x 824 at 100,100; Apple's rounded square is a
# continuous-corner shape, approximated here by a superellipse (n = 5).
C, BODY, OFF = 512, 824, 100


def squircle(n=5.0, steps=720):
    a = BODY / 2
    pts = []
    for i in range(steps):
        t = 2 * math.pi * i / steps
        c, s = math.cos(t), math.sin(t)
        x = C + a * math.copysign(abs(c) ** (2 / n), c)
        y = C + a * math.copysign(abs(s) ** (2 / n), s)
        pts.append(f"{x:.2f},{y:.2f}")
    return "M" + " L".join(pts) + " Z"


SHAPE = squircle()


def dot_gradient(gid, cx, cy, d):
    """CSS linear-gradient(150deg, tangerine, coral) on a d x d box, as an SVG gradient."""
    a = math.radians(150)
    vx, vy = math.sin(a), -math.cos(a)  # CSS angle: 0deg points up, clockwise
    half = (abs(d * math.sin(a)) + abs(d * math.cos(a))) / 2
    return (
        f'<linearGradient id="{gid}" gradientUnits="userSpaceOnUse" '
        f'x1="{cx - vx * half:.2f}" y1="{cy - vy * half:.2f}" x2="{cx + vx * half:.2f}" y2="{cy + vy * half:.2f}">'
        f'<stop offset="0" stop-color="{P["tangerine"]}"/><stop offset="1" stop-color="{P["coral"]}"/></linearGradient>'
    )


def ground(kind):
    """Body fill: one flat palette colour (a ramp between ink and ink-card has only 16 grey steps
    and bands visibly at 256 px)."""
    return P["ink-soft"] if kind == "ink" else P["paper"]


def svg(body_kind, marks, defs="", small=False):
    # Apple's template shadow sits inside the 1024 canvas; at 16/32 px it only blurs the edge, so the
    # small master leaves it out and uses a slightly larger body.
    shadow = "" if small else (
        f'<filter id="shadow" x="-10%" y="-10%" width="120%" height="125%">'
        f'<feDropShadow dx="0" dy="10" stdDeviation="12" flood-color="{P["ink"]}" flood-opacity="0.35"/></filter>'
    )
    # A hairline edge so the body keeps its outline on a ground of its own colour (an ink icon in a
    # dark Dock, a paper icon in a light Finder window).
    edge_colour = P["mist-dark"] if body_kind == "ink" else P["mist"]
    edge = f'<path d="{SHAPE}" fill="none" stroke="{edge_colour}" stroke-width="{24 if small else 6}"/>'
    transform = ' transform="translate(512 512) scale(1.1) translate(-512 -512)"' if small else ""
    filt = ' filter="url(#shadow)"' if not small else ""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">'
        f"<defs>{shadow}{defs}"
        f'<clipPath id="body"><path d="{SHAPE}"/></clipPath></defs>'
        f"<g{transform}>"
        f'<path d="{SHAPE}" fill="{ground(body_kind)}"{filt}/>'
        f'<g clip-path="url(#body)">{marks}</g>{edge}</g></svg>'
    )


def circle(cx, cy, r, fill):
    return f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="{fill}"/>'


def arc(r, start_deg, end_deg, width, colour):
    """An open orbit from start to end (degrees, 0 = up, clockwise), round caps."""
    def pt(deg):
        t = math.radians(deg)
        return C + r * math.sin(t), C - r * math.cos(t)
    (x1, y1), (x2, y2) = pt(start_deg), pt(end_deg)
    large = 1 if (end_deg - start_deg) % 360 > 180 else 0
    return (
        f'<path d="M{x1:.2f},{y1:.2f} A{r},{r} 0 {large} 1 {x2:.2f},{y2:.2f}" fill="none" '
        f'stroke="{colour}" stroke-width="{width}" stroke-linecap="round"/>'
    )


def on_ring(r, deg):
    t = math.radians(deg)
    return C + r * math.sin(t), C - r * math.cos(t)


# --- The four concepts: (name, title, master svg, small svg) ---------------------------------------

def concept_dot():
    big = svg("ink", circle(C, C, 230, "url(#dot)"), dot_gradient("dot", C, C, 460))
    small = svg("ink", circle(C, C, 285, "url(#dot)"), dot_gradient("dot", C, C, 570), small=True)
    return big, small


def concept_hub():
    def marks(core_r, ring_r, crew_r, n, colour):
        out = circle(C, C, core_r, "url(#dot)")
        for i in range(n):
            out += circle(*on_ring(ring_r, 360 / n * i), crew_r, colour)
        return out
    big = svg("ink", marks(170, 285, 52, 5, P["paper"]), dot_gradient("dot", C, C, 340))
    small = svg("ink", marks(200, 300, 78, 3, P["paper"]), dot_gradient("dot", C, C, 400), small=True)
    return big, small


def concept_loop(kind):
    orbit, crew = (P["mist-text"], P["paper"]) if kind == "ink" else (P["mist-dark"], P["ink"])
    big = svg(
        kind,
        arc(285, 40, 340, 34, orbit) + circle(C, C, 170, "url(#dot)") + circle(*on_ring(285, 40), 62, crew),
        dot_gradient("dot", C, C, 340),
    )
    small = svg(
        kind,
        arc(290, 55, 325, 64, orbit) + circle(C, C, 190, "url(#dot)"),
        dot_gradient("dot", C, C, 380),
        small=True,
    )
    return big, small


CONCEPTS = [
    ("a-dot", "A · Dot", *concept_dot()),
    ("b-hub", "B · Hub", *concept_hub()),
    ("c-loop", "C · Loop (ink)", *concept_loop("ink")),
    ("d-loop-paper", "D · Loop (paper)", *concept_loop("paper")),
]


def run(*cmd):
    subprocess.run(cmd, check=True)


for name, _title, big, small in CONCEPTS:
    d = OUT / name
    d.mkdir(exist_ok=True)
    (d / f"{name}.svg").write_text(big)
    (d / f"{name}-small.svg").write_text(small)
    run("rsvg-convert", "-w", "1024", "-h", "1024", "-o", str(d / f"{name}-1024.png"), str(d / f"{name}.svg"))
    # What a single-source pipeline (`tauri icon icon.png`) does: downscale the master.
    for s in (128, 32, 16):
        run("magick", str(d / f"{name}-1024.png"), "-filter", "Lanczos", "-resize", f"{s}x{s}", str(d / f"{name}-{s}.png"))
    # The tuned small master, rendered straight to 16 and 32 (for the icns 16 / 16@2x / 32 slots).
    for s in (32, 16):
        run("rsvg-convert", "-w", str(s), "-h", str(s), "-o", str(d / f"{name}-small-{s}.png"), str(d / f"{name}-small.svg"))


# --- Contact sheet -----------------------------------------------------------------------------------
# Per concept a row; per row a light half and a dark half. Each half: the icon at 256 (preview), then
# 128, 32 and 16 at 1:1, then the tuned small master at 32 and 16 at 1:1, then 16 px zoomed x6 (pixels
# kept) for the auto and tuned version.
ZOOM = 6
for name, *_ in CONCEPTS:
    d = OUT / name
    run("magick", str(d / f"{name}-1024.png"), "-filter", "Lanczos", "-resize", "256x256", str(d / f"{name}-256.png"))
    for src, dst in ((f"{name}-16.png", f"{name}-16-zoom.png"), (f"{name}-small-16.png", f"{name}-small-16-zoom.png")):
        run("magick", str(d / src), "-filter", "point", "-resize", f"{16 * ZOOM}x{16 * ZOOM}", str(d / dst))

ROW_H, HALF_W, LABEL_W, TOP = 300, 900, 170, 80
W, H = LABEL_W + 2 * HALF_W, TOP + ROW_H * len(CONCEPTS) + 20
FONT = "Liberation Sans, Nimbus Sans, sans-serif"
parts = [
    f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{W}" height="{H}">',
    f'<rect width="{W}" height="{H}" fill="{P["mist"]}"/>',
    f'<rect x="{LABEL_W}" y="0" width="{HALF_W}" height="{H}" fill="{P["paper"]}"/>',
    f'<rect x="{LABEL_W + HALF_W}" y="0" width="{HALF_W}" height="{H}" fill="{P["ink"]}"/>',
]


def text(x, y, s, colour, size=15, weight="normal", anchor="start"):
    return (f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" font-weight="{weight}" '
            f'fill="{colour}" text-anchor="{anchor}">{s}</text>')


parts.append(text(16, 40, "CL-454", P["ink"], 18, "bold"))
for i, (x0, colour) in enumerate(((LABEL_W, P["mist-dark"]), (LABEL_W + HALF_W, P["mist"]))):
    parts.append(text(x0 + 20, 40, ("Light ground" if i == 0 else "Dark ground"), colour, 16, "bold"))
    parts.append(text(x0 + 20, 62, "256 preview · 128, 32, 16 at 1:1 (downscaled master) · t32, t16 at 1:1 (tuned small master) · 16 px ×6", colour, 12))

for r, (name, title, *_rest) in enumerate(CONCEPTS):
    y = TOP + r * ROW_H
    parts.append(text(16, y + 140, title, P["ink"], 17, "bold"))
    for half, (x0, colour) in enumerate(((LABEL_W, P["mist-dark"]), (LABEL_W + HALF_W, P["mist"]))):
        x = x0 + 20
        items = [(f"{name}-256.png", 256, "256"), (f"{name}-128.png", 128, "128"), (f"{name}-32.png", 32, "32"),
                 (f"{name}-16.png", 16, "16"), (f"{name}-small-32.png", 32, "t32"), (f"{name}-small-16.png", 16, "t16"),
                 (f"{name}-16-zoom.png", 96, "16 auto ×6"), (f"{name}-small-16-zoom.png", 96, "16 tuned ×6")]
        for file, size, label in items:
            iy = y + 10 + (256 - size) // 2
            parts.append(f'<image x="{x}" y="{iy}" width="{size}" height="{size}" '
                         f'style="image-rendering:pixelated" xlink:href="{name}/{file}"/>')
            parts.append(text(x + size // 2, y + 285, label, colour, 12, anchor="middle"))
            x += size + (28 if size > 32 else 20)
parts.append("</svg>")
sheet = OUT / "contact-sheet.svg"
sheet.write_text("".join(parts))
run("rsvg-convert", "-o", str(OUT / "contact-sheet.png"), str(sheet))
print("ok", OUT / "contact-sheet.png")
