//! The update (CL-297 S9c, as decided in mac-lab/S9c-DECIDED.md), compiled in ONLY with the cargo feature `updater` (TASK-4: off in the app without updates;
//! the stack lock it uses is stack.rs, outside the feature). The pure parts live here, so a test needs no app, no network and no time:
//! which download address is accepted, the pending note and what a note found at start means (`settle`), the ONE stack lock and the update session
//! that owns the recovery, and the ORDER of an update as a list of steps run over a trait (`run`), which main.rs implements for the real shell and the
//! tests implement with fakes.
//!
//! The order: check, ask, download and verify in memory, check that the bundle's folder can be changed, note `downloaded`, take the stack lock and stop
//! the jobs and the sidecar, note `copying` (with this process's pid), copy the data, note `copied`, keep a copy of the running bundle
//! (`backup/previous-app`, Q5; BLOCKING since TASK-3), install, log one line with the new version and the path, let go of the data-folder claim, restart.
//! A failed step means NO install after it and NO restart: the old stack runs again and the shell's own page says one sentence. The new version settles
//! the note at its next start (`settle`), before the sidecar; a start that finds `copying` from a process that is gone finishes the copy first.

use std::path::Path;
use std::time::Duration;

use crate::stack::{Stack, StackToken};

use tauri::Url;

/// Where a release's update archive may come from (G4; TASK-2 section 12): the owner's own name first, then where the files live at first. The manifest tool
/// refuses another prefix too; the app checks again.
pub const URL_PREFIXES: [&str; 2] = ["https://dl.crewhub.dev/", "https://apps.ekin.cloud/crewhub/"];
/// The largest archive the app downloads (Q3, the manifest tool's cap). The plugin keeps the WHOLE archive in memory (a known risk, accepted until there is
/// streaming): an announced length above this, NO announced length, or more bytes than this, ends the download.
pub const SIZE_CAP: u64 = 300 * 1024 * 1024;
/// The pending note, in the data folder's root (Q2).
pub const NOTE: &str = "update-pending.json";
const NOTE_MAX: usize = 4096;
const NOTE_MAX_AGE_S: u64 = 7 * 24 * 3600;

/// The download address of an update is accepted only under one of URL_PREFIXES: https, no user or password, no port, the exact host, a path longer than
/// the prefix with no encoded dot (the parser has already removed `.` and `..` parts), no query, no fragment. `loopback`: the lab build's endpoint
/// (feature `lab` only): `http://127.0.0.1:<port>/`, nothing else.
pub fn accept_url(url: &Url, loopback: bool) -> bool {
    if !url.username().is_empty() || url.password().is_some() || url.query().is_some() || url.fragment().is_some() {
        return false;
    }
    let path = url.path();
    if path.to_ascii_lowercase().contains("%2e") || path.contains("..") {
        return false;
    }
    if loopback && url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && url.port().is_some() {
        return true;
    }
    URL_PREFIXES.iter().any(|prefix| {
        let Ok(base) = Url::parse(prefix) else { return false };
        url.scheme() == "https" && url.host_str() == base.host_str() && url.port().is_none() && url.as_str().starts_with(prefix) && path.len() > base.path().len()
    })
}

/// The address that answered, for the log: `<scheme>://<host[:port]>/<first path part>/` when the path has more than one part, else `<scheme>://<host>/`.
/// Never a query, never more of the path.
pub fn offered_by(url: &Url) -> String {
    let host = match (url.host_str(), url.port()) {
        (Some(host), Some(port)) => format!("{host}:{port}"),
        (Some(host), None) => host.to_string(),
        _ => String::new(),
    };
    let parts: Vec<&str> = url.path_segments().map(|s| s.filter(|p| !p.is_empty()).collect()).unwrap_or_default();
    match parts.as_slice() {
        [first, _, ..] => format!("{}://{host}/{first}/", url.scheme()),
        _ => format!("{}://{host}/", url.scheme()),
    }
}

/// The shell page's words of an update, with their one sentence and whether they report progress (not a problem). They live HERE, not in ui/page.js, so a
/// build without the feature `updater` holds none of them (TASK-4): main.rs puts the sentence into its own page (`show_update_word`).
pub const WORDS: [(&str, &str, bool); 10] = [
    ("updating", "Crewhub is updating and restarts by itself.", true),
    ("updatecopy", "Crewhub is updating: copying your data first.", true),
    ("updated", "Crewhub was updated.", true),
    ("updatecopyresume", "Crewhub is finishing the copy of your data that an interrupted update started.", true),
    ("updatefailed", "Crewhub could not update and keeps the version you have.", false),
    ("updatecopyfailed", "Crewhub did not update because the copy of your data could not be made (often there is not enough free disk space), so nothing was installed and the version you have starts again.", false),
    ("updateinstallfailed", "Crewhub could not install the new version and starts the version you have again; if it does not come back, install Crewhub from its disk image (your data is untouched, and a copy of it is in the backup folder of Crewhub's data folder).", false),
    ("updatenotdone", "The last update did not happen, so Crewhub still runs the version you had and offers the update again.", false),
    ("updatekeepfailed", "Crewhub did not update because there was no room to keep a copy of this version; free some space and try again.", false),
    ("updatefolder", "Crewhub cannot update itself here: it is in a folder you cannot change, so install the new version from the disk image.", false),
];

