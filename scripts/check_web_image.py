#!/usr/bin/env python3
"""Does infra/web.Dockerfile copy every file that the web build reads? Standard library only; no image is built.

    python3 -I scripts/check_web_image.py

check.sh builds the pages in a whole checkout, where every file is there. The image holds only what a COPY line brings, so an
import of a file outside apps/web and plugins can be green here and still stop the image build. This reads the imports of
apps/web and plugins (tests too: `npm run build` checks their types) and the paths of the tsconfig files, and asks for each file
whether a COPY before `RUN npm run build` puts it at the same place under /repo, and .dockerignore does not leave it out.

Not read: a path that is put together while running, a file that is opened by its name (readFileSync), and a FOLDER in
`new URL(...)` (vite.config.ts names folders that only the dev server and the tests use), a RUN that removes something after its
COPY, and what package.json or index.html name by themselves. An import of a file that does not
exist is left to the typecheck. An import with a `?raw` or another `?` in a TEST: Vite gives it a type without opening the file,
and a test is not in the bundle (in a page the same import is read). A COPY line in a form this does not know is an error.
Exit: 0 every file is copied; 1 a file is missing or a line cannot be read.
"""

import importlib.util
import os
import posixpath
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = "infra/web.Dockerfile"
IMAGE_ROOT = "/repo"
READ = (".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", ".css")
SKIPPED = {"node_modules", "dist", "__pycache__", "test-results"}
ENDINGS = ("", ".ts", ".tsx", ".d.ts", ".mts", ".js", ".jsx", ".mjs", ".css", ".json")
ENDINGS += ("/index.ts", "/index.tsx")
WRITTEN = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",)}  # `./a.js` may name a.ts

STRING = r"""(?:"([^"\n]+)"|'([^'\n]+)'|`([^`\n]+)`)"""
IMPORT = re.compile(r"\b(?:from|import|require)\s*\(?\s*(?:/\*.*?\*/\s*)*" + STRING)
GLOB = re.compile(r"\bimport\.meta\.glob\b[^(]*\(\s*(\[[^\]]*\]|" + STRING + ")")
URL = re.compile(r"\bnew URL\(\s*" + STRING + r"\s*,\s*import\.meta\.url")
CSS = re.compile(r"@import\s+(?:url\(\s*)?" + STRING + r"|\burl\(\s*[\"']?([^\"')\s]+)")
REFERENCE = re.compile(r"^\s*///\s*<reference\s+path=" + STRING, re.MULTILINE)
COMMENT = re.compile(r"^[ \t]*(?://|\*(?!/|.*\*/)|/\*(?!.*\*/)).*$", re.MULTILINE)
ALIAS = re.compile(r'"(@[^"*]+/)\*"\s*:\s*\[\s*"([^"*]+/)\*"\s*\]')


class Unreadable(Exception):
    pass


def ignored(root: Path):
    """.dockerignore as scripts/image_inputs.py reads it: one reader for both checks."""
    spec = importlib.util.spec_from_file_location(
        "image_inputs", Path(__file__).with_name("image_inputs.py")
    )
    inputs = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = inputs  # its dataclasses look their module up
    spec.loader.exec_module(inputs)
    path = root / ".dockerignore"
    found = inputs.ignore_from(path.read_text(encoding="utf-8") if path.is_file() else None)
    if found.problem:
        raise Unreadable(found.problem)
    return found.ignores


def copies(text: str) -> list[tuple[str, str, bool]]:
    """(source in the repository, place in the image, the source is a folder's own place) of each COPY in the stage of
    `npm run build`, up to that line."""
    lines = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    lines = re.sub(r"\\\s*\n", " ", lines)
    found, folder = [], "/"
    for line in lines.splitlines():
        word, _, rest = line.strip().partition(" ")
        word, rest = word.upper(), rest.strip()
        if word == "FROM":
            found, folder = [], "/"
        elif word == "WORKDIR":
            folder = posixpath.join(folder, rest)
        elif word == "RUN" and re.search(r"\bnpm run build\b", rest):
            return found
        elif word in ("COPY", "ADD"):
            parts = rest.split()
            while parts and parts[0].startswith("--"):
                if parts.pop(0).startswith("--from="):
                    parts = []  # from another stage: nothing of the repository
            if not parts:
                continue
            if word == "ADD" or len(parts) < 2 or re.search(r"[\"'\[\]$\\]|\*\*|\.\.", rest):
                raise Unreadable(f"{DOCKERFILE}: this check cannot read the line: {line.strip()}")
            *sources, to = parts
            place = posixpath.normpath(posixpath.join(folder, to))
            into = to.endswith("/") or to == "." or len(sources) > 1
            found += [(posixpath.normpath(source), place, into) for source in sources]
    raise Unreadable(f"{DOCKERFILE}: no line RUN npm run build")


