#!/bin/bash
# Build the macOS .app and .dmg of the desktop shell with the frozen sidecar inside, the standard Tauri road (CL-297, D1): `tauri build` in the shell's own folder.
#   /usr/bin/env -i HOME="$HOME" [BUILD_APP_KEY_PASSWORD=...] /bin/bash --noprofile --norc apps/desktop/scripts/build-app.sh      (the ONE entry, CL-323 b: the only protected road)
#                                     --kind lab|release --out DIR [--cache DIR] [--cargo-home DIR] [--tool-dir DIR]... [--sidecar DIR] [--cli DIR] [--version V] [--tag vV]
#                                     [--update-pubkey FILE --update-key FILE --update-endpoint URL [--update-endpoint URL]]   (a lab update build; the passphrase: BUILD_APP_KEY_PASSWORD)
#                                     [--with-updater]                                                 (lab only: the cargo feature `updater` without an update build)
#                                     [--sign-update --update-key FILE]                                (REFUSED in TASK-4 step A: a release has no updater yet)
# --kind     lab      identifier be.ekinsol.crewhub.lab, product "Crewhub Lab", built with the Cargo feature `lab`: the main binary is still crewhub-desktop
#                     (default-run; the CLI takes the bundle's main binary from it), and the lab binary crewhub-desktop-lab sits next to it. The lab STARTS this one.
#            release  the checked-in identifier be.ekinsol.crewhub, no feature: Contents/MacOS holds exactly crewhub-desktop. Built and INSPECTED, never started.
# --out      everything is written under it (required). Result: <out>/app/<kind>/<name>.app and <out>/app/<kind>/<name>.dmg
# --sidecar  an existing `build-sidecar.sh --out DIR` folder to reuse; default: build one under <out>/sidecar (that needs apps/web/dist: never built here).
# --cli      the Tauri CLI's npm prefix (node_modules/.bin/tauri); default <out>/cli, installed there with npm when absent.
# --tag      the public release this app belongs to (v2026.12.16): the app then names the user guide of that release. Needed for the release kind; a lab build without it names the guide of `main`, which is always there.
# --cargo-home  CARGO_HOME for the build (default <cache>/cargo-home); never inherited.   --tool-dir  an absolute folder to find uv, python3.13, node, npm, cargo in, before the fixed ones.
# --version  merged over tauri.conf.json's version (the update proof needs two versions of the same app).
# --update-* an update build (createUpdaterArtifacts): the updater's public key and endpoint are merged through --config, the archive is signed by Tauri's signer
#            with the private key FILE; its passphrase comes ONLY from BUILD_APP_KEY_PASSWORD and reaches `tauri build` for that one call. LAB only: the lab's
#            endpoint is http://127.0.0.1 (dangerousInsecureTransportProtocol); a release's key and endpoint are tauri.conf.json's, never merged here.
# --sign-update  RELEASE only: createUpdaterArtifacts with the private key FILE, NO merged public key or endpoint (they are tauri.conf.json's). Refused (exit 2,
#            nothing built) when tauri.conf.json has no plugins.updater public key: an archive that no build can verify is never made.
# Nothing in the checkout changes except what cargo always writes there (src-tauri/gen, ignored; Cargo.lock only read, --locked): tauri.conf.json is not edited, bundling,
# icons, the resource and the names come in through --config. The bundler signs ad hoc itself (bundle.macOS.signingIdentity "-", D3); verify must accept it.
# Prints "APP BUILD: YES|NO ..." as its last line.
set -u
_label="APP BUILD"; _extra=" BUILD_APP_KEY_PASSWORD"
# >>> entry fingerprint (CL-323 b): the same text in build-app.sh and build-sidecar.sh (a test compares them). It refuses an environment with names outside the fixed list; it does not catch exported functions, BASH_ENV or a clean environment started outside the entry.
_bad=
_env=$(/usr/bin/env) || _bad=" (env failed)"
_rest=$_env$'\n'
while [[ -n $_rest ]]; do
  _line=${_rest%%$'\n'*}
  _rest=${_rest#*$'\n'}
  _name=${_line%%=*}
  case " HOME PWD OLDPWD SHLVL _ __CF_USER_TEXT_ENCODING$_extra " in *" $_name "*) ;; *) _bad="$_bad ${_name:0:40}" ;; esac
