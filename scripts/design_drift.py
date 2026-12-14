#!/usr/bin/env python3
"""By hand, never in check.sh: how far an artifact's `bundle.css` is from `design/kit.css` (CL-279). Standard library only, no network.

    python3 scripts/design_drift.py <path to the artifact's bundle.css> [--kit design/kit.css] [--list]

The artifact is synced FROM design/, so the kit is the source. Both files are read rule by rule (a rule in an @media block is keyed with it; a selector that
appears twice is compared occurrence by occurrence, an identical pair first). It prints:
  - rules of the kit that the bundle lacks, split into PRIMITIVE rules (they belong to Button, Card, Chip, Field or Menu and must be in the bundle) and PAGE rules
    (the shell and the screens: the bundle leaves them out by design; `.progress` and `.dock-request` are named here as page rules on purpose);
  - rules both have, with other declarations (the kit's values win);
  - how many rules only the bundle has (the preview helpers `.pv-*`, `.ds-*`, the theme blocks).
Exit 0 when no PRIMITIVE rule is missing and no rule differs, else 1. `--list` also prints the page rules and the bundle-only ones."""

import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

PAGE_PATTERNS = (  # selectors that are the shell or a screen, not a primitive: the bundle omits them on purpose
    r"^html$", r"^\.app\b", r"\.sidebar", r"\.brand-mark", r"\.project-dot", r"\.topbar", r"^\.main$", r"^\.scrim$", r"\.breadcrumb", r"\.section-title",
    r"\.editor", r"\.upload-pill", r"^\.progress\b", r"\.prose\b", r"\.attachment", r"\.quickask", r"^\.resolved", r"\.dock-request", r"\.card-diagram",
    r"\.lightbox", r"\.filter-bar", r"\.filter-group", r"\.filter-count", r"^\.board$", r"\.column-cards", r"\.card-chat",
)
PRIMITIVE_PATTERNS = (  # rules of the five primitives the artifact must show
    r"\.btn-strip", r"\.column-strip-name", r"\.card \+ \.card", r"\.column-collapsed", r"\.card-accordion", r"\.card-peek\.card-peek-hoverable",
    r"\.menu-item\[aria-disabled", r"\.menu-dot", r"\.menu-strips", r"\.menu-group",
)


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def rules(css: str) -> list[tuple[str, str]]:
    """(key, declarations) of every rule, in file order; an @media rule's key starts with the @media line."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out: list[tuple[str, str]] = []

    def scan(lo: int, hi: int, context: str) -> None:
        i = lo
        while i < hi:
            while i < hi and css[i].isspace():
                i += 1
            if i >= hi:
                break
            j = css.find("{", i, hi)
            if j < 0:
                break
            depth, k = 1, j + 1
            while k < hi and depth:
                depth += (css[k] == "{") - (css[k] == "}")
                k += 1
            head = norm(css[i:j])
            if head.startswith(("@media", "@supports", "@layer")):
                scan(j + 1, k - 1, context + head + " ")
            elif head.startswith("@"):
                out.append((context + head, norm(css[j + 1 : k - 1])))
            else:
                out.append((context + head, ";".join(sorted(norm(d) for d in css[j + 1 : k - 1].split(";") if d.strip()))))
            i = k

    scan(0, len(css), "")
    return out


def kind(key: str) -> str:
    selector = key.split("} ")[-1]
    if any(re.search(p, key) for p in PRIMITIVE_PATTERNS):
        return "primitive"
    if any(re.search(p, selector) for p in PAGE_PATTERNS):
        return "page"
    return "primitive" if re.search(r"\.(btn|card|chip|field|input|select|textarea|menu|avatar|badge|toolbar)\b", selector) else "page"


def compare(kit_css: str, bundle_css: str) -> dict[str, list[str]]:
    kit, bundle = rules(kit_css), rules(bundle_css)
    pool: dict[str, list[str]] = defaultdict(list)
    for key, body in bundle:
        pool[key].append(body)
    missing, differ = [], []
    for key, body in kit:
        left = pool.get(key, [])
        if not left:
            missing.append(key)
        elif body in left:
            left.remove(body)
        else:
            left.pop(0)
            differ.append(key)
    extra = [key for key, bodies in pool.items() for _ in bodies]
    return {"missing": missing, "differ": differ, "extra": extra}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("bundle", help="the artifact's project/components/bundle.css, as a file on disk")
    parser.add_argument("--kit", default=str(Path(__file__).resolve().parent.parent / "design" / "kit.css"))
    parser.add_argument("--list", action="store_true", help="also list the page rules and the bundle-only rules")
    args = parser.parse_args()
    found = compare(Path(args.kit).read_text(), Path(args.bundle).read_text())
    primitive = [k for k in found["missing"] if kind(k) == "primitive"]
    page = [k for k in found["missing"] if kind(k) == "page"]
    print(f"kit rules not in the bundle: {len(found['missing'])} ({len(primitive)} primitive, {len(page)} page rules the bundle leaves out by design)")
    print(f"rules with other declarations: {len(found['differ'])}; bundle-only rules: {len(found['extra'])}")
    for title, items in (("PRIMITIVE rules missing", primitive), ("rules with other declarations (the kit's values win)", found["differ"])):
        if items:
            print(f"\n{title}:")
            for key in items:
                print("  " + key[:140])
    if args.list:
        print("\npage rules not in the bundle (by design):")
        for key in page:
            print("  " + key[:140])
        print("\nonly in the bundle:")
        for key in found["extra"]:
            print("  " + key[:140])
    clean = not primitive and not found["differ"]
    print("\ncss drift: none for the primitives" if clean else "\ncss drift: see the lists above")
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
