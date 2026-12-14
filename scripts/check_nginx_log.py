#!/usr/bin/env python3
"""The nginx access-log guard (check.sh, CL-264): the log format of infra/nginx.conf may use only variables that cannot carry a secret or personal text.

    check_nginx_log.py [path-to-nginx.conf]      (default infra/nginx.conf)

Allowed in a `log_format`: $remote_addr $time_local $request_method $uri $status $body_bytes_sent $request_time and $chl_project. `$chl_project`
must be made by `map $arg_project $chl_project { ... }` (the one logged argument, kept only when it is a plain slug), and no other `map` may read
a `$arg_*`, `$args` or `$query_string` into a variable. Everything else ($request, $request_uri, $args, $query_string, $arg_*, $http_*, $cookie_*,
$sent_http_*, $upstream_*) is a violation. Reports `file:line: why`; exit 0 clean, 1 violations, 2 the tool failed. Standard library only.
"""

import re
import sys
from pathlib import Path

ALLOWED = {"remote_addr", "time_local", "request_method", "uri", "status", "body_bytes_sent", "request_time", "chl_project"}
VAR = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
LOG_FORMAT = re.compile(r"\blog_format\b(.*?);", re.DOTALL)
MAP = re.compile(r"\bmap\s+(\$\S+)\s+(\$\S+)\s*\{", re.DOTALL)
QUERYISH = re.compile(r"^(arg_\w+|args|query_string|request_uri|request)$")


def strip_comments(text: str) -> str:
    return re.sub(r"(?m)#.*$", lambda m: " " * len(m.group(0)), text)  # same length: line numbers stay right


def line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def check(path: Path) -> list[str]:
    text = strip_comments(path.read_text(encoding="utf-8"))
    found: list[str] = []
    formats = list(LOG_FORMAT.finditer(text))
    if not formats:
        found.append(f"{path}:1: no log_format found (the guard has nothing to check)")
    for match in formats:
        for var in VAR.finditer(match.group(1)):
            if var.group(1) not in ALLOWED:
                found.append(f"{path}:{line_of(text, match.start(1) + var.start())}: ${var.group(1)} is not allowed in a log_format")
    made = {}
    for match in MAP.finditer(text):
        source, target = match.group(1)[1:], match.group(2)[1:]
        made[target] = source
        if QUERYISH.match(source) and not (source == "arg_project" and target == "chl_project"):
            found.append(f"{path}:{line_of(text, match.start())}: map ${source} -> ${target}: only $arg_project -> $chl_project may read the query")
    if "chl_project" in {v.group(1) for m in formats for v in VAR.finditer(m.group(1))} and made.get("chl_project") != "arg_project":
        found.append(f"{path}:1: $chl_project is logged but not made by `map $arg_project $chl_project`")
    return found


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "infra/nginx.conf")
    try:
        violations = check(path)
    except OSError as exc:
        print(f"check_nginx_log.py: {exc}", file=sys.stderr)
        return 2
    for line in violations:
        print(line)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