done
[[ $HOME == /* && -d $HOME ]] || _bad="$_bad HOME(not an absolute folder)"
if [[ -n $_bad ]]; then
  /usr/bin/printf '%s: NO (not started through the single entry; the environment holds names outside the fixed list:%s. Start it as: /usr/bin/env -i HOME="$HOME" /bin/bash --noprofile --norc <this script> ...; nothing was built)\n' "$_label" "$_bad"
  exit 2
  /bin/kill -KILL $$  # a last stop if `exit` did not end the script; not a promise against exported functions
fi
unset _bad _env _rest _line _name _label _extra
# <<< entry fingerprint
# TASK-3 item 6: the passphrase is taken out of the environment FIRST, before any command runs, into a plain (unexported) variable; `unset` also drops the
# export attribute of a `key_password` the caller may have exported. Only the one `tauri build` call gets it back, as TAURI_SIGNING_PRIVATE_KEY_PASSWORD.
_k=${BUILD_APP_KEY_PASSWORD:-}; unset BUILD_APP_KEY_PASSWORD key_password; key_password=$_k; unset _k
case $0 in */*) here=${0%/*} ;; *) here=. ;; esac
here=$(cd "$here" && pwd)
. "$here/build-env.sh"
. "$here/sidecar-kind.sh"
repo=$(cd "$here/../../.." && pwd)
shell_dir=$repo/apps/desktop/src-tauri
tools=$here/bundle_tools.py
# CL-394: the Tauri CLI that bundles, signs ad hoc and makes the dmg is PINNED (the Rust crates already are, --locked). It is installed at exactly this version, and a CLI of any other version
# (an older --cli folder, a moved npm tag) refuses the build below: nothing is built with a tool nobody chose. A change of the pin is a deliberate commit.
tauri_cli_pin=2.12.3
py=$BUILD_PY3
kind=; out=; cache=; cargo_home=; tool_dirs=(); sidecar_dir=; cli=; version=; tag=; pubkey=; keyfile=; endpoints=(); sign=0; with_updater=0
no() { echo "APP BUILD: NO ($1)"; exit "${2:-1}"; }
while [ $# -gt 0 ]; do
  case "$1" in
    --kind) kind=${2:-}; shift 2 ;;
    --out) out=${2:-}; shift 2 ;;
    --cache) cache=${2:-}; shift 2 ;;
    --cargo-home) cargo_home=${2:-}; shift 2 ;;
    --tool-dir) build_tool_dir_ok "${2:-}" || no "--tool-dir must be an absolute existing folder without ':' or blank" 2; tool_dirs+=("$2"); shift 2 ;;
    --sidecar) sidecar_dir=${2:-}; shift 2 ;;
    --cli) cli=${2:-}; shift 2 ;;
    --version) version=${2:-}; shift 2 ;;
    --tag) tag=${2:-}; [ -n "$tag" ] || no "--tag is empty" 2; shift 2 ;;
    --update-pubkey) pubkey=${2:-}; shift 2 ;;
    --update-key) keyfile=${2:-}; shift 2 ;;
    --update-endpoint) endpoints+=("${2:-}"); shift 2 ;;
    --sign-update) sign=1; shift ;;
    --with-updater) with_updater=1; shift ;;
    *) no "unknown argument $1" 2 ;;
  esac
done
build_env_setup ${tool_dirs[@]+"${tool_dirs[@]}"}
case "$kind" in lab|release) ;; *) no "--kind must be lab or release" 2 ;; esac
[ -n "$out" ] || no "--out is required" 2
case "$version" in ""|[0-9]*.[0-9]*.[0-9]*) ;; *) no "--version must look like 1.2.3" 2 ;; esac
[ -z "$tag" ] || [[ $tag =~ ^v[0-9]+(\.[0-9]+)+$ ]] || no "--tag must look like v2026.12.16" 2
# CL-323 (a): a private temp folder of our own (build-tmp.sh), made before any tool runs; an inherited TMPDIR is never used or deleted
. "$here/build-tmp.sh"
build_tmp_make || no "no private temp folder" 2
trap build_tmp_clean EXIT
update=0
# TASK-4 step A (the coordinator): the app WITHOUT updates goes to main first; the cargo feature `updater` is never in a release, so a release update build is refused
# until step B says otherwise.
[ "$sign" = 0 ] || no "--sign-update is refused in TASK-4 step A: a release is built without the updater until step B (nothing was built)" 2
[ "$with_updater" = 0 ] || [ "$kind" = lab ] || no "--with-updater is for the lab kind only: a release never has the feature updater in TASK-4 step A" 2
if [ "$sign" = 1 ]; then
  [ "$kind" = release ] || no "--sign-update is for the release kind (a lab update build names --update-pubkey, --update-key and --update-endpoint)" 2
  [ -z "$pubkey" ] && [ "${#endpoints[@]}" = 0 ] || no "--sign-update takes no --update-pubkey or --update-endpoint: a release's public key and endpoints are tauri.conf.json's" 2
  [ -f "$keyfile" ] || no "--sign-update needs --update-key FILE" 2
  "$py" -c 'import json,sys; u=json.load(open(sys.argv[1])).get("plugins",{}).get("updater",{}); sys.exit(0 if isinstance(u,dict) and str(u.get("pubkey","")).strip() else 1)' \
    "$shell_dir/tauri.conf.json" || no "tauri.conf.json has no plugins.updater public key: a signed archive that no build can verify is refused (nothing was built)" 2
  [ -n "$key_password" ] || no "an update build needs the key's passphrase in BUILD_APP_KEY_PASSWORD (a key without one is refused, D4)" 2
  update=1
elif [ -n "$pubkey$keyfile" ] || [ "${#endpoints[@]}" != 0 ]; then
  [ "$kind" = lab ] || no "--update-* is for the lab kind only (a release's updater key and endpoint are tauri.conf.json's)" 2
  [ -f "$pubkey" ] && [ -f "$keyfile" ] && [ "${#endpoints[@]}" -ge 1 ] || no "--update-pubkey FILE, --update-key FILE and --update-endpoint URL go together" 2
  [ "${#endpoints[@]}" -le 2 ] || no "at most two --update-endpoint (TASK-2 section 12)" 2
  for e in "${endpoints[@]}"; do
    case "$e" in http://127.0.0.1:*) ;; *) no "the lab's update endpoints must be http://127.0.0.1:<port>/..." 2 ;; esac
  done
  [ -n "$key_password" ] || no "an update build needs the key's passphrase in BUILD_APP_KEY_PASSWORD (a key without one is refused, D4)" 2
  update=1
fi
# THE ENVIRONMENT of whoever builds must not change what the bundle holds (kept from S10a): since CL-323 b it is exactly the fixed list (the fingerprint at the top refuses
# anything else: APPLE_*, the RUSTFLAGS family, another target or profile, a compiler wrapper, CARGO_*, TAURI_*, PATH, TMPDIR, UV, PYTHON ...), so there is nothing to clear and no list of bad names.
out=$("$py" -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$out") || no "cannot resolve --out" 2
case "$out/" in "$shell_dir/"*) no "--out is inside the shell's own folder: refused" 2 ;; esac
case "$repo/" in "$out/"*) no "--out is the checkout or one of its parents: refused" 2 ;; esac
mkdir -p "$out" || no "cannot make $out" 2
[ -n "$cache" ] || cache=$out/cache
[ -n "$cli" ] || cli=$out/cli
mkdir -p "$cache" && cache=$(cd "$cache" && pwd -P) || no "cannot make $cache" 2
CARGO_HOME=${cargo_home:-$cache/cargo-home}
export CARGO_HOME
shaping='^[[:space:]]*(rustflags|rustc|rustc-wrapper|rustc-workspace-wrapper|linker|\[(env|build|profile|target|unstable|source|patch|replace))'
cfgdir=$shell_dir
while :; do  # cargo reads .cargo/config* in every folder above the one it runs in, and in CARGO_HOME: such a file with build-shaping keys is refused, not edited
  for f in "$cfgdir/.cargo/config.toml" "$cfgdir/.cargo/config"; do
    [ -f "$f" ] && grep -Eq "$shaping" "$f" && no "cargo configuration with build-shaping keys: $f (nothing was built)" 2
  done
  [ "$cfgdir" = / ] && break
  cfgdir=${cfgdir%/*}; [ -n "$cfgdir" ] || cfgdir=/
done
for f in "$CARGO_HOME/config.toml" "$CARGO_HOME/config"; do
  [ -f "$f" ] && grep -Eq "$shaping" "$f" && no "cargo configuration with build-shaping keys: $f (nothing was built)" 2
done
[ "$kind" = lab ] || [ -n "$tag" ] || no "a release needs --tag: give the tag of the public release this app is for, like --tag v2026.12.16; the app names the user guide of that release (nothing was built)" 2

# 1. the sidecar (build-sidecar.sh, proven), with the web app frozen into it
if [ -z "$sidecar_dir" ]; then
  [ -f "$repo/apps/web/dist/index.html" ] || no "no web build at apps/web/dist: build the web first (this script never builds it)" 2
  side_args=(--kind "$kind")  # CL-401: only the lab kind freezes the lab module into the sidecar
  for d in ${tool_dirs[@]+"${tool_dirs[@]}"}; do side_args+=(--tool-dir "$d"); done
  line=$(/usr/bin/env -i HOME="$HOME" /bin/bash --noprofile --norc "$here/build-sidecar.sh" --out "$out/sidecar" --cache "$cache" ${side_args[@]+"${side_args[@]}"} | tail -1)
  case "$line" in "SIDECAR BUILD: YES"*) ;; *) no "sidecar build: $line" ;; esac
  sidecar_dir=$out/sidecar
fi
# CL-447: a release never goes around a lab sidecar (a reused --sidecar folder is judged by the kind marker build-sidecar.sh wrote); this stops BEFORE any bundle is made, the needle search below is the second net
refusal=$(sidecar_kind_refusal "$sidecar_dir" "$kind") || no "$refusal"
sidecar_src=$(cd "$sidecar_dir/dist/crewhub-sidecar" 2>/dev/null && pwd -P) || no "no sidecar folder at $sidecar_dir/dist/crewhub-sidecar"
[ -x "$sidecar_src/crewhub-sidecar" ] || no "no sidecar program in $sidecar_src"
find "$sidecar_src" -path '*/resources/web/index.html' -type f | grep -q . || no "the sidecar in $sidecar_src was frozen without the web build"

# 2. the Tauri CLI (npm, under --out) and the icons made from the checked-in placeholder
cli_bin=$cli/node_modules/.bin/tauri
if [ ! -x "$cli_bin" ]; then
  mkdir -p "$cli" && npm install --prefix "$cli" --cache "$cache/npm" --no-audit --no-fund "@tauri-apps/cli@$tauri_cli_pin" >"$out/npm-cli.log" 2>&1 || no "npm install of the tauri cli (log: $out/npm-cli.log)"
fi
cli_version=$("$cli_bin" --version 2>&1 | tail -1)
[ "$cli_version" = "tauri-cli $tauri_cli_pin" ] || no "the tauri cli says '$cli_version', the pin is 'tauri-cli $tauri_cli_pin' (CL-394): use a new --cli folder so the pinned one is installed, or change the pin in a deliberate commit"
# the icons go under src-tauri/gen (git-ignored, cargo writes there anyway) and the config names them RELATIVE to src-tauri: the merged config is embedded in
# the binary, so an absolute path would carry the builder's folders into the bundle (found by the release search: the lab's scratch folder)
icons_rel=gen/build-app/icons-$kind
icons=$shell_dir/$icons_rel
rm -rf "$icons"; mkdir -p "$shell_dir/gen/build-app" || no "cannot make $shell_dir/gen/build-app"
"$cli_bin" icon "$shell_dir/icons/icon.png" --output "$icons" >"$out/icon.log" 2>&1 || no "tauri icon (log: $out/icon.log)"

# 3. the config merged over tauri.conf.json (a JSON merge patch), written to a file for the record
cfg=$out/config-$kind.json
"$py" - "$kind" "$icons_rel" "$sidecar_src" "$version" "$update" "$pubkey" ${endpoints[@]+"${endpoints[@]}"} >"$cfg" <<'PY' || no "the config could not be made"
import json, sys
kind, icons, sidecar, version, update, pubkey = sys.argv[1:7]
endpoints = sys.argv[7:]
bundle = {
    "active": True,
    "targets": ["app", "dmg"],
    "icon": [f"{icons}/{n}" for n in ("32x32.png", "128x128.png", "128x128@2x.png", "icon.icns")],
    "resources": {sidecar: "sidecar/crewhub-sidecar"},  # where sidecar::binary() looks: Contents/Resources/sidecar/crewhub-sidecar
    "createUpdaterArtifacts": update == "1",
    "macOS": {"signingIdentity": "-"},  # ad hoc, by the bundler itself (D3)
}
cfg = {"bundle": bundle}
if version:
    cfg["version"] = version
if kind == "lab":
    cfg["identifier"] = "be.ekinsol.crewhub.lab"
    cfg["productName"] = "Crewhub Lab"
if update == "1" and kind == "lab":  # the lab's THROWAWAY public key and the loopback endpoint (a release's are tauri.conf.json's)
    cfg["plugins"] = {"updater": {"pubkey": open(pubkey).read().strip(), "endpoints": endpoints, "dangerousInsecureTransportProtocol": True}}
print(json.dumps(cfg, indent=1))
PY

# 4. tauri build, in the shell's own folder; its own target folder per kind under --out. CI=true: the dmg step skips its Finder AppleScript (bundle_dmg.sh
#    --skip-jenkins), so nothing on the person's screen is scripted. `-- --locked` reaches cargo: the checked-in Cargo.lock is the set that was proven, and a
#    build that would change it fails instead (TASK-2 item 12).
[ -f "$shell_dir/Cargo.lock" ] || no "no Cargo.lock in $shell_dir: the checked-in lock is what is built" 2
target=$out/target-$kind
# the lab kind is the app WITHOUT updates unless it is an update build or --with-updater (then the feature `updater` too); the release NEVER has it (step A)
features=()
if [ "$kind" = lab ]; then
  if [ "$update" = 1 ] || [ "$with_updater" = 1 ]; then features=(--features lab,updater); else features=(--features lab); fi
fi
printf '%s\n' ${features[@]+"${features[@]}"} >"$out/features-$kind.txt" || no "cannot write $out/features-$kind.txt"
log=$out/build-$kind.log
start=$(date +%s)
# the crates' source paths under CARGO_HOME end up in the binary (panic locations): remapped, so the bundle names no folder of whoever built it. Set HERE, by
# this script, for this one build (an inherited RUSTFLAGS family is refused above).
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=$CARGO_HOME=/cargo-home"
export CREWHUB_RELEASE_TAG=$tag  # sidecar.rs, `guide_address`; empty without --tag, never inherited
# what `tauri build` hands to cargo after `--`, written down for the proof (m10b lock-is-honoured reads it)
cargo_args=(--locked)
printf '%s\n' "${cargo_args[@]}" >"$out/cargo-args-$kind.txt" || no "cannot write $out/cargo-args-$kind.txt"
if [ "$update" = 1 ]; then
  ( cd "$shell_dir" && CI=true CARGO_TARGET_DIR=$target TAURI_SIGNING_PRIVATE_KEY=$keyfile TAURI_SIGNING_PRIVATE_KEY_PASSWORD=$key_password \
      "$cli_bin" build --ci --bundles app,dmg ${features[@]+"${features[@]}"} --config "$cfg" -- "${cargo_args[@]}" ) >"$log" 2>&1
else
  ( cd "$shell_dir" && CI=true CARGO_TARGET_DIR=$target "$cli_bin" build --ci --bundles app,dmg ${features[@]+"${features[@]}"} --config "$cfg" -- "${cargo_args[@]}" ) >"$log" 2>&1
fi
rc=$?
key_password=
[ "$rc" = 0 ] || { tail -25 "$log"; no "tauri build $kind exit $rc (log: $log)"; }
secs=$(( $(date +%s) - start ))
bundle=$target/release/bundle
found=$(find "$bundle/macos" -maxdepth 1 -name '*.app' -type d 2>/dev/null)
[ -n "$found" ] && [ "$(printf '%s\n' "$found" | wc -l | tr -d ' ')" = 1 ] || no "no single .app under $bundle/macos"
dmg=$(find "$bundle/dmg" -maxdepth 1 -name '*.dmg' -type f 2>/dev/null | head -1)
[ -n "$dmg" ] || no "no .dmg under $bundle/dmg"
name=$(basename "$found")
dest=$out/app/$kind
rm -rf "$dest"
mkdir -p "$dest" && cp -RP "$found" "$dest/$name" && cp "$dmg" "$dest/${name%.app}.dmg" || no "cannot copy the bundle to $dest"
if [ "$update" = 1 ]; then
  cp "$bundle/macos/$name.tar.gz" "$dest/$name.tar.gz" && cp "$bundle/macos/$name.tar.gz.sig" "$dest/$name.tar.gz.sig" || no "no update archive and signature (createUpdaterArtifacts)"
fi
app=$dest/$name

# 5. the gates (the lab proof m10b checks them again from outside, and starts the lab bundle)
plist() { "$py" "$tools" plist "$app/Contents/Info.plist" "$1"; }
macos=$("$py" "$tools" names "$app/Contents/MacOS" | tr '\n' ' ')
if [ "$kind" = lab ]; then want_id=be.ekinsol.crewhub.lab; want_macos="crewhub-desktop crewhub-desktop-lab "; else want_id=be.ekinsol.crewhub; want_macos="crewhub-desktop "; fi
[ "$macos" = "$want_macos" ] || no "Contents/MacOS holds '$macos', not '$want_macos'"
[ "$(plist CFBundleExecutable)" = crewhub-desktop ] || no "CFBundleExecutable is '$(plist CFBundleExecutable)', not crewhub-desktop"
[ "$(plist CFBundleIdentifier)" = "$want_id" ] || no "CFBundleIdentifier is '$(plist CFBundleIdentifier)', not $want_id"
inner=$app/Contents/Resources/sidecar/crewhub-sidecar
[ -x "$inner/crewhub-sidecar" ] || no "the sidecar program is not at $inner/crewhub-sidecar"
vout=$(codesign --verify --deep --strict --verbose=2 "$app" 2>&1); vrc=$?
sig=$(codesign -dvv "$app" 2>&1 | sed -n 's/^Signature=//p' | head -1)
echo "  verify (--deep --strict) of the bundler's own ad hoc seal: exit $vrc: $(printf '%s' "$vout" | tail -1); Signature=${sig:-none}"
[ "$vrc" = 0 ] && [ "$sig" = adhoc ] || no "the bundle does not verify as an ad hoc seal (exit $vrc, Signature=${sig:-none}): seal-app.sh is the fallback (D3)"
# The release search's needles: ONE list, release-needles.txt (TASK-4 step A2 M5; m10b reads the same file): the lab's names and every lab hook, and what
# exists only in updater code; plus the builder's home and this checkout's path (no folder of whoever built it, TASK-3 item 11).
lab_needles=()
while IFS=$'\t' read -r side needle; do
  case "$side" in lab|updater) lab_needles+=("$needle") ;; esac
done <"$here/release-needles.txt"
lab_needles+=("$HOME" "$repo")
if [ "$kind" = release ]; then
  # the release holds the lab's names nowhere: every file's bytes (also UTF-16), zip members, file names, link targets, every entry and frozen module of a
  # PyInstaller archive (bundle_tools.py search needs a python with PyInstaller: the sidecar build's venv). An archive that cannot be read fails this.
  venvpy=$sidecar_dir/venv/bin/python
  [ -x "$venvpy" ] || no "no python with PyInstaller at $venvpy for the search"
  sout=$("$venvpy" "$tools" search "$app" "${lab_needles[@]}" 2>&1); src=$?
  echo "  search for the lab's names: exit $src: $(printf '%s\n' "$sout" | tail -1)"
  [ "$src" = 0 ] || no "the release bundle holds a lab name or was not fully searched: $(printf '%s\n' "$sout" | grep -E '^(FOUND|NOT SEARCHED)' | head -3 | tr '\n' ' ')"
fi
files=$(find "$app" -type f | wc -l | tr -d ' ')
echo "APP BUILD: YES kind=$kind app=$app dmg=$dest/${name%.app}.dmg files=$files sealed=adhoc(bundler) update=$update build=${secs}s cli=$cli_version"
