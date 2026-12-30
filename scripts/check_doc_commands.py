#!/usr/bin/env python3
"""Run every copyable curl command of the docs under zsh, with a fake curl (CL-821).

macOS's default shell is zsh. zsh expands an unquoted word that starts with `=` as a
command path (its EQUALS option), so `curl --proto =https URL | sh` prints
`zsh:1: https not found`, curl never runs, and the pipe still exits 0. This check
runs each such line the way a reader pastes it, under `zsh -f -c`, and judges what
really happened, never the exit code alone.

Usage: python3 scripts/check_doc_commands.py [FILE.md ...]
  With no file, it reads README.md and docs/**/*.md of the repository, and a set with
  no command at all is a failure (a broken extractor must not pass).

What a line is: a line in a fenced block marked sh, bash, zsh, shell or console that
runs curl (alone, with -o, or piped into sh or bash). In a console block only the
lines with a `$ ` or `% ` prompt are commands. A line ending in a backslash is joined
with the next one.

How it runs: a temporary folder is FIRST on PATH and holds a fake `curl`. The fake
records its arguments and prints (or, with -o, writes) a tiny script that prints a
marker line and its own arguments. HOME, TMPDIR and the working folder are that
temporary folder, which is removed afterwards. Nothing reaches the network and no
real installer runs: a line whose commands are not on ALLOWED_COMMANDS is not run
and counts as a failure.

What is refused before zsh starts (each a failure with file:line and its reason): a
command not on ALLOWED_COMMANDS; a `#` word outside quotes (an interactive zsh has
`interactivecomments` off, so it is no comment: it and the words after it reach the
command); a command substitution, backticks or `$(...)`, except exactly `$(mktemp)`
(ALLOWED_SUBSTITUTIONS); a process substitution, `<(...)`, `>(...)` or `=(...)`; a
here-document or here-string (`<<`, `<<<`); a shell with a `-c` word anywhere in its
command (`sh -c`, `bash -ec`, `bash 2>/dev/null -c`); a shell that reads its input
from anything but a curl piped straight into it; a variable in command position
(`$cmd`, `"$x"`); an operator the check does not know (`|&`, `;;`); and a line it cannot
read for certain (unbalanced quotes, `$'...'`): such a line is refused, never passed.
One exception stays: a command word that starts with `./` runs the fake's stub, as a
downloaded file (`curl ... -o x.sh && ./x.sh`). ALLOWED_COMMANDS is a limit on what the
docs may show, not a sandbox: the documented lines are this repository's own content,
reviewed like code.

A line passes when: nothing above refused it; zsh printed none of the messages in
BAD_STDERR; the line exited 0; the fake curl was called with every URL of the line; and, when the line pipes into
sh or bash, the marker line came out and the arguments after `-s --` reached the
script.

Exit 0: one line per command checked and a count. Exit 1: file:line of each failure,
or zsh is missing, or the default set holds no command.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves it out
from files_in import files_in  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
FENCE_LANGUAGES = {"sh", "bash", "zsh", "shell", "console"}
MARKER = "CHL-DOC-CHECK-SCRIPT-RAN"
BAD_STDERR = ("command not found", "not found", "no matches found")
# Commands a checked line may run. Everything else (sudo, rm, an installer by name) is
# refused before zsh starts. A command word that starts with `./` (a downloaded file,
# ./x.sh) runs the fake's stub; a variable in command position is refused.
ALLOWED_COMMANDS = {
    "curl",
    "sh",
    "bash",
    "zsh",
    "mktemp",
    "chmod",
    "cd",
    "mkdir",
    "test",
    "[",
    "echo",
    "printf",
    "export",
    "true",
}
SHELLS = {"sh", "bash", "zsh"}
# The one command substitution a documented line may use: `script=$(mktemp)` gives the
# installer line a fresh temporary path, safer for the reader than a fixed name in the
# current folder, and nothing else runs. Only this exact text is allowed; every other
# substitution (`$(mktemp -d)`, `$(mktemp; id)`, `$(id)`, backticks) is refused.
ALLOWED_SUBSTITUTIONS = ("$(mktemp)",)
CONTROL = {"|", "||", "&&", ";", "&", "(", ")", "$("}
PUNCTUATION = "|&;()"  # what `tokens` splits on; a run of it not in CONTROL is refused
TIMEOUT_SECONDS = 10

FAKE_CURL = f"""#!/bin/sh
# The check's fake curl: records its arguments, never touches the network.
log="$CHL_DOC_CHECK_CALLS/call.$$"
out=
prev=
for a in "$@"; do
  printf '%s\\n' "$a" >>"$log"
  case $prev in -o | --output) out=$a ;; esac
  case $a in --output=*) out=${{a#--output=}} ;; -o?*) out=${{a#-o}} ;; esac
  prev=$a
done
: >>"$log"
stub='#!/bin/sh
printf "%s\\n" "{MARKER}"
for a in "$@"; do printf "arg=%s\\n" "$a"; done
'
if [ -n "$out" ]; then
  printf '%s' "$stub" >"$out"
else
  printf '%s' "$stub"
fi
"""


@dataclass
class Command:
    path: Path
    line: int
    text: str


def extract(path: Path) -> list[Command]:
    """Every curl command line in the fenced shell blocks of one markdown file."""
    commands: list[Command] = []
    fence: str | None = None
    language = ""
    pending: list[str] = []
    pending_line = 0
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw.strip()
        opener = re.match(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)", stripped)
        if fence is None:
            if opener:
                fence, language = opener.group(1), opener.group(2).lower()
            continue
        if stripped.startswith(fence) and stripped.rstrip(fence[0]) == "":
            fence, pending = None, []
            continue
        if language not in FENCE_LANGUAGES:
            continue
        text = stripped
        if not pending:
            prompt = re.match(r"^[$%] (.*)$", text)
            if prompt:
                text = prompt.group(1)
            elif language == "console":
                continue
            pending_line = number
        if text.endswith("\\"):
            pending.append(text[:-1].rstrip())
            continue
        pending.append(text)
        joined = " ".join(part for part in pending if part)
        pending = []
        if runs_curl(joined):
            commands.append(Command(path, pending_line, joined))
    return commands


def tokens(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=PUNCTUATION)
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def command_words(text: str) -> list[str]:
    """The first word of each simple command in the line, assignments skipped."""
    words: list[str] = []
    at_start = True
    for token in tokens(text):
        # `x=$(` lexes as `x=$` then `(`: a command follows either way
        if token in CONTROL or token.endswith("$"):
            at_start = True
            continue
        if not at_start:
            continue
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
            continue
        words.append(token)
        at_start = False
    return words


def runs_curl(text: str) -> bool:
    """A line that runs curl. A line the reading cannot follow (unbalanced quotes, an
    operator not in CONTROL) counts when the word `curl` appears in it at all, so that
    `refusals` refuses it instead of the extractor skipping it."""
    mentions = re.search(r"(?<![A-Za-z0-9_])curl(?![A-Za-z0-9_])", text) is not None
    try:
        words, parts = command_words(text), tokens(text)
    except ValueError:
        return mentions
    if any(unknown_operator(t) for t in parts):
        return mentions
    return "curl" in words


def unknown_operator(token: str) -> bool:
    return token != "" and set(token) <= set(PUNCTUATION) and token not in CONTROL


def urls(text: str) -> list[str]:
    return [u.rstrip("'\")") for u in re.findall(r"https?://[^\s'\")]+", text)]


def url_pattern(url: str) -> re.Pattern[str]:
    """The URL as curl gets it: a variable (`$tag`, `${tag}`) set earlier may be any text."""
    parts = re.split(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*", url)
    return re.compile(".*".join(re.escape(part) for part in parts))


def piped_script_args(text: str) -> list[str] | None:
    """What a `| sh -s -- ...` passes to the piped script; None when no shell is piped into."""
    try:
        parts = tokens(text)
    except ValueError:
        return None
    for index, part in enumerate(parts):
        if part == "|" and index + 1 < len(parts) and parts[index + 1] in SHELLS:
            rest = parts[index + 2 :]
            for stop, word in enumerate(rest):
                if word in CONTROL:
                    rest = rest[:stop]
                    break
            if "--" in rest:
                return rest[rest.index("--") + 1 :]
            return []
    return None


def refused_words(text: str) -> list[str]:
    """Raises ValueError on a line `tokens` cannot read; `refusals` refuses that line."""
    words = command_words(text)
    return [w for w in words if w not in ALLOWED_COMMANDS and not w.startswith(("$", "./"))]


WORD_START = set(" \t|&;()<>")
UNREADABLE = (
    "not run: the line cannot be read for certain (quotes); write it with plain single or"
    " double quotes"
)


@dataclass
class Hazards:
    comment: bool = False
    substitutions: list[str] = field(default_factory=list)
    process: bool = False
    here: bool = False
    unreadable: bool = False


def unquoted_hazards(text: str) -> Hazards:
    """Read the line as zsh does, quotes included: whether a `#` starts a word outside
    quotes; every command substitution outside single quotes (`$(mktemp)` as it is
    allowed is not one of them); a process substitution `<(` or `>(` outside quotes; and
    `$'` outside quotes (ANSI-C quoting, which this reading does not follow)."""
    found = Hazards()
    comment = False
    substitutions = found.substitutions
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                quote = ""
        elif char == "\\":
            index += 1  # the next character is taken literally
        elif char == "`":
            substitutions.append("`")
        elif text.startswith("$(", index):
            allowed = next((a for a in ALLOWED_SUBSTITUTIONS if text.startswith(a, index)), None)
            if allowed is None:
                substitutions.append("$(")
            else:
                index += len(allowed) - 1
        elif quote == '"':
            if char == '"':
                quote = ""
        elif text.startswith("$'", index):
            found.unreadable = True
        elif text.startswith("<<", index):
            found.here = True
        elif text.startswith(("<(", ">(", "=("), index):
            found.process = True
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or text[index - 1] in WORD_START):
            comment = True
        index += 1
    found.comment = comment
    if quote:
        found.unreadable = True  # a quote left open
    return found


def simple_commands(parts: list[str]) -> list[tuple[str | None, list[str]]]:
    """The line's simple commands: the CONTROL token before each (None for the first) and
    its words, leading assignments dropped. `x=$(` counts as a `$(` boundary."""
    commands: list[tuple[str | None, list[str]]] = []
    before: str | None = None
    words: list[str] = []
    for token in parts:
        if token in CONTROL or token.endswith("$"):
            commands.append((before, words))
            before, words = (token if token in CONTROL else "$("), []
            continue
        if not words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
            continue
        words.append(token)
    commands.append((before, words))
    return commands


def shell_with_c(text: str) -> bool:
    """`sh -c`, `bash -ec`, `bash 2>/dev/null -c`: a shell in command position with a word
    like `-c` ANYWHERE in its simple command (after a redirection, an option's argument
    or `--` too: refusing a script argument `-c` is the safe side)."""
    for _, words in simple_commands(tokens(text)):  # a ValueError goes up: refused there
        if words and words[0] in SHELLS:
            if any(re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", w) for w in words[1:]):
                return True
    return False


def shell_reads_stdin_not_from_curl(text: str) -> bool:
    """A shell with no script operand (only options, or `-s`, before `--`) reads its input;
    it may only read what curl pipes into it: `curl ... | sh` or `| sh -s -- ARGS`."""
    commands = simple_commands(tokens(text))
    for index, (before, words) in enumerate(commands):
        if not words or words[0] not in SHELLS:
            continue
        operand = False
        skip = False
        for word in words[1:]:
            if word == "--":
                break
            if skip:  # the argument of `-o NAME`, `--rcfile FILE` or a bare redirection
                skip = False
                continue
            if re.fullmatch(r"[-+][A-Za-z]*[oO]|--rcfile|--init-file|\d*[<>]+&?", word):
                skip = True
                continue
            if word.startswith(("-", "+")) or "<" in word or ">" in word:
                continue
            operand = True
            break
        if operand:
            continue
        fed_by_curl = before == "|" and index > 0 and commands[index - 1][1][:1] == ["curl"]
        if not fed_by_curl:
            return True
    return False


def refusals(text: str) -> list[str]:
    """Why a line is not run at all: each reason, before zsh starts."""
    reasons: list[str] = []
    hazards = unquoted_hazards(text)
    try:
        parts = tokens(text)
    except ValueError:
        parts = None
    if parts is None or hazards.unreadable:
        reasons.append(UNREADABLE)
    comment, substitutions = hazards.comment, hazards.substitutions
    if comment:
        reasons.append(
            "not run: a # word after a command is not a comment in an interactive zsh"
            " (interactivecomments is off by default): it and the words after it reach the"
            " command as arguments; put the comment on a line of its own"
        )
    if substitutions:
        reasons.append(
            "not run: a command substitution (backticks or $(...)) runs another command;"
            " only $(mktemp) is allowed (ALLOWED_SUBSTITUTIONS)"
        )
    if hazards.process:
        reasons.append(
            "not run: a process substitution (<(...), >(...) or =(...)) runs another command"
        )
    if hazards.here:
        reasons.append(
            "not run: a here-document or here-string feeds a shell text the check cannot see"
        )
    if parts is None:
        return reasons  # nothing below can read the line: it is refused as it is
    unknown = sorted({t for t in parts if unknown_operator(t)})
    for operator in unknown:
        reasons.append(f"not run: an operator this check does not know ({operator})")
    if shell_with_c(text):
        reasons.append("not run: a shell with -c runs a string the reader cannot see as a command")
    if shell_reads_stdin_not_from_curl(text):
        reasons.append(
            "not run: a shell that reads its input may only run what curl pipes into it"
            " (curl ... | sh)"
        )
    variables = [w for w in command_words(text) if w.startswith("$")]
    if variables:
        reasons.append(
            f"not run: a variable in command position ({', '.join(variables)}) runs whatever it holds"
        )
    refused = refused_words(text)
    if refused:
        names = ", ".join(refused)
        reasons.append(f"not run: {names} is not a command this check runs (ALLOWED_COMMANDS)")
    return reasons


def check(command: Command, zsh: str) -> list[str]:
    """The reasons this command fails; empty when it passes."""
    refused = refusals(command.text)
    if refused:
        return refused
    with tempfile.TemporaryDirectory(prefix="chl-doc-check-") as temp:
        root = Path(temp)
        bin_dir, calls, work = root / "bin", root / "calls", root / "work"
        for folder in (bin_dir, calls, work):
            folder.mkdir()
        fake = bin_dir / "curl"
        fake.write_text(FAKE_CURL, encoding="utf-8")
        fake.chmod(0o755)
        env = {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(work),
            "TMPDIR": str(work),
            "LANG": "C",
            "LC_ALL": "C",
            "CHL_DOC_CHECK_CALLS": str(calls),
        }
        try:
            result = subprocess.run(  # noqa: S603 - the docs' own lines, with a fake curl first on PATH
                [zsh, "-f", "-c", command.text],
                cwd=work,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return [f"did not finish in {TIMEOUT_SECONDS} s"]
        recorded = [p.read_text(encoding="utf-8").splitlines() for p in sorted(calls.iterdir())]
    reasons: list[str] = []
    for line in result.stderr.splitlines():
        if any(bad in line for bad in BAD_STDERR):
            reasons.append(f"zsh said: {line.strip()}")
    if result.returncode != 0:
        reasons.append(f"exit code {result.returncode}")
    if not recorded:
        reasons.append("curl was never called")
    else:
        called_with = {arg for call in recorded for arg in call}
        for url in urls(command.text):
            if not any(url_pattern(url).fullmatch(arg) for arg in called_with):
                reasons.append(f"curl was not called with {url}")
    expected = piped_script_args(command.text)
    if expected is not None:
        out = result.stdout.splitlines()
        if MARKER not in out:
            reasons.append("the piped script did not run (no marker line on stdout)")
        elif [line[4:] for line in out if line.startswith("arg=")] != expected:
            reasons.append(f"the piped script did not get the arguments {expected}")
    return reasons


def default_files() -> list[Path]:
    files = [REPO / "README.md"] if (REPO / "README.md").is_file() else []
    return files + files_in(REPO / "docs", "**/*.md")


def shown(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO))
    except ValueError:
        return str(path)


def main(argv: list[str]) -> int:
    zsh = shutil.which("zsh")
    if zsh is None:
        print("zsh is required for this check (macOS's default shell runs these lines)")
        return 1
    files = [Path(a) for a in argv] if argv else default_files()
    commands: list[Command] = []
    for path in files:
        if not path.is_file():
            print(f"{path}: no such file")
            return 1
        commands.extend(extract(path))
    if not commands and not argv:
        print("no curl command found in README.md and docs/: the extractor is broken")
        return 1
    failures = 0
    for command in commands:
        reasons = check(command, zsh)
        where = f"{shown(command.path)}:{command.line}"
        if reasons:
            failures += 1
            print(f"FAIL {where}: {command.text}")
            for reason in reasons:
                print(f"  - {reason}")
        else:
            print(f"ok   {where}: {command.text}")
    print(f"{len(commands)} command(s) checked under zsh, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
