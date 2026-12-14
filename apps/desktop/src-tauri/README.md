# The shell (CL-297 S3)

A Tauri v2 shell: one window, the sidecar program as a child, nothing else.

| File | What |
|---|---|
| `src/main.rs` | the window, the menu (Crewhub: About, Start again, Use another port, Show the log folder, Quit; Edit), single instance, close = hide, the boot and watch logic |
| `src/instance.rs` | ONE app per data folder (CL-324, CL-359): an exclusive flock on `<data>/instance.lock` (0600, opened relative to the folder's descriptor with O_NOFOLLOW) decides who runs, is taken BEFORE the window and BEFORE the folder's marker (lock first, marker after, under it). "Show your window" travels through a FIFO, `<data>/instance.fifo` (0600), made and read by the holder only, opened and looked at relative to the folder's descriptor without following a link; made with `mkfifoat` RELATIVE to the folder's descriptor (macOS: looked up at runtime with `dlsym`, it exists from macOS 13; absent = no FIFO, the app runs without "show"; no path is ever used for it); the reader shows the window at most once per 500 ms; a second launch writes `show\n` to it (`O_WRONLY|O_NONBLOCK`: no reader = ENXIO at once, it never waits) and ends. A FIFO has no peer credentials: the claimed 0700 folder is the whole check. **No path limit** (a data path of any length starts; no 103-byte rule, no `nolock` for a long path); no program is started. A leftover `instance.fifo` or old `instance.sock` of ours never blocks a start (removed by the holder); a link or foreign file under either name is left alone and said; a FIFO problem never stops the app (it runs without "show"). A lock that cannot be had (a link or foreign lock file, no flock) = the app does NOT start and the page says why (`nolock`). **Not compiled on Linux: a Mac task compiles it.** |
| `src/sidecar.rs` | the child: where it is, how it starts (fixed environment, log 0600 rotated at 5 MB), health check, stop by pid (SIGTERM, 5 s, SIGKILL), port helpers |
| `src/settings.rs` | `<data>/settings.json` (the port; 1024-65535, default 8091; other keys kept) |
| `ui/` | the loading/error page (fixed sentences chosen by a word in the address; no calls into the app) |
| `capabilities/default.json` | NO permission. The window may not call the app, ever (the coordinator) |

Data folder: `~/Library/Application Support/be.ekinsol.crewhub/` (0700). Sidecar program: inside the app's resources
(`sidecar/crewhub-sidecar/crewhub-sidecar`, put there by the bundle step S10) or `CHL_SIDECAR_BIN`. Knobs for development and the lab only:
`CHL_SIDECAR_BIN`, `CHL_APP_DATA`, `CHL_APP_EXIT_AFTER_S`.

Build: `cargo build --release --features custom-protocol` in this folder; `cargo test` runs the unit tests. NOT part of `scripts/check.sh` (no Rust build there).

## The data folder is used only when it is the app's own (S5c)

One rule, written as the same seven-line list at the top of `src/datadir.rs` and `sidecar/entry.py` (read it there). In short: the path is used as supplied
(never resolved, no `..`, a link anywhere in it refuses); the folder is opened ONCE, step by step from `/` with `O_NOFOLLOW`, every folder above it ours or
root's and not writable by others, and everything after that is done through that descriptor; it must be ours and **exactly 0700 (refused if wider, never
tightened)**; it is the app's own only if it holds `.crewhub-loops-app` (a regular file of ours, **exactly 0600**, at most 256 bytes, first line
`crewhub-loops-app v1`); an unmarked folder is adopted only if it is **empty** and 0700. Everything else is refused, writing nothing.

| The folder | What the app does |
|---|---|
| does not exist | makes it 0700 and writes the marker |
| valid marker, a real folder of the user, mode 0700 | uses it |
| exists, **empty and 0700**, no marker | adopts it: writes the marker |
| anything else: no marker, a marker that does not parse / has a wider mode / is over 256 bytes, not empty, any mode but 0700, a link (also in an ancestor), somebody else's | **refuses**: writes NOTHING there (not a log, a lock or a mode), starts no sidecar, shows the error page with the folder's name. "Start again" asks again |

**Every name counts as contents, `.DS_Store` too.** On macOS the Finder writes a `.DS_Store` into a folder a person has opened, so an "empty" folder
that was looked at is refused; the error page says to move the folder away (the app then makes a fresh one). The sidecar program's reading modes
(`check-schema`, `cli`, the jobs) never adopt or create: an absent folder (and, for `check-schema`, an empty one) is "no data", an unmarked one is
refused before any database is opened or anything is written (the CLI and the jobs write locks and caches where the environment sends them, so they
ask first). The shell keeps the claimed folder's descriptor and identity (device + inode): its logs and `settings.json` are written through that
descriptor and only while the path still leads to the same folder; "Start again" and every restart claim again.

This is what protects the data of an older app that used the same identifier (`~/Library/Application Support/be.ekinsol.crewhub` with a `crewhub.db`
and no marker): the app never opens a database inside it. (It defends against another app's data and honest mistakes. The sidecar's later writes go by
path, as every program's do; a hostile process of the same user is outside this rule.)

## The lab never runs the real identifier

`cargo build` reads `tauri.conf.json` through `generate_context!()` and `tauri-build`, and **both honour the environment variable `TAURI_CONFIG`
(a JSON merge patch)** with no Tauri CLI involved (`tauri-codegen/src/lib.rs`, `tauri-build/src/lib.rs`, which also re-runs when it changes). The lab
builds `--features custom-protocol,lab --bin crewhub-desktop-lab` (the same source under another executable name, so WebKit's and the caches' folders,
which are named after the executable and the identifier, are different) with `TAURI_CONFIG='{"identifier":"be.ekinsol.crewhub.lab"}'` into its own target
folder. **The lab binary is behind the Cargo feature `lab`** (`required-features = ["lab"]`, not in `default`): a build without it does not produce it,
and `--bin crewhub-desktop-lab` without it is refused, so a release (S10: `cargo build`/`tauri build` with no `lab`) never holds it, and `default-run` is
the real `crewhub-desktop`. Both `[[bin]]` entries are declared: a declared `[[bin]]` on `src/main.rs` removes the binary Cargo would infer from it, so
leaving the real one undeclared made `default-run` name nothing. The app also
REFUSES to start with the development knobs (`CHL_APP_DATA`, `CHL_SIDECAR_BIN`) under the real identifier `be.ekinsol.crewhub`. The bundle step (S10)
builds `crewhub-desktop` (`default-run`) without `TAURI_CONFIG`.

## Things to expect

- **Cargo warns that `src/main.rs` is in two build targets** (`crewhub-desktop` and the lab's `crewhub-desktop-lab`): expected and harmless.
- **A home folder reached through a symbolic link is refused** by rule 2 (a link anywhere in the path refuses). Some managed Macs keep the home folder
  behind a link (for example a home on another volume). The person then sees the error page with the sentence "Crewhub did not use its data folder
  because it belongs to something else", and the folder's name below it, and `shell.log` is not written (nothing is written until the folder is the
  app's own). The fix is to start the app with a data folder whose path holds no link; a setting for that is a later question. The Rust tests resolve the
  system's temp folder once (`/var` is a link to `/private/var` on macOS) for the same reason.
