#!/usr/bin/env bash
# Proof that a fresh clone runs with Compose (compose.yaml + compose.local.yaml + an env file from .env.local.example).
# NOT part of check.sh: it BUILDS images and STARTS containers. Run it through your own job wrapper, and never on a
# machine whose `crewhub-loops` Compose project you care about without reading scripts/prove_compose.py first.
#   scripts/prove-compose.sh [<port, default 18791>]
# A local docker only (a unix:// socket). A new project crewhub-prove-compose-<8 hex> per run, printed at the start, in a new
# temporary folder; it ends with `down -v --rmi local` of that project only (or prints that command when it fails).
# The last line is PROOF PASSED or PROOF FAILED: <reason>; exit 0 only on PROOF PASSED. Details: scripts/prove_compose.py.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 scripts/prove_compose.py "$@"
