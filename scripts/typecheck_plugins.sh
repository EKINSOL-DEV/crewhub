#!/usr/bin/env bash
# CL-273 / CL-859 W3d: the strict typecheck of every plugin's Python (check.sh calls it from services/api).
# A plugin of ONE file (plugin.py) is checked alone (two files called plugin.py clash in one mypy run). A package with
# sibling modules (`from . import x`, a bundled built-in's own files) is checked as a package: its folder is copied to a
# temporary package named after its id (a hyphen is not a module name) and checked with `-p`.
set -euo pipefail
tmp="$(mktemp -d)"
trap 'rm -r "$tmp"' EXIT
for dir in ../../plugins/*/; do
  [ -f "$dir/plugin.py" ] || continue
  if [ -n "$(find "$dir" -maxdepth 1 -name '*.py' ! -name plugin.py)" ]; then
    pkg="$(basename "$dir" | tr - _)"
    mkdir "$tmp/$pkg"
    cp "$dir"*.py "$tmp/$pkg/"
    touch "$tmp/$pkg/__init__.py"
    MYPYPATH="$tmp" ${UV:-uv} run mypy --allow-untyped-decorators -p "$pkg"
  else
    ${UV:-uv} run mypy --allow-untyped-decorators "$dir/plugin.py"
  fi
done