/// The pending note: what the OLD app wrote before it installed.
#[derive(Debug, Clone, PartialEq)]
pub struct Note {
    pub from: String,
    pub to: String,
    pub state: String, // "downloaded" | "copying" | "copied"
    pub copy: String,  // the copy's file name, or "" (no database yet: nothing to copy)
    pub at: u64,       // seconds since 1970
    pub announced: bool,
    pub pid: u32, // the process that wrote it (0 in a note of an older version)
}

fn version_shape(text: &str) -> bool {
    !text.is_empty() && text.len() <= 40 && text.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'-' || b == b'+')
}

impl Note {
    pub fn to_json(&self) -> String {
        serde_json::json!({"v": 1, "from": self.from, "to": self.to, "state": self.state, "copy": self.copy, "at": self.at, "announced": self.announced, "pid": self.pid})
            .to_string()
    }

    /// A note of the right shape, or None (never trusted half-way).
    pub fn parse(bytes: &[u8]) -> Option<Note> {
        if bytes.len() > NOTE_MAX {
            return None;
        }
        let value: serde_json::Value = serde_json::from_slice(bytes).ok()?;
        let text = |key: &str| value.get(key).and_then(|v| v.as_str()).map(str::to_string);
        if value.get("v").and_then(|v| v.as_u64()) != Some(1) {
            return None;
        }
        let note = Note {
            from: text("from")?,
            to: text("to")?,
            state: text("state")?,
            copy: text("copy").unwrap_or_default(),
            at: value.get("at").and_then(|v| v.as_u64())?,
            announced: value.get("announced").and_then(|v| v.as_bool()).unwrap_or(false),
            pid: value.get("pid").map_or(Some(0), |v| v.as_u64().and_then(|p| u32::try_from(p).ok()))?,
        };
        let copy_ok = note.copy.is_empty() || (note.copy.len() <= 120 && !note.copy.contains('/') && note.copy.starts_with("crewhub-backup-"));
        (version_shape(&note.from) && version_shape(&note.to) && matches!(note.state.as_str(), "downloaded" | "copying" | "copied") && copy_ok).then_some(note)
    }
}

/// The note of a completed update, rewritten with `announced: true` (P2c): written BEFORE the page says `updated`, so a start that never reaches health (the
/// note stays until health) does not announce again. None: not a note of the right shape.
pub fn mark_announced(bytes: &[u8]) -> Option<String> {
    let mut note = Note::parse(bytes)?;
    note.announced = true;
    Some(note.to_json())
}

/// What a note found at start means, decided BEFORE the sidecar starts.
#[derive(Debug, PartialEq)]
pub enum Settled {
    /// no note
    Nothing,
    /// running == to: the update happened. The note is deleted after health; the page says `updated` once (unless it already did).
    Complete { from: String, announce: bool },
    /// running == from after the copy: the update did not happen. Deleted now; the page says `updatenotdone` once; the next check offers it again.
    NotDone,
    /// running == from before the copy: an interrupted update. Deleted now.
    Interrupted,
    /// running == from while the copy ran (TASK-3 item 2). `owner_alive`: the writer is another process that still runs (a second instance): nothing is
    /// touched and the stack is not started. Else the copy was cut off: the next start cleans the work folder, makes the copy again, then starts.
    CopyBusy { owner_alive: bool },
    /// `to` is neither, an unreadable note, a note of the wrong shape, older than 7 days or from the future: deleted now, never trusted.
    Dropped,
}

/// `settle(running, note bytes, now, alive)`: the decision and the one log line. `alive(pid)`: that pid is a process that runs and is NOT this one.
pub fn settle(running: &str, bytes: Option<&[u8]>, now: u64, alive: &dyn Fn(u32) -> bool) -> (Settled, Option<String>) {
    let Some(bytes) = bytes else {
        return (Settled::Nothing, None);
    };
    let Some(note) = Note::parse(bytes) else {
        return (Settled::Dropped, Some("update: the pending note was unreadable or not of its shape: deleted".to_string()));
    };
    if note.at > now.saturating_add(24 * 3600) || now.saturating_sub(note.at) > NOTE_MAX_AGE_S {
        return (Settled::Dropped, Some(format!("update: the pending note from {} to {} is too old (or from the future): deleted", note.from, note.to)));
    }
    if running == note.to {
        // the first start says it; a start after the note was marked announced says only that it waits for health (TASK-3 item 8)
        let line = if note.announced {
            format!("update: the update to {} is complete; waiting for health to delete the note", note.to)
        } else {
            format!("started after update from {}", note.from)
        };
        return (Settled::Complete { from: note.from, announce: !note.announced }, Some(line));
    }
    if running == note.from {
        if note.state == "copying" {
            if note.pid != 0 && alive(note.pid) {
                return (Settled::CopyBusy { owner_alive: true }, Some(format!("update: another Crewhub (pid {}) is copying the data: nothing is started", note.pid)));
            }
            return (Settled::CopyBusy { owner_alive: false }, Some(format!("update: finishing the copy of the data that an interrupted update to {} started", note.to)));
        }
        if note.state == "downloaded" {
            return (Settled::Interrupted, Some(format!("update: the update to {} was interrupted before the copy of the data: deleted", note.to)));
        }
        return (Settled::NotDone, Some(format!("update: the update to {} did not happen (still {}): deleted; it is offered again", note.to, note.from)));
    }
    (Settled::Dropped, Some(format!("update: a pending note from {} to {} does not match this version {running}: deleted", note.from, note.to)))
}

