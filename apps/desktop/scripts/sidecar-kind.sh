# Sourced by build-app.sh and build-sidecar.sh (CL-447). The KIND MARKER of a frozen sidecar: build-sidecar.sh writes `sidecar-kind` (the word `lab` or `release`) beside its `dist` folder once the
# build is done; build-app.sh --kind release refuses a sidecar folder whose marker is not `release` (or is missing) BEFORE any bundle is made. The release needle search stays the second net.
# Pure functions, no build and no environment read: a test sources this file and runs the check alone on a fake folder.
SIDECAR_KIND_FILE=sidecar-kind

# sidecar_kind_refusal <sidecar folder> <kind of the app being built>: prints ONE sentence and returns 1 when the folder may not go into that kind; prints nothing and returns 0 when it may.
sidecar_kind_refusal() {
  local dir=$1 want=$2 file have
  [ "$want" = release ] || return 0   # only a release is protected: the lab bundle holds the lab's names on purpose
  file=$dir/$SIDECAR_KIND_FILE
  if [ ! -f "$file" ] || [ -L "$file" ]; then
    echo "the sidecar in $dir has no kind marker ($SIDECAR_KIND_FILE), so it may be a lab sidecar: build a release one with build-sidecar.sh --kind release"
    return 1
  fi
  have=$(cat "$file" 2>/dev/null) || have=
  if [ "$have" != release ]; then
    echo "the sidecar in $dir was built as kind '$(printf '%s' "$have" | tr -c 'A-Za-z0-9' '?' | cut -c1-20)', not release: a release app never holds the lab's sidecar (build-sidecar.sh --kind release)"
    return 1
  fi
  return 0
}