def copied(path: str, found: list[tuple[str, str, bool]], root: Path) -> bool:
    """A COPY brings `path` (a file or a folder) and puts it where the imports look for it."""
    for source, place, into in found:
        want, have = source.split("/"), path.split("/")
        if source == ".":
            lands = posixpath.join(place, path)
        elif len(have) < len(want) or not all(map(fnmatchcase, have, want)):
            continue
        elif (root / "/".join(have[: len(want)])).is_dir():
            lands = posixpath.join(place, *have[len(want) :])
        else:
            lands = posixpath.join(place, have[-1]) if into or "*" in source else place
        if lands == f"{IMAGE_ROOT}/{path}":
            return True
    return False


def files(root: Path):
    for top in ("apps/web", "plugins"):
        for folder, folders, names in os.walk(root / top):
            folders[:] = sorted(name for name in folders if name not in SKIPPED)
            for name in sorted(names):
                if name.endswith(READ) or (top == "apps/web" and re.fullmatch(r"tsconfig.*\.json", name)):
                    yield Path(folder, name)


def named(name: str, text: str):
    """(where in the text, the path as it is written, it may be a folder) of everything that this file reads."""
    if name.endswith(".json"):
        for match in re.finditer(r'"(\.{1,2}/[^"\n]*)"', text):
            yield match.start(), match[1], True
        return
    if name.endswith(".css"):
        patterns, bare = (CSS,), text
    else:
        for match in REFERENCE.finditer(text):
            yield match.start(), next(filter(None, match.groups())), True
        patterns, bare = (IMPORT, URL), COMMENT.sub(lambda match: " " * len(match[0]), text)
        for match in GLOB.finditer(bare):
            for one in re.finditer(STRING, match[1]):
                yield match.start(), next(filter(None, one.groups())), True
    for pattern in patterns:
        for match in pattern.finditer(bare):
            yield match.start(), next(filter(None, match.groups())), pattern is not URL


def inside(root: Path, folder: str, pattern: str):
    """The files of a folder that a pattern (or the folder itself) reads: .dockerignore may leave out one of them."""
    for at, folders, names in os.walk(root / folder):
        folders[:] = sorted(name for name in folders if name not in SKIPPED)
        for name in sorted(names):
            path = Path(at, name).relative_to(root).as_posix()
            if name.endswith((*READ, ".json")) and (fnmatchcase(path, pattern) or fnmatchcase(path, pattern + "/*")):
                yield path


def missing(root: Path) -> tuple[dict[str, list[str]], int]:
    """{a file or folder that no COPY brings: the places that read it}, and how many paths were looked at."""
    found = copies((root / DOCKERFILE).read_text(encoding="utf-8"))
    leaves_out = ignored(root)
    aliases = {}
    for config in sorted((root / "apps/web").glob("tsconfig*.json")):
        for alias, to in ALIAS.findall(config.read_text(encoding="utf-8")):
            aliases[alias] = posixpath.normpath(posixpath.join("apps/web", to))
    lost: dict[str, list[str]] = {}
    looked = 0
    for file in files(root):
        text = file.read_text(encoding="utf-8")
        here = file.relative_to(root).as_posix()
        for at, written, folder_counts in named(file.name, text):
            if "?" in written and re.search(r"\.test\.tsx?$", file.name):
                continue
            path = re.split(r"[?#]|\$\{", written)[0]
            alias = next((alias for alias in aliases if path.startswith(alias)), None)
            if alias:
                path = posixpath.join(aliases[alias], path.removeprefix(alias))
            elif path.startswith("."):
                path = posixpath.join(posixpath.dirname(here), path)
            else:
                continue  # a package, or an address
            path = pattern = posixpath.normpath(path)
            if "*" in path:  # a pattern reads the folder in front of its first star
                parts = path.split("/")
                path = "/".join(parts[: next(i for i, part in enumerate(parts) if "*" in part)])
            if path.startswith("../") or "node_modules" in path.split("/"):
                continue
            there = [path + ending for ending in ENDINGS if (root / (path + ending)).is_file()]
            stem, ending = posixpath.splitext(path)
            there += [stem + real for real in WRITTEN.get(ending, ()) if (root / (stem + real)).is_file()]
            if not there and folder_counts and (root / path).is_dir():
                there = [path]
            if not there:
                continue
            looked += 1
            wanted = there[:1]
            if (root / there[0]).is_dir():  # an empty pattern is no error of the build, so each file in it is asked for
                wanted += inside(root, path, pattern)
            for one in wanted:
                if not copied(one, found, root) or leaves_out(one):
                    line = text.count("\n", 0, at) + 1
                    lost.setdefault(one, []).append(f"{here}:{line}")
    return lost, looked


def main(root: Path = ROOT) -> int:
    try:
        lost, looked = missing(root)
    except (Unreadable, OSError, UnicodeError) as error:
        print(f"web image: {error}")
        return 1
    for path, places in sorted(lost.items()):
        print(f"web image: {DOCKERFILE} does not bring {path} into the image, and the web build reads it:")
        for place in places[:5]:
            print(f"  {place}")
        print(f"  Copy it before RUN npm run build: COPY {path} {IMAGE_ROOT}/{path}")
    if not looked:
        print("web image: no import was found: this check does not read the pages any more")
    if lost or not looked:
        return 1
    print(f"web image: ok, {looked} imports and paths, all in the image")
    return 0


if __name__ == "__main__":
    sys.exit(main())