/// The names `backup/previous-app` may hold (TASK-3 item 7): `<stem>-<version>.app` and `.<stem>-<version>.app.partial`. Nothing else is ever removed there.
pub fn previous_name_ok(name: &str, stem: &str) -> bool {
    let rest = match name.strip_prefix('.').and_then(|n| n.strip_suffix(".app.partial")) {
        Some(rest) => rest,
        None => match name.strip_suffix(".app") {
            Some(rest) if !name.starts_with('.') => rest,
            _ => return false,
        },
    };
    rest.strip_prefix(stem).and_then(|r| r.strip_prefix('-')).is_some_and(version_shape)
}

/// TASK-3 item 5: the bundle can be replaced only when this user may change BOTH the folder that holds it and the bundle itself. `access(2)` asks the
/// kernel, which also weighs ACLs, the BSD flags and a read-only volume (a disk image, an App Translocation path). Asked before the question and again
/// after the download, so the plugin's administrator fallback (a password dialog) is not reached in the ordinary case.
pub fn can_replace(bundle: &Path) -> Result<(), String> {
    use std::os::unix::ffi::OsStrExt;
    let parent = bundle.parent().ok_or("the bundle has no folder")?;
    for path in [parent, bundle] {
        let c = std::ffi::CString::new(path.as_os_str().as_bytes()).map_err(|_| "a path with a NUL".to_string())?;
        if unsafe { libc::access(c.as_ptr(), libc::W_OK | libc::X_OK) } != 0 {
            return Err(format!("{} cannot be changed by this user ({})", path.display(), std::io::Error::last_os_error()));
        }
    }
    Ok(())
}

/// The update's hold on the stack and its recovery (TASK-3 item 1). `hold` takes the lock (bounded) and ARMS the session; `release_after` starts the old
/// stack with the token, then lets go of it and disarms (a failed step); `disarm` keeps the token held (the success path: the process is replaced). If the
/// session is dropped while armed (a panic in a step, or a road that ended without a restart), `on_unwind` starts the old stack with the token, once, and
/// `on_release` runs: the stack can never stay locked and stopped.
pub struct UpdateSession<'a> {
    stack: &'a Stack,
    token: Option<StackToken<'a>>,
    armed: bool,
    on_unwind: Box<dyn FnMut(&StackToken<'a>) + 'a>,
    on_release: Box<dyn FnMut() + 'a>,
}

impl<'a> UpdateSession<'a> {
    pub fn new(stack: &'a Stack, on_unwind: Box<dyn FnMut(&StackToken<'a>) + 'a>, on_release: Box<dyn FnMut() + 'a>) -> Self {
        UpdateSession { stack, token: None, armed: false, on_unwind, on_release }
    }

    pub fn hold(&mut self, wait: Duration) -> Result<&StackToken<'a>, String> {
        let token = self.stack.take_within("update", wait, Duration::from_millis(20)).ok_or_else(|| {
            format!("the stack is held by {} (waited {} s)", self.stack.holder().unwrap_or("another start"), wait.as_secs())
        })?;
        self.armed = true;
        Ok(self.token.insert(token))
    }

    pub fn token(&self) -> Option<&StackToken<'a>> {
        self.token.as_ref()
    }

    /// A failed step after the stop: `start(token)` starts the old stack under the lock, then the lock is released. False: the session held nothing.
    pub fn release_after(&mut self, start: impl FnOnce(&StackToken<'a>)) -> bool {
        let Some(token) = self.token.take() else {
            return false;
        };
        start(&token);
        drop(token);
        self.armed = false;
        (self.on_release)();
        true
    }

    /// The success path: nothing to recover (the restart replaces this process); the token stays held until it ends.
    pub fn disarm(&mut self) {
        self.armed = false;
    }
}

impl Drop for UpdateSession<'_> {
    fn drop(&mut self) {
        if !self.armed {
            return;
        }
        self.armed = false;
        if let Some(token) = self.token.take() {
            (self.on_unwind)(&token);
        }
        (self.on_release)();
    }
}

/// One check or update at a time (TASK-2 item 11): `begin` takes the flag or says it is taken; the flag is given back when the guard is dropped, also when
/// the check panics on the way, so a panic can never leave the update busy for good.
pub struct Busy<'a>(&'a std::sync::atomic::AtomicBool);

