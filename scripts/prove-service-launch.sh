#!/usr/bin/env bash
# Proof of the service launcher, the venv and the ports on Linux (CL-536 slice 3). NOT part of check.sh (it runs `uv sync` three times and starts the real
# server). Run directly or through your own job wrapper.
#   scripts/prove-service-launch.sh [<short scratch base dir>]
# Details: scripts/prove_service_launch.py.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 scripts/prove_service_launch.py "$@"
