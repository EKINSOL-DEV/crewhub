#!/usr/bin/env bash
# CL-473: does a deploy from <prod-sha> to <new-sha> need to recreate the api and web containers?
# Usage: scripts/deploy-needs-recreate.sh <prod-sha> <new-sha>
# Exit 0  = recreate needed.   Exit 10 = recreate can be skipped.   One fixed line on stdout says which and why.
# The rule fails safe: skip ONLY when the diff is non-empty and EVERY changed path is under apps/desktop/ or is a doc under docs/
# that no image copies (CL-505). The image list is READ from infra/api.Dockerfile (copies services/api, config, skills, plugins: no
# docs) and infra/web.Dockerfile (`COPY docs/mcp.md /repo/docs/mcp.md`: the only doc in an image). A new `COPY docs/...` in either
# Dockerfile needs a line in the case below.
# CL-483: also a *.md file directly in the repo root (README.md, AGENTS.md, ...): no COPY line of either Dockerfile takes a root file (every
# COPY names a folder, a services/api, apps/web or infra path, or docs/mcp.md), so none of them is in an image. A path with a / is never a root file.
# Anything else (another path, an unknown path, an empty diff, a git error, a sha that cannot be read) recreates.
set +x
set -uo pipefail

recreate() { echo "deploy-needs-recreate: recreate: $1"; exit 0; }

[[ $# -eq 2 && -n $1 && -n $2 ]] || recreate "usage error, expected <prod-sha> <new-sha>"
prod=$1 new=$2
git rev-parse --verify --quiet "$prod^{commit}" >/dev/null 2>&1 || recreate "prod sha cannot be read"
git rev-parse --verify --quiet "$new^{commit}" >/dev/null 2>&1 || recreate "new sha cannot be read"
# -z: paths with odd characters are read exactly, never split by the shell.
# --no-renames: a move out of the server tree into apps/desktop/ must list BOTH the deleted old path and the new one (rename detection
# lists only the new path). The -c flags make the answer independent of the user's git config.
paths=$(git -c diff.renames=false -c core.quotepath=off diff --no-renames --name-only -z "$prod" "$new" 2>/dev/null | tr '\0' '\n'; exit "${PIPESTATUS[0]}") || recreate "git diff failed"
[[ -n $paths ]] || recreate "empty diff, nothing proves the server is unchanged"
while IFS= read -r p; do
  case $p in
    apps/desktop/?*) ;;
    docs/mcp.md) recreate "server path changed: $p" ;; # the one doc web.Dockerfile copies
    docs/?*) ;;
    */*) recreate "server path changed: $p" ;; # a root file has no slash: from here on only those are left
    ?*.md) ;;
    *) recreate "server path changed: $p" ;;
  esac
done <<<"$paths"
echo "deploy-needs-recreate: skip: every changed path is under apps/desktop/ or is a doc no image copies (docs/ or a root *.md), the server does not run it"
exit 10