impl<'a> Busy<'a> {
    pub fn begin(flag: &'a std::sync::atomic::AtomicBool) -> Option<Busy<'a>> {
        use std::sync::atomic::Ordering::SeqCst;
        flag.compare_exchange(false, true, SeqCst, SeqCst).ok().map(|_| Busy(flag))
    }
}

impl Drop for Busy<'_> {
    fn drop(&mut self) {
        self.0.store(false, std::sync::atomic::Ordering::SeqCst);
    }
}

/// The steps of an update, in the order `run` calls them. main.rs implements them for the real shell; the tests implement them with fakes.
pub trait Steps {
    /// Show one of the shell page's fixed words.
    fn show(&mut self, word: &str);
    fn log(&mut self, line: &str);
    /// Download the archive and verify its signature against the baked key, in memory; nothing is stopped.
    fn download(&mut self) -> Result<(), String>;
    /// The folder of the bundle and the bundle can be changed by this user (`can_replace`), asked again after the download.
    fn can_replace(&mut self) -> Result<(), String>;
    /// Write the note (atomic, 0600, through the claimed folder).
    fn write_note(&mut self, note: &Note) -> Result<(), String>;
    fn remove_note(&mut self);
    /// Take the stack lock (bounded), then stop the jobs and the sidecar.
    fn stop_stack(&mut self) -> Result<(), String>;
    /// `copy-data` with the API stopped: Ok(copy name, or "" when there is no database yet).
    fn copy_data(&mut self) -> Result<String, String>;
    /// Copy the running bundle to `<data>/backup/previous-app/<name>-<version>.app` (Q5); Ok(that name). BLOCKING (TASK-3 item 4).
    fn keep_previous(&mut self) -> Result<String, String>;
    /// Replace the bundle; Ok(the bundle's path).
    fn install(&mut self) -> Result<String, String>;
    /// Drop the data-folder claim: nothing is written in the data folder after this.
    fn release_claim(&mut self);
    /// Start the new version. Does not return in the real shell.
    fn restart(&mut self);
    /// A step failed: show the word, and start the old stack again if it was stopped (else the web app comes back).
    fn recover(&mut self, word: &str, stopped: bool);
}

/// One update, from `from` to `to`, in the decided order. Err(word) when a step failed (no install after it, no restart). `pid`: this process (the note).
pub fn run(steps: &mut impl Steps, from: &str, to: &str, now: u64, pid: u32) -> Result<(), &'static str> {
    let mut note = Note { from: from.to_string(), to: to.to_string(), state: "downloaded".to_string(), copy: String::new(), at: now, announced: false, pid };
    steps.show("updating");
    if let Err(why) = steps.download() {
        steps.log(&format!("update: download of {to} failed: {why}; nothing was stopped"));
        steps.recover("updatefailed", false);
        return Err("updatefailed");
    }
    if let Err(why) = steps.can_replace() {
        steps.log(&format!("update: Crewhub cannot replace itself here: {why}; nothing was stopped"));
        steps.recover("updatefolder", false);
        return Err("updatefolder");
    }
    if let Err(why) = steps.write_note(&note) {
        steps.log(&format!("update: the pending note could not be written: {why}; no update"));
        steps.recover("updatefailed", false);
        return Err("updatefailed");
    }
    if let Err(why) = steps.stop_stack() {
        steps.log(&format!("update: the stack could not be stopped: {why}; no update"));
        steps.remove_note();
        steps.recover("updatefailed", true);
        return Err("updatefailed");
    }
    steps.show("updatecopy");
    // the note says `copying` BEFORE the copy starts (TASK-3 item 2): a start that finds it knows a copy may have been cut off
    note.state = "copying".to_string();
    if let Err(why) = steps.write_note(&note) {
        steps.log(&format!("update: the pending note could not be written: {why}; nothing was copied or installed"));
        steps.remove_note();
        steps.recover("updatefailed", true);
        return Err("updatefailed");
    }
    let copy = match steps.copy_data() {
        Ok(copy) => copy,
        Err(why) => {
            steps.log(&format!("update: the copy of the data failed: {why}; nothing was installed"));
            steps.remove_note();
            steps.recover("updatecopyfailed", true);
            return Err("updatecopyfailed");
        }
    };
    note.state = "copied".to_string();
    note.copy = copy;
    if let Err(why) = steps.write_note(&note) {
        steps.log(&format!("update: the pending note could not be written: {why}; nothing was installed"));
        steps.remove_note();
        steps.recover("updatefailed", true);
        return Err("updatefailed");
    }
    // BLOCKING (TASK-3 item 4): without a copy of this version there is no way back by hand, so no install
    match steps.keep_previous() {
        Ok(name) => steps.log(&format!("update: the previous version was kept: {name}")),
        Err(why) => {
            steps.log(&format!("update: the previous version was not kept: {why}; nothing was installed"));
            steps.remove_note();
            steps.recover("updatekeepfailed", true);
            return Err("updatekeepfailed");
        }
    }
    steps.show("updating");
    match steps.install() {
        Ok(path) => steps.log(&format!("update: installed {to} at {path}; restarting")),
        Err(why) => {
            steps.log(&format!("update: the install of {to} failed: {why}"));
            steps.remove_note();
            steps.recover("updateinstallfailed", true);
            return Err("updateinstallfailed");
        }
    }
    steps.release_claim();
    steps.restart();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn note(from: &str, to: &str, state: &str, at: u64) -> Vec<u8> {
        Note { from: from.into(), to: to.into(), state: state.into(), copy: "crewhub-backup-0.1.0-20261010T000000Z.tar".into(), at, announced: false, pid: 4242 }.to_json().into_bytes()
    }

    const NOBODY: &dyn Fn(u32) -> bool = &|_| false;

    #[test]
    fn only_the_release_prefix_and_in_the_lab_the_loopback_are_accepted() {
        let ok = |text: &str, lab: bool| accept_url(&Url::parse(text).unwrap(), lab);
        assert!(ok("https://apps.ekin.cloud/crewhub/Crewhub_0.2.0_aarch64.app.tar.gz", false));
        assert!(ok("https://APPS.EKIN.CLOUD/crewhub/a.tar.gz", false)); // the parser lowercases the host: the same host
        assert!(!ok("http://apps.ekin.cloud/crewhub/a.tar.gz", false));
        assert!(!ok("https://apps.ekin.cloud/other/a.tar.gz", false));
        assert!(!ok("https://apps.ekin.cloud/crewhub/", false));
        assert!(!ok("https://apps.ekin.cloud/crewhub/../other/a.tar.gz", false)); // resolved to /other/
        assert!(!ok("https://apps.ekin.cloud/crewhub/%2e%2e/a.tar.gz", false));
        assert!(!ok("https://user:pw@apps.ekin.cloud/crewhub/a.tar.gz", false));
        assert!(!ok("https://apps.ekin.cloud:8443/crewhub/a.tar.gz", false));
        assert!(!ok("https://apps.ekin.cloud.evil.example/crewhub/a.tar.gz", false));
        assert!(!ok("https://apps.ekin.cloud/crewhub/a.tar.gz?x=1", false));
        assert!(!ok("http://127.0.0.1:18092/update.tar.gz", false)); // the loopback only in a lab build
        assert!(ok("http://127.0.0.1:18092/update.tar.gz", true));
        assert!(!ok("http://localhost:18092/update.tar.gz", true));
        assert!(!ok("http://127.0.0.1/update.tar.gz", true));
        // the second address (TASK-2 section 12) and its look-alikes
        assert!(ok("https://dl.crewhub.dev/Crewhub_0.2.0_aarch64.app.tar.gz", false));
        assert!(ok("https://dl.crewhub.dev/crewhub/0.2.0/a.tar.gz", false));
        assert!(!ok("https://dl.crewhub.dev/", false));
        assert!(!ok("https://dl.crewhub.dev.evil.example/a.tar.gz", false));
        assert!(!ok("https://crewhub.dev/a.tar.gz", false));
        assert!(!ok("https://x.dl.crewhub.dev/a.tar.gz", false));
        assert!(!ok("http://dl.crewhub.dev/a.tar.gz", false));
        assert!(!ok("https://dl.crewhub.dev:443/a.tar.gz?x", false));
        assert!(!ok("https://dl.crewhub.dev/a%2e/b.tar.gz", false)); // an encoded dot that is not a whole `..` part stays encoded and is refused
    }

    #[test]
    fn the_address_that_answered_is_logged_as_origin_and_first_path_part() {
        let by = |text: &str| offered_by(&Url::parse(text).unwrap());
        assert_eq!(by("https://apps.ekin.cloud/crewhub/latest.json"), "https://apps.ekin.cloud/crewhub/");
        assert_eq!(by("https://dl.crewhub.dev/latest.json"), "https://dl.crewhub.dev/");
        assert_eq!(by("https://dl.crewhub.dev/a/b/c.json?token=x"), "https://dl.crewhub.dev/a/");
        assert_eq!(by("http://127.0.0.1:18092/files/latest.json"), "http://127.0.0.1:18092/files/");
    }

    #[test]
    fn a_note_round_trips_and_a_wrong_shape_is_never_trusted() {
        let bytes = note("0.1.0", "0.1.1", "copied", 100);
        let parsed = Note::parse(&bytes).unwrap();
        assert_eq!((parsed.from.as_str(), parsed.to.as_str(), parsed.state.as_str(), parsed.at, parsed.pid), ("0.1.0", "0.1.1", "copied", 100, 4242));
        assert_eq!(Note::parse(&note("0.1.0", "0.1.1", "copying", 100)).unwrap().state, "copying");
        // a note of the previous version has no pid: 0; a pid that is not a u32 is not trusted
        assert_eq!(Note::parse(br#"{"v":1,"from":"0.1.0","to":"0.1.1","state":"copied","copy":"","at":1}"#).unwrap().pid, 0);
        assert!(Note::parse(br#"{"v":1,"from":"0.1.0","to":"0.1.1","state":"copied","copy":"","at":1,"pid":-3}"#).is_none());
        assert!(Note::parse(b"not json").is_none());
        assert!(Note::parse(br#"{"v":2,"from":"0.1.0","to":"0.1.1","state":"copied","copy":"","at":1}"#).is_none());
        assert!(Note::parse(br#"{"v":1,"from":"0.1.0","to":"0.1.1","state":"other","copy":"","at":1}"#).is_none());
        assert!(Note::parse(br#"{"v":1,"from":"0.1.0","to":"../x","state":"copied","copy":"","at":1}"#).is_none());
        assert!(Note::parse(br#"{"v":1,"from":"0.1.0","to":"0.1.1","state":"copied","copy":"../../etc","at":1}"#).is_none());
        assert!(Note::parse(&vec![b' '; NOTE_MAX + 1]).is_none());
    }

    #[test]
    fn what_a_note_found_at_start_means() {
        let now = 1_000_000;
        assert_eq!(settle("0.1.1", None, now, NOBODY), (Settled::Nothing, None));
        let (s, line) = settle("0.1.1", Some(&note("0.1.0", "0.1.1", "copied", now - 30)), now, NOBODY);
        assert_eq!(s, Settled::Complete { from: "0.1.0".into(), announce: true });
        assert_eq!(line.as_deref(), Some("started after update from 0.1.0"));
        assert_eq!(settle("0.1.0", Some(&note("0.1.0", "0.1.1", "copied", now - 30)), now, NOBODY).0, Settled::NotDone);
        assert_eq!(settle("0.1.0", Some(&note("0.1.0", "0.1.1", "downloaded", now - 30)), now, NOBODY).0, Settled::Interrupted);
        assert_eq!(settle("0.3.0", Some(&note("0.1.0", "0.1.1", "copied", now - 30)), now, NOBODY).0, Settled::Dropped); // a manual move
        assert_eq!(settle("0.1.1", Some(&note("0.1.0", "0.1.1", "copied", now - 8 * 24 * 3600)), now, NOBODY).0, Settled::Dropped); // stale
        assert_eq!(settle("0.1.1", Some(&note("0.1.0", "0.1.1", "copied", now + 3 * 24 * 3600)), now, NOBODY).0, Settled::Dropped); // from the future
        assert_eq!(settle("0.1.1", Some(b"{garbage"), now, NOBODY).0, Settled::Dropped);
        let announced = Note { from: "0.1.0".into(), to: "0.1.1".into(), state: "copied".into(), copy: String::new(), at: now, announced: true, pid: 1 }.to_json();
        let (s, line) = settle("0.1.1", Some(announced.as_bytes()), now, NOBODY);
        assert_eq!(s, Settled::Complete { from: "0.1.0".into(), announce: false });
        // the second start does NOT say "started after update" again (TASK-3 item 8)
        assert_eq!(line.as_deref(), Some("update: the update to 0.1.1 is complete; waiting for health to delete the note"));
        // copying: the writer is gone -> finish the copy; the writer still runs (another instance) -> touch nothing
        let copying = note("0.1.0", "0.1.1", "copying", now - 30);
        let (s, line) = settle("0.1.0", Some(&copying), now, NOBODY);
        assert_eq!(s, Settled::CopyBusy { owner_alive: false });
        assert!(line.unwrap().starts_with("update: finishing the copy"));
        let alive: &dyn Fn(u32) -> bool = &|pid| pid == 4242;
        assert_eq!(settle("0.1.0", Some(&copying), now, alive).0, Settled::CopyBusy { owner_alive: true });
        // never Interrupted for copying, and the new version is not concerned by the old one's copy state
        assert_ne!(settle("0.1.0", Some(&copying), now, NOBODY).0, Settled::Interrupted);
    }

    #[test]
    fn a_completed_note_announces_once_then_says_announced() {
        let now = 1_000_000;
        let first = note("0.1.0", "0.1.1", "copied", now - 30);
        assert_eq!(settle("0.1.1", Some(&first), now, NOBODY).0, Settled::Complete { from: "0.1.0".into(), announce: true });
        let rewritten = mark_announced(&first).unwrap();
        let again = Note::parse(rewritten.as_bytes()).unwrap();
        assert!(again.announced);
        assert_eq!((again.from.as_str(), again.to.as_str(), again.state.as_str(), again.at), ("0.1.0", "0.1.1", "copied", now - 30));
        assert_eq!(settle("0.1.1", Some(rewritten.as_bytes()), now, NOBODY).0, Settled::Complete { from: "0.1.0".into(), announce: false });
        assert!(mark_announced(b"{garbage").is_none());
    }

    /// A fake shell: records every step; `fail` names the one step that fails.
    struct Fake {
        fail: &'static str,
        calls: Vec<String>,
        notes: Vec<String>,
    }

    impl Fake {
        fn result<T>(&mut self, step: &str, ok: T) -> Result<T, String> {
            self.calls.push(step.to_string());
            if self.fail == step { Err(format!("{step} broke")) } else { Ok(ok) }
        }
    }

    impl Steps for Fake {
        fn show(&mut self, word: &str) { self.calls.push(format!("show {word}")); }
        fn log(&mut self, line: &str) { self.calls.push(format!("log {}", line.split(':').next().unwrap_or(""))); }
        fn download(&mut self) -> Result<(), String> { self.result("download", ()) }
        fn can_replace(&mut self) -> Result<(), String> { self.result("folder", ()) }
        fn write_note(&mut self, note: &Note) -> Result<(), String> {
            self.notes.push(note.state.clone());
            let step = format!("note {}", note.state);
            self.calls.push(step.clone());
            if self.fail == step { Err("no room".into()) } else { Ok(()) }
        }
        fn remove_note(&mut self) { self.calls.push("remove note".into()); }
        fn stop_stack(&mut self) -> Result<(), String> { self.result("stop", ()) }
        fn copy_data(&mut self) -> Result<String, String> { self.result("copy", "crewhub-backup-x.tar".to_string()) }
        fn keep_previous(&mut self) -> Result<String, String> { self.result("keep", "Crewhub-0.1.0.app".to_string()) }
        fn install(&mut self) -> Result<String, String> { self.result("install", "/Applications/Crewhub.app".to_string()) }
        fn release_claim(&mut self) { self.calls.push("release".into()); }
        fn restart(&mut self) { self.calls.push("restart".into()); }
        fn recover(&mut self, word: &str, stopped: bool) { self.calls.push(format!("recover {word} stopped={stopped}")); }
    }

    fn update(fail: &'static str) -> (Result<(), &'static str>, Vec<String>) {
        let mut fake = Fake { fail, calls: Vec::new(), notes: Vec::new() };
        let result = run(&mut fake, "0.1.0", "0.1.1", 1, 77);
        (result, fake.calls)
    }

    #[test]
    fn a_good_update_runs_every_step_in_the_decided_order() {
        let (result, calls) = update("");
        assert_eq!(result, Ok(()));
        assert_eq!(
            calls,
            ["show updating", "download", "folder", "note downloaded", "stop", "show updatecopy", "note copying", "copy", "note copied", "keep", "log update", "show updating", "install", "log update", "release", "restart"]
        );
    }

    #[test]
    fn a_failed_step_installs_nothing_after_it_and_never_restarts() {
        let cases = [
            ("download", "updatefailed", false, false),
            ("folder", "updatefolder", false, false),
            ("note downloaded", "updatefailed", false, false),
            ("stop", "updatefailed", true, true),
            ("note copying", "updatefailed", true, true),
            ("copy", "updatecopyfailed", true, true),
            ("note copied", "updatefailed", true, true),
            ("keep", "updatekeepfailed", true, true),
            ("install", "updateinstallfailed", true, true),
        ];
        for (step, word, stopped, note_removed) in cases {
            let (result, calls) = update(step);
            assert_eq!(result, Err(word), "{step}");
            let at = calls.iter().position(|c| c == step).unwrap_or_else(|| panic!("{step} never ran"));
            let after: Vec<&str> = calls[at + 1..].iter().map(String::as_str).collect();
            assert!(!after.contains(&"restart") && !after.contains(&"release"), "{step}: {after:?}");
            assert_eq!(calls.iter().filter(|c| *c == "install").count(), usize::from(step == "install"), "{step}: install ran after a failure");
            assert_eq!(after.contains(&"remove note"), note_removed, "{step}: {after:?}");
            assert_eq!(after.last().copied(), Some(format!("recover {word} stopped={stopped}").as_str()), "{step}: {after:?}");
        }
    }



    /// A panic inside a step releases the lock, the session's recovery runs ONCE (the old stack started with the token, the menu released), and the poisoned
    /// lock is usable afterwards. A failed step's `release_after` recovers once too, and a disarmed session (the success path) recovers nothing.
    #[test]
    fn a_panic_while_the_update_holds_the_stack_recovers_once_and_leaves_the_lock_usable() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        use std::sync::Arc;
        static STACK: Stack = Stack::new();
        let (unwound, released) = (Arc::new(AtomicUsize::new(0)), Arc::new(AtomicUsize::new(0)));
        let session = |u: Arc<AtomicUsize>, r: Arc<AtomicUsize>| {
            UpdateSession::new(
                &STACK,
                Box::new(move |token: &StackToken| {
                    let _ = token;
                    assert_eq!(STACK.holder(), Some("update"), "the old stack is started UNDER the lock");
                    u.fetch_add(1, Ordering::SeqCst);
                }),
                Box::new(move || {
                    r.fetch_add(1, Ordering::SeqCst);
                }),
            )
        };
        let (u, r) = (unwound.clone(), released.clone());
        let result = std::thread::spawn(move || {
            let mut s = session(u, r);
            s.hold(Duration::from_secs(1)).unwrap();
            panic!("a step panics");
        })
        .join();
        assert!(result.is_err());
        assert_eq!((unwound.load(Ordering::SeqCst), released.load(Ordering::SeqCst)), (1, 1));
        assert!(STACK.try_take("after the panic").is_some(), "the poisoned lock is usable");
        // a failed step: release_after starts the old stack once, then nothing more on drop
        let (u, r) = (Arc::new(AtomicUsize::new(0)), Arc::new(AtomicUsize::new(0)));
        {
            let mut s = session(u.clone(), r.clone());
            s.hold(Duration::from_secs(1)).unwrap();
            let mut started = 0;
            assert!(s.release_after(|_| started += 1));
            assert_eq!(started, 1);
            assert!(STACK.holder().is_none(), "released after the start");
        }
        assert_eq!((u.load(Ordering::SeqCst), r.load(Ordering::SeqCst)), (0, 1));
        // the success path: disarmed, nothing recovered
        let (u, r) = (Arc::new(AtomicUsize::new(0)), Arc::new(AtomicUsize::new(0)));
        {
            let mut s = session(u.clone(), r.clone());
            s.hold(Duration::from_secs(1)).unwrap();
            s.disarm();
        }
        assert_eq!((u.load(Ordering::SeqCst), r.load(Ordering::SeqCst)), (0, 0));
    }

    #[test]
    fn only_previous_bundle_names_of_their_shape_are_ever_removed() {
        assert!(previous_name_ok("Crewhub-0.1.0.app", "Crewhub"));
        assert!(previous_name_ok(".Crewhub Lab-0.0.9.app.partial", "Crewhub Lab"));
        assert!(previous_name_ok("Crewhub Lab-0.1.1.app", "Crewhub Lab"));
        assert!(!previous_name_ok("Crewhub.app", "Crewhub"));
        assert!(!previous_name_ok(".Crewhub-0.1.0.app", "Crewhub"));
        assert!(!previous_name_ok("Crewhub-0.1.0.app.partial", "Crewhub"));
        assert!(!previous_name_ok("Other-0.1.0.app", "Crewhub"));
        assert!(!previous_name_ok("Crewhub-../x.app", "Crewhub"));
        assert!(!previous_name_ok("notes.txt", "Crewhub"));
    }

    #[test]
    fn a_folder_this_user_cannot_change_is_refused() {
        use std::os::unix::fs::PermissionsExt;
        let nanos = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos();
        let base = std::env::temp_dir().join(format!("can-replace-{}-{nanos}", std::process::id()));
        let bundle = base.join("Crewhub.app");
        std::fs::create_dir_all(&bundle).unwrap();
        assert_eq!(can_replace(&bundle), Ok(()));
        std::fs::set_permissions(&base, std::fs::Permissions::from_mode(0o555)).unwrap();
        assert!(can_replace(&bundle).is_err(), "the folder that holds the bundle is 0555");
        std::fs::set_permissions(&base, std::fs::Permissions::from_mode(0o755)).unwrap();
        std::fs::set_permissions(&bundle, std::fs::Permissions::from_mode(0o555)).unwrap();
        assert!(can_replace(&bundle).is_err(), "the bundle itself is 0555");
        std::fs::set_permissions(&bundle, std::fs::Permissions::from_mode(0o755)).unwrap();
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn a_second_check_is_told_busy_and_a_panic_gives_the_flag_back() {
        use std::sync::atomic::{AtomicBool, Ordering};
        let flag = AtomicBool::new(false);
        let first = Busy::begin(&flag).expect("the first check");
        assert!(Busy::begin(&flag).is_none(), "a second check while one runs");
        drop(first);
        assert!(!flag.load(Ordering::SeqCst));
        let panicked = std::panic::catch_unwind(|| {
            let _busy = Busy::begin(&flag).unwrap();
            panic!("a check that panics");
        });
        assert!(panicked.is_err());
        assert!(!flag.load(Ordering::SeqCst), "the panic left the flag set");
        assert!(Busy::begin(&flag).is_some());
    }

    /// Each update word is ONE sentence (P3), every word `run` can return has one, and none is left in ui/page.js (TASK-4).
    #[test]
    fn every_update_word_is_one_sentence_and_none_is_in_the_page() {
        for (word, text, _) in WORDS {
            let inner = &text[..text.len() - 1];
            assert!(text.ends_with('.'), "{word}: {text}");
            assert!(![". ", "? ", "! "].iter().any(|end| inner.contains(end)), "{word} has more than one sentence: {text}");
        }
        for word in ["updatefailed", "updatefolder", "updatecopyfailed", "updatekeepfailed", "updateinstallfailed", "updatecopyresume", "updated", "updatenotdone"] {
            assert!(WORDS.iter().any(|(w, _, _)| *w == word), "{word} has no sentence");
        }
        let page = include_str!("../ui/page.js");
        for (word, _, _) in WORDS {
            assert!(!page.contains(&format!("{word}:")), "{word} is still in page.js");
        }
    }

    /// The update sentences are needles of the release search (TASK-4 step A2 M5): release-needles.txt holds every one, word for word.
    #[test]
    fn every_update_sentence_is_a_needle_of_the_release_search() {
        let needles = include_str!("../../scripts/release-needles.txt");
        for (word, text, _) in WORDS {
            assert!(needles.lines().any(|l| l == format!("updater\t{text}")), "{word}'s sentence is not in release-needles.txt");
            assert!(needles.lines().any(|l| l == format!("updater\t{word}")) || matches!(word, "updating" | "updatecopy" | "updated"), "{word} is not a needle");
        }
    }

}
