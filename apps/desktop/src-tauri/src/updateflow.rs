//! The update in the shell (CL-297 S9c), compiled in ONLY with the cargo feature `updater` (TASK-4 step A: OFF in the app without updates, so its bundle holds
//! none of this). The pure parts and the order are updater.rs; this is the shell's side: the check (the addresses one at a time), the question, the steps of
//! `updater::run` for the real shell (`Real`), the pending note at start (`settle_pending`), the resumed copy, the previous bundle, the update timer, and the
//! state only an update needs (`UpdateState`). The stack lock it holds is stack.rs (outside the feature).

use std::path::{Path, PathBuf};
use std::process::Child;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use tauri::menu::MenuItem;
use tauri::{AppHandle, Manager};
use tauri_plugin_updater::UpdaterExt;

use crate::stack::StackToken;
use crate::{boot_locked, datadir, log_file, note, refused, sidecar, start_on_port, stop_child_locked, updater, with_claim, State, CLAIM, STACK};
#[cfg(feature = "lab")]
use crate::{labknobs, quit, restart_stack, start_sidecar};

/// What `settle_pending` decided for this start.
enum Next {
    /// start the stack
    Start,
    /// a copy was cut off (a `copying` note of a process that is gone, or a `backup/.work` with no note): finish it first, then start. `note`: the
    /// `copying` note is deleted once the copy was made again
    ResumeCopy { note: bool },
    /// another process (a second instance) is copying: nothing is started
    Hold,
}

/// What only an update needs, managed beside the shell's `State`.
#[derive(Default)]
pub struct UpdateState {
    updating: AtomicBool,                               // one check or update at a time (the menu item and the timer); held through updater::Busy
    declined: Mutex<Option<String>>,                    // the version the person answered "Later" for: not asked again by the timer until the next start (Q4)
    announce: Mutex<Option<&'static str>>,              // a page word to show once before the web app (`updated`, `updatenotdone`), set by `settle_pending`
    settle_after_health: Mutex<Option<String>>,         // the version a completed update came from: its note is deleted once the new version answered health
    pub lockable: Mutex<Vec<MenuItem<tauri::Wry>>>,     // the menu items disabled while an update holds the stack (UI only: STACK is the guard)
    copier: Mutex<Option<Child>>,                       // copy-data while it runs: the app's end stops it (TASK-3 item 3)
}

/// The app ends (`RunEvent::Exit`): a copy in progress stops with it (its pipe closes too when the process is gone; this is the polite first signal). This is
/// the exit road, the one named exception of the stack lock: it does not wait for anybody.
pub fn stop_copier_at_exit(app: &AppHandle) {
    let copier = app.state::<UpdateState>().copier.lock().unwrap().take();
    if let Some(mut child) = copier {
        note(&app.state::<State>().data, "the app ends while copy-data runs: it is stopped (no copy is kept)");
        sidecar::stop_at_exit(&mut child, 5);
    }
}

/// Disable or enable the menu items that would act on the stack. UI only: the guard is STACK.
pub fn menu_locked(app: &AppHandle, locked: bool) {
    let items = app.state::<UpdateState>().lockable.lock().unwrap().clone();
    for item in &items {
        let _ = item.set_enabled(!locked);
    }
    // CL-402 (outside review r1): unlocking enables EVERY lockable item, "Use another port" included: when the budget of held ports is used it is disabled again
    if !locked {
        crate::port_budget_item(app);
    }
    // the lab reads the items' state back from the menu itself (the proof that they ARE disabled, not only that we asked)
    #[cfg(feature = "lab")]
    {
        let state = app.state::<State>();
        let shown: Vec<String> = items
            .iter()
            .map(|item| format!("{}: {}", item.text().unwrap_or_default(), if item.is_enabled().unwrap_or(true) { "enabled" } else { "disabled" }))
            .collect();
        note(&state.data, &format!("update: menu {} ({})", if locked { "locked" } else { "unlocked" }, shown.join(", ")));
    }
}

// ---- the update (S9c, mac-lab/S9c-DECIDED.md; the pure parts and the order are in updater.rs) ------------------------------------------------------------

/// The first check 60 s after the first health (Q7), then every 6 hours, and by the menu item.
const UPDATE_FIRST_CHECK: Duration = Duration::from_secs(60);
const UPDATE_PERIOD: Duration = Duration::from_secs(6 * 3600);
/// The check ends after this (the plugin builder's timeout: it covers the check ONLY).
const UPDATE_CHECK_TIMEOUT: Duration = Duration::from_secs(600);
/// The download ends after this (Q3, with the size cap). READ tauri-plugin-updater 2.13.2: `check()` builds the `Update` with `timeout: None` and `download`
/// uses `Update.timeout`, so the builder's timeout never reaches the download: the app sets the field itself and keeps its own deadline as well.
const UPDATE_DOWNLOAD_TIMEOUT: Duration = Duration::from_secs(600);
static UPDATE_TIMER: AtomicBool = AtomicBool::new(false);

fn now_seconds() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

/// Point the window at our own page with a word of an update, and put its sentence (updater::WORDS: not in ui/page.js, TASK-4) into the page, only while
/// the window shows that very page (protocol, host and path compared by `===`), a few times while it loads.
fn show_word(app: &AppHandle, word: &str) {
    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    let _ = window.eval(&format!("window.location.replace('tauri://localhost/index.html#e={word}')"));
    let Some((_, text, progress)) = updater::WORDS.iter().find(|(w, _, _)| *w == word) else {
        return;
    };
    let (Ok(text), title) = (serde_json::to_string(text), if *progress { "Crewhub" } else { "Crewhub: problem" }) else {
        return;
    };
    std::thread::spawn(move || {
        for _ in 0..6 {
            std::thread::sleep(Duration::from_millis(150));
            let _ = window.eval(&format!(
                "if (location.protocol === 'tauri:' && location.host === 'localhost' && location.pathname === '/index.html') {{ var m=document.getElementById('message'); if(m){{m.textContent={text}; document.title='{title}';}} }}"
            ));
        }
    });
}

/// At every (re)start under the stack lock, before anything starts: settle the pending note; false when this start must not go on (another instance copies,
/// or a cut-off copy is finished first on its own thread, which then starts the stack itself).
pub fn before_start(app: &AppHandle) -> bool {
    match settle_pending(app) {
        Next::Start => true,
        Next::Hold => {
            show_word(app, "updatecopy");
            false
        }
        Next::ResumeCopy { note: remove_note } => {
            // the copy runs on its own thread (never the main one) under its own hold of the lock, which it gets once this start lets go of it
            let app = app.clone();
            std::thread::spawn(move || {
                let Some(token) = STACK.take_within("resume", Duration::from_secs(15), Duration::from_millis(20)) else {
                    refused(&app, "the copy that an interrupted update started");
                    return;
                };
                resume_copy(&app, &token, remove_note);
                start_on_port(&app, &token);
            });
            false
        }
    }
}

/// A pid that is a running process and not this one (a `copying` note's writer that still runs is another instance).
fn other_process_alive(pid: u32) -> bool {
    pid != std::process::id() && i32::try_from(pid).is_ok_and(|pid| unsafe { libc::getpgid(pid) } >= 0)
}

/// At every (re)start, right after the claim, under the stack lock and BEFORE the sidecar: the leftovers of a cut-off keep (`.partial` in
/// `backup/previous-app`, by exact name, TASK-3 item 7), then what a pending note means (updater::settle). It is deleted now, except after a completed update
/// (deleted once the new version answered health, `after_health`) and a cut-off copy (deleted when the copy has been made again, `resume_copy`).
fn settle_pending(app: &AppHandle) -> Next {
    let state = app.state::<State>();
    remove_previous_leftovers(app);
    let running = app.package_info().version.to_string();
    let found = with_claim(&state.data, |claimed| claimed.read_file(updater::NOTE, 4096));
    let bytes = match found {
        Some(Ok(bytes)) => bytes,
        Some(Err(_)) => Some(b"unreadable".to_vec()), // a note that is a link, not ours, too large: never trusted, deleted below
        None => None,
    };
    let (settled, line) = updater::settle(&running, bytes.as_deref(), now_seconds(), &other_process_alive);
    if let Some(line) = line {
        note(&state.data, &line);
    }
    match settled {
        updater::Settled::CopyBusy { owner_alive: true } => return Next::Hold,
        updater::Settled::CopyBusy { owner_alive: false } => return Next::ResumeCopy { note: true },
        _ => {}
    }
    match settled {
        updater::Settled::Nothing | updater::Settled::CopyBusy { .. } => {}
        updater::Settled::Complete { from, announce } => {
            *app.state::<UpdateState>().settle_after_health.lock().unwrap() = Some(from);
            if announce {
                // the note says `announced` BEFORE the word is shown: a start that never reaches health (the note stays until health) does not say it again
                let marked = bytes.as_deref().and_then(updater::mark_announced);
                match marked.and_then(|text| with_claim(&state.data, |claimed| claimed.write_file(updater::NOTE, text.as_bytes()))) {
                    Some(Ok(())) => {
                        note(&state.data, "update: the page says updated once (the note now says announced)");
                        *app.state::<UpdateState>().announce.lock().unwrap() = Some("updated");
                    }
                    _ => note(&state.data, "update: the note could not be marked announced: the page does not say updated"),
                }
            }
        }
        updater::Settled::NotDone => {
            *app.state::<UpdateState>().announce.lock().unwrap() = Some("updatenotdone");
            let _ = with_claim(&state.data, |claimed| claimed.remove_file(updater::NOTE));
        }
        updater::Settled::Interrupted | updater::Settled::Dropped => {
            let _ = with_claim(&state.data, |claimed| claimed.remove_file(updater::NOTE));
        }
    }
    // a work folder of copy-data with NO copying note (the note could not be written, or an older shell): the same road as a cut-off copy
    if matches!(with_claim(&state.data, |claimed| claimed.existing_dir(&["backup", ".work"])), Some(Ok(Some(_)))) {
        note(&state.data, "update: a work folder of an interrupted copy was found (backup/.work): finishing the copy first");
        return Next::ResumeCopy { note: false };
    }
    Next::Start
}

/// The work files copy-data makes in `backup/.work` (copydata.py WORK_NAMES): the only names removed there.
const WORK_NAMES: [&str; 6] = ["crewhub.db", "uploads.tar", "out.tar", "crewhub.db-journal", "crewhub.db-wal", "crewhub.db-shm"];

/// TASK-3 item 2: a copy that an update started was cut off. Under the stack lock and before anything else starts: the work folder is cleared by EXACT
/// names (each one logged; anything else in it is left alone and copy-data then refuses it), the copy is made again, and the note is deleted whatever the
/// copy's outcome (the data was never changed by an update that did not install, so the old version starts either way; a failure is one line and the word).
fn resume_copy(app: &AppHandle, token: &StackToken, remove_note: bool) {
    let data = app.state::<State>().data.clone();
    show_word(app, "updatecopyresume");
    let work = with_claim(&data, |claimed| claimed.existing_dir(&["backup", ".work"]));
    if let Some(Ok(Some(dir))) = work {
        for name in datadir::names_in(&dir).unwrap_or_default() {
            if !WORK_NAMES.contains(&name.as_str()) {
                note(&data, &format!("update: backup/.work holds {name}, which copy-data did not make: left alone"));
                continue;
            }
            match with_claim(&data, |_| datadir::remove_regular_in(&dir, &name)) {
                Some(Ok(true)) => note(&data, &format!("update: a leftover of the interrupted copy was removed: backup/.work/{name}")),
                Some(Ok(false)) => {}
                other => note(&data, &format!("update: backup/.work/{name} could not be removed: {}", other.map(|r| r.err().map(|e| e.to_string()).unwrap_or_default()).unwrap_or_default())),
            }
        }
        if let Some(Ok(Some(backup))) = with_claim(&data, |claimed| claimed.existing_dir(&["backup"])) {
            match datadir::rmdir_in(&backup, ".work") {
                Ok(()) => note(&data, "update: the work folder of the interrupted copy was removed (backup/.work)"),
                Err(error) => note(&data, &format!("update: backup/.work stays ({error})")),
            }
        }
    }
    match copy_data_now(app, token) {
        Ok(_) => {}
        Err(why) => {
            note(&data, &format!("update: the copy could not be finished: {why}; the version you have starts"));
            note(&data, "problem: updatecopyfailed");
            show_word(app, "updatecopyfailed");
            std::thread::sleep(Duration::from_secs(5));
        }
    }
    if remove_note {
        let _ = with_claim(&data, |claimed| claimed.remove_file(updater::NOTE));
    }
}

/// `copy-data` with the API stopped (closed path, F5), under the stack lock: exit 0 and `copy-data ok: <name>`, or "nothing to copy" when there is no
/// database yet.
/// The copier stops with the shell (TASK-3 item 3): its stdin is a pipe whose write end is held HERE until it has ended (dropped only after the wait), and
/// it is told the shell's pid as the second line; the app's end (`RunEvent::Exit`) stops it too.
fn copy_data_now(app: &AppHandle, _token: &StackToken) -> Result<String, String> {
    use std::io::Read;
    let state = app.state::<State>();
    let data = state.data.clone();
    let binary = sidecar::binary(app.path().resource_dir().ok()).ok_or("the sidecar program is missing")?;
    let err = log_file(&data, "sidecar.log").ok_or("the data folder is no longer the claimed one")?;
    // the spawn and the registration in the copier slot in ONE lifecycle section (TASK-4 step A3-1)
    let mut register = |child: std::process::Child| {
        // the lab ends the shell at once, with no handler, while the copier it just started runs (labknobs, feature `lab` only): it must stop by itself
        #[cfg(feature = "lab")]
        if labknobs::exit_at().as_deref() == Some("copy") {
            note(&data, &format!("update: the lab ends the shell now (no handler) while copy-data (pid {}) runs", child.id()));
            unsafe { libc::_exit(0) };
        }
        *app.state::<UpdateState>().copier.lock().unwrap() = Some(child);
    };
    let (pipe, mut stdout) = sidecar::spawn_copy(&binary, &data, err, &mut register, _token).map_err(|error| format!("copy-data could not be started: {error}"))?;
    let mut out = String::new();
    if let Some(stdout) = stdout.as_mut() {
        let _ = stdout.read_to_string(&mut out);
    }
    let taken = app.state::<UpdateState>().copier.lock().unwrap().take();
    let code = match taken {
        Some(mut child) => child.wait().ok().and_then(|status| status.code()).unwrap_or(-1),
        None => return Err("copy-data was stopped because the app ends".to_string()),
    };
    drop(pipe); // only now: while the copier ran, the write end stayed open
    match (code, out) {
        (7, _) => Err("copy-data stopped: its parent went away or it was told to stop (exit 7); no copy was kept".to_string()),
        (0, out) => {
            if let Some(rest) = out.lines().find_map(|line| line.strip_prefix("copy-data ok: ")) {
                let name = rest.split(' ').next().unwrap_or("").to_string();
                note(&data, &format!("copy-data ok: {name}"));
                Ok(name)
            } else if out.contains("nothing to copy") {
                note(&data, "copy-data: nothing to copy (no database yet)");
                Ok(String::new())
            } else {
                Err("copy-data said nothing it should".to_string())
            }
        }
        (code, _) => Err(format!("copy-data exit {code} (the sidecar log says why)")),
    }
}

/// TASK-3 item 7: what a cut-off keep left in `backup/previous-app` (a `.partial`), removed by exact name at every start, each with one line.
fn remove_previous_leftovers(app: &AppHandle) {
    let data = app.state::<State>().data.clone();
    let Ok((_, stem)) = running_bundle() else {
        return;
    };
    let Some(Ok(Some(dir))) = with_claim(&data, |claimed| claimed.existing_dir(&PREVIOUS)) else {
        return;
    };
    for name in datadir::names_in(&dir).unwrap_or_default() {
        if name.starts_with('.') && name.ends_with(".app.partial") && updater::previous_name_ok(&name, &stem) {
            match remove_previous_entry(&data, &name) {
                Ok(()) => note(&data, &format!("update: a leftover was removed: backup/previous-app/{name}")),
                Err(why) => note(&data, &format!("update: a leftover could not be removed: backup/previous-app/{name}: {why}")),
            }
        }
    }
}

/// Once health answered: settle a completed update's note, show a pending word once (3 s), and start the update timer (once per process).
pub fn after_health(app: &AppHandle) {
    let state = app.state::<State>();
    let completed = app.state::<UpdateState>().settle_after_health.lock().unwrap().take();
    if let Some(from) = completed {
        match with_claim(&state.data, |claimed| claimed.remove_file(updater::NOTE)) {
            Some(Ok(())) => note(&state.data, "update: the pending note was settled"),
            _ => note(&state.data, "update: the pending note could not be removed"),
        }
        prune_previous(app, &from);
    }
    let word = app.state::<UpdateState>().announce.lock().unwrap().take();
    if let Some(word) = word {
        show_word(app, word);
        std::thread::sleep(Duration::from_secs(3));
    }
    if state.has_updater && !UPDATE_TIMER.swap(true, Ordering::SeqCst) {
        let app = app.clone();
        std::thread::spawn(move || {
            std::thread::sleep(first_check_delay());
            loop {
                check_for_update(&app, false);
                std::thread::sleep(update_period());
            }
        });
    }
}

/// The running bundle (`<x>.app`) and its name without `.app`.
fn running_bundle() -> Result<(PathBuf, String), String> {
    let exe = std::env::current_exe().map_err(|error| error.to_string())?;
    let bundle = tauri_plugin_updater::extract_path_from_executable(&exe).map_err(|error| error.to_string())?;
    let stem = bundle.file_stem().and_then(|s| s.to_str()).filter(|s| !s.is_empty()).ok_or("the bundle has no name")?.to_string();
    Ok((bundle, stem))
}

const PREVIOUS: [&str; 2] = ["backup", "previous-app"];

/// Remove one entry of `backup/previous-app` by its exact name, only a name of the shape `<stem>-<version>.app[.partial]` (updater::previous_name_ok), only
/// while the data folder is still the claimed one. Absent is fine.
fn remove_previous_entry(data: &Path, name: &str) -> Result<(), String> {
    let (_, stem) = running_bundle()?;
    if !updater::previous_name_ok(name, &stem) {
        return Err(format!("{name} is not the name of a previous version: left alone"));
    }
    let path = data.join(PREVIOUS[0]).join(PREVIOUS[1]).join(name);
    with_claim(data, |_| ()).ok_or("the data folder is no longer the claimed one")?;
    match std::fs::symlink_metadata(&path) {
        Ok(info) if info.is_dir() => std::fs::remove_dir_all(&path).map_err(|error| error.to_string()),
        Ok(_) => std::fs::remove_file(&path).map_err(|error| error.to_string()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.to_string()),
    }
}

/// After the health of a completed update: keep only the bundle of the version it came from (one previous bundle, never more).
fn prune_previous(app: &AppHandle, from: &str) {
    let data = app.state::<State>().data.clone();
    let Ok((_, stem)) = running_bundle() else {
        return;
    };
    let keep = format!("{stem}-{from}.app");
    let listed = with_claim(&data, |claimed| claimed.sub_dir(&PREVIOUS).and_then(|dir| datadir::names_in(&dir)));
    let Some(Ok(names)) = listed else {
        return;
    };
    for name in names.into_iter().filter(|n| *n != keep && (n.ends_with(".app") || n.ends_with(".app.partial"))) {
        match remove_previous_entry(&data, &name) {
            Ok(()) => note(&data, &format!("update: an older previous version was removed: {name}")),
            Err(why) => note(&data, &format!("update: an older previous version could not be removed: {name}: {why}")),
        }
    }
}

/// The lab may shorten the first delay (labknobs, feature `lab` only).
fn first_check_delay() -> Duration {
    #[cfg(feature = "lab")]
    if let Some(delay) = labknobs::first_check() {
        return delay;
    }
    UPDATE_FIRST_CHECK
}

/// The lab may shorten the period (labknobs, feature `lab` only): a second check in one run proves that a failed one let go of the busy flag.
fn update_period() -> Duration {
    #[cfg(feature = "lab")]
    if let Some(period) = labknobs::period() {
        return period;
    }
    UPDATE_PERIOD
}

/// The lab may shorten the download timeout (labknobs, feature `lab` only), to prove that a stalled download ends.
fn download_timeout() -> Duration {
    #[cfg(feature = "lab")]
    if let Some(limit) = labknobs::download_timeout() {
        return limit;
    }
    UPDATE_DOWNLOAD_TIMEOUT
}

/// A native message with one button (the menu item's answers). Not waited for.
fn message(app: &AppHandle, text: &str) {
    let text = text.to_string();
    let _ = app.run_on_main_thread(move || {
        let dialog = rfd::AsyncMessageDialog::new().set_title("Crewhub").set_description(text).set_buttons(rfd::MessageButtons::Ok).show();
        std::thread::spawn(move || tauri::async_runtime::block_on(dialog));
    });
}

/// Ask, always (never a silent update): a native dialog from rfd, built on the main thread and waited for on a plain thread (rfd needs a windowed app on
/// macOS; the window exists long before the first check). The lab answers without a person (labknobs, feature `lab` only, Q8).
fn ask(app: &AppHandle, from: &str, to: &str) -> bool {
    #[cfg(feature = "lab")]
    if let Some(answer) = labknobs::update_answer() {
        note(&app.state::<State>().data, &format!("update: the lab answered {answer}"));
        return answer == "update";
    }
    let (tx, rx) = std::sync::mpsc::channel();
    let text = format!("Crewhub {to} is available (you have {from}). Update now?");
    let asked = app.run_on_main_thread(move || {
        let dialog = rfd::AsyncMessageDialog::new()
            .set_level(rfd::MessageLevel::Info)
            .set_title("Crewhub update")
            .set_description(text)
            .set_buttons(rfd::MessageButtons::OkCancelCustom("Update".to_string(), "Later".to_string()))
            .show();
        std::thread::spawn(move || {
            let _ = tx.send(tauri::async_runtime::block_on(dialog));
        });
    });
    if asked.is_err() {
        return false;
    }
    matches!(rx.recv(), Ok(rfd::MessageDialogResult::Custom(label)) if label == "Update")
}

/// The sentence of a folder the app cannot change (TASK-3 item 5), the page word `updatefolder` in words.
const FOLDER_SENTENCE: &str = "Crewhub cannot update itself here: it is in a folder you cannot change, so install the new version from the disk image.";

/// Show a word on the shell's page for 10 s, then the web app again (a refusal before anything was stopped).
fn say_then_back(app: &AppHandle, word: &str) {
    note(&app.state::<State>().data, &format!("problem: {word}"));
    show_word(app, word);
    std::thread::sleep(Duration::from_secs(10));
    let port = *app.state::<State>().port.lock().unwrap();
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.eval(&format!("window.location.replace('http://127.0.0.1:{port}/')"));
    }
}

/// The build's update addresses, in their order (plugins.updater.endpoints).
fn endpoints(app: &AppHandle) -> Vec<tauri::Url> {
    app.config()
        .plugins
        .0
        .get("updater")
        .and_then(|u| u.get("endpoints"))
        .and_then(|e| e.as_array())
        .map(|list| list.iter().filter_map(|v| v.as_str()).filter_map(|s| tauri::Url::parse(s).ok()).collect())
        .unwrap_or_default()
}

/// Check for a new version; when one is offered and the person says "Update", run the update (updater::run). `manual`: the menu item (always answers).
/// The addresses are asked ONE AT A TIME (TASK-2 section 12): READ tauri-plugin-updater 2.13.2 `check()`, which tries its endpoints in order but RETURNS at
/// the first 2xx body that is not JSON (`res.json().await?`), so an HTML login page on the first address would end the check; asked one by one, every
/// failure of an address goes on to the next, and the app knows which address answered (`Update` does not say).
pub fn check_for_update(app: &AppHandle, manual: bool) {
    let state = app.state::<State>();
    let data = state.data.clone();
    if !state.has_updater {
        if manual {
            message(app, "Updates are off: this build has no update key.");
        }
        return;
    }
    if STACK.holder() == Some("update") {
        note(&data, "update: the stack is being updated: no check");
        return;
    }
    // released by the guard's drop, also when anything below panics (item 11)
    let upd = app.state::<UpdateState>();
    let Some(_busy) = updater::Busy::begin(&upd.updating) else {
        note(&data, "update: a check is already running");
        if manual {
            message(app, "A check is already running.");
        }
        return;
    };
    let addresses = endpoints(app);
    note(&data, &format!("update: checking {} address(es)", addresses.len()));
    let mut answered = None;
    let mut last_error = String::from("no update address in this build");
    for address in &addresses {
        let one = vec![address.clone()];
        let checked = tauri::async_runtime::block_on(async { app.updater_builder().endpoints(one)?.timeout(UPDATE_CHECK_TIMEOUT).build()?.check().await });
        match checked {
            Ok(found) => {
                answered = Some((address.clone(), found));
                break;
            }
            Err(error) => {
                note(&data, &format!("update: {} gave no manifest: {error}", updater::offered_by(address)));
                last_error = error.to_string();
            }
        }
    }
    let Some((address, found)) = answered else {
        note(&data, &format!("update: check failed: {last_error}"));
        if manual {
            message(app, "Crewhub could not check for updates.");
        }
        return;
    };
    let Some(update) = found else {
        note(&data, &format!("update: no newer version offered (asked {})", updater::offered_by(&address)));
        if manual {
            message(app, "Crewhub is up to date.");
        }
        return;
    };
    let (from, to) = (update.current_version.clone(), update.version.clone());
    if !updater::accept_url(&update.download_url, cfg!(feature = "lab")) {
        note(&data, &format!("update: check failed: the address of version {to} is not accepted"));
        if manual {
            message(app, "Crewhub could not check for updates.");
        }
        return;
    }
    if !manual && app.state::<UpdateState>().declined.lock().unwrap().as_deref() == Some(to.as_str()) {
        note(&data, &format!("update: {to} offered again; the person said Later in this run"));
        return;
    }
    note(&data, &format!("update: {to} offered by {}", updater::offered_by(&address)));
    // TASK-3 item 5: a folder this user cannot change is refused BEFORE the question (so before anything is stopped, and the plugin's administrator
    // fallback is never reached)
    if let Err(why) = running_bundle().and_then(|(bundle, _)| updater::can_replace(&bundle)) {
        note(&data, &format!("update: Crewhub cannot replace itself here: {why}; nothing was stopped"));
        if manual {
            message(app, FOLDER_SENTENCE);
        }
        say_then_back(app, "updatefolder");
        return;
    }
    if !ask(app, &from, &to) {
        note(&data, &format!("update: the person chose Later for {to}"));
        *app.state::<UpdateState>().declined.lock().unwrap() = Some(to);
        return;
    }
    note(&data, &format!("update: the person chose Update to {to}"));
    // the session owns the recovery: dropped while armed (a panic in a step, a road without a restart) it starts the old stack under the lock and unlocks
    // the menu, once
    let (unwind_app, release_app) = (app.clone(), app.clone());
    let session = updater::UpdateSession::new(
        &STACK,
        Box::new(move |token| {
            note(&unwind_app.state::<State>().data, "update: the update panicked or ended without a restart: the old stack is started again");
            boot_locked(&unwind_app, token);
        }),
        Box::new(move || menu_locked(&release_app, false)),
    );
    let mut real = Real { app: app.clone(), update, bytes: None, session };
    let _ = updater::run(&mut real, &from, &to, now_seconds(), std::process::id()); // Ok: it does not return (restart)
}

/// The real shell's steps of an update (updater::Steps).
struct Real {
    app: AppHandle,
    update: tauri_plugin_updater::Update,
    bytes: Option<Vec<u8>>,
    session: updater::UpdateSession<'static>,
}

impl updater::Steps for Real {
    fn show(&mut self, word: &str) {
        show_word(&self.app, word);
    }

    fn log(&mut self, line: &str) {
        note(&self.app.state::<State>().data, line);
    }

    /// In memory, verified against the baked key by the plugin (F1). The size cap (Q3): the plugin's progress callback cannot stop it, so the download runs
    /// as a task that is ABORTED when the announced length or the bytes so far pass the cap (polled every 10 ms: the buffer can pass the cap by one poll
    /// interval of traffic plus a chunk). The time (P2a): `Update.timeout` is set on the clone (the plugin leaves it None), and the task is aborted at a
    /// deadline a little after it, so a stalled server can never hold the update (and the busy flag) for good.
    fn download(&mut self) -> Result<(), String> {
        let mut update = self.update.clone();
        let limit = download_timeout();
        update.timeout = Some(limit);
        let deadline = Instant::now() + limit + Duration::from_secs(5);
        let too_big = Arc::new(AtomicBool::new(false));
        let no_size = Arc::new(AtomicBool::new(false));
        let total = Arc::new(AtomicU64::new(0));
        let (flag, unsized_flag, sum) = (too_big.clone(), no_size.clone(), total.clone());
        let (tx, rx) = std::sync::mpsc::channel();
        let task = tauri::async_runtime::spawn(async move {
            let result = update
                .download(
                    move |chunk, length| {
                        let so_far = sum.fetch_add(chunk as u64, Ordering::SeqCst) + chunk as u64;
                        // TASK-3 item 9: no announced length means no bound to check against: refused like a larger one
                        if length.is_none() {
                            unsized_flag.store(true, Ordering::SeqCst);
                        }
                        if length.is_some_and(|l| l > updater::SIZE_CAP) || so_far > updater::SIZE_CAP {
                            flag.store(true, Ordering::SeqCst);
                        }
                    },
                    || {},
                )
                .await;
            let _ = tx.send(result);
        });
        let refused = |too_big: &AtomicBool, no_size: &AtomicBool| {
            if no_size.load(Ordering::SeqCst) {
                Some("the archive has no announced size".to_string())
            } else if too_big.load(Ordering::SeqCst) {
                Some(format!("the archive is larger than {} MiB", updater::SIZE_CAP >> 20))
            } else {
                None
            }
        };
        let result = loop {
            match rx.recv_timeout(Duration::from_millis(10)) {
                // the size rule first, whatever the task returned (a short unannounced body ends with the plugin's signature error before the poll)
                Ok(_) if refused(&too_big, &no_size).is_some() => break Err(refused(&too_big, &no_size).unwrap_or_default()),
                Ok(Ok(bytes)) => {
                    self.bytes = Some(bytes);
                    break Ok(());
                }
                Ok(Err(error)) => break Err(error.to_string()),
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) if refused(&too_big, &no_size).is_some() => {
                    task.abort();
                    break Err(refused(&too_big, &no_size).unwrap_or_default());
                }
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) if Instant::now() > deadline => {
                    task.abort();
                    break Err(format!("the download took longer than {} s", limit.as_secs()));
                }
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
                Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break Err("the download ended without an answer".to_string()),
            }
        };
        // the lab starts a delayed start NOW, before the update takes the stack lock: it must be refused (labknobs, feature `lab` only)
        #[cfg(feature = "lab")]
        if result.is_ok() && labknobs::race() {
            let app = self.app.clone();
            std::thread::spawn(move || lab_delayed_start(&app));
        }
        result
    }

    fn can_replace(&mut self) -> Result<(), String> {
        running_bundle().and_then(|(bundle, _)| updater::can_replace(&bundle))
    }

    fn write_note(&mut self, pending: &updater::Note) -> Result<(), String> {
        let data = self.app.state::<State>().data.clone();
        match with_claim(&data, |claimed| claimed.write_file(updater::NOTE, pending.to_json().as_bytes())) {
            Some(Ok(())) => Ok(()),
            Some(Err(error)) => Err(error.to_string()),
            None => Err("the data folder is no longer the claimed one".to_string()),
        }
    }

    fn remove_note(&mut self) {
        let data = self.app.state::<State>().data.clone();
        let _ = with_claim(&data, |claimed| claimed.remove_file(updater::NOTE));
    }

    /// Take the stack lock (at most 15 s: a start in flight finishes and publishes first), lock the menu, then the existing stop (D1): the supervisor and
    /// its jobs, then the sidecar. The session holds the lock from here to the restart or the recovery.
    fn stop_stack(&mut self) -> Result<(), String> {
        let token = self.session.hold(Duration::from_secs(15))?;
        menu_locked(&self.app, true);
        stop_child_locked(&self.app, token);
        Ok(())
    }

    /// `copy-data` with the API stopped, under the session's hold of the stack lock (`copy_data_now`).
    fn copy_data(&mut self) -> Result<String, String> {
        // the lab's hooks at the moment of the copy (labknobs, feature `lab` only): choose Start again and Quit (both refused), panic (the session
        // recovers), or end the shell at once with no handler while copy-data runs (the next start finishes the copy)
        #[cfg(feature = "lab")]
        {
            let data = self.app.state::<State>().data.clone();
            if labknobs::menu_at().as_deref() == Some("copy") {
                note(&data, "update: the lab chooses Start again and Quit during the copy");
                restart_stack(&self.app);
                quit(&self.app);
            }
            if labknobs::panic_at().as_deref() == Some("copy") {
                panic!("the lab panics during the copy");
            }
        }
        let token = self.session.token().ok_or("the stack lock is not held")?;
        copy_data_now(&self.app, token)
    }

    /// Q5: a copy of the running bundle, `/usr/bin/ditto` (keeps links, modes and extended attributes, so the seal verifies) into a fresh `.partial` name
    /// inside `backup/previous-app` (made through the claimed descriptor, 0700), then renamed relative to that folder's descriptor. The data folder is
    /// checked to be the claimed one before and after the copy.
    fn keep_previous(&mut self) -> Result<String, String> {
        let data = self.app.state::<State>().data.clone();
        let (bundle, stem) = running_bundle()?;
        let version = self.app.package_info().version.to_string();
        let (name, partial) = (format!("{stem}-{version}.app"), format!(".{stem}-{version}.app.partial"));
        let dir = with_claim(&data, |claimed| claimed.sub_dir(&PREVIOUS)).ok_or("the data folder is no longer the claimed one")?.map_err(|error| error.to_string())?;
        remove_previous_entry(&data, &partial)?;
        let mut ditto = std::process::Command::new("/usr/bin/ditto");
        ditto
            .arg(&bundle)
            .arg(data.join(PREVIOUS[0]).join(PREVIOUS[1]).join(&partial))
            .env_clear()
            .envs(sidecar::child_env())
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        sidecar::harden(&mut ditto, &[]);
        let status = sidecar::spawn_child(&mut ditto).and_then(|mut child| child.wait()).map_err(|error| format!("ditto could not start: {error}"))?; // started under the spawn lock (CL-321); the lock is not held while ditto runs
        if !status.success() {
            let _ = remove_previous_entry(&data, &partial);
            return Err(format!("ditto exit {}", status.code().unwrap_or(-1)));
        }
        remove_previous_entry(&data, &name)?;
        with_claim(&data, |_| ()).ok_or("the data folder is no longer the claimed one")?;
        datadir::rename_in(&dir, &partial, &name).map_err(|error| error.to_string())?;
        Ok(name)
    }

    fn install(&mut self) -> Result<String, String> {
        let bytes = self.bytes.take().ok_or("nothing was downloaded")?;
        // UNPROVEN: an update that the app itself downloads and unpacks carries no quarantine mark and starts without a dialog, for a person who approved
        // the app once (S9c U2). The lab proves only the first half (no quarantine on the replaced bundle); the whole question is S10's real flow.
        self.update.install(bytes).map_err(|error| error.to_string())?;
        let exe = std::env::current_exe().map_err(|error| error.to_string())?;
        let path = tauri_plugin_updater::extract_path_from_executable(&exe).map_err(|error| error.to_string())?;
        Ok(path.display().to_string())
    }

    /// After this nothing is written in the data folder (`note` only prints); the new version claims it afresh.
    fn release_claim(&mut self) {
        *CLAIM.lock().unwrap() = None;
    }

    /// From this (non-main) thread: Tauri asks the loop to exit, our RunEvent::Exit handler runs (nothing left to stop), `stop_child_at_exit` removes the one-instance socket (instance.rs),
    /// then the new bundle's executable is spawned with this process's environment and arguments (F7).
    fn restart(&mut self) {
        self.session.disarm();
        self.app.restart();
    }

    /// A step failed: one sentence on the shell's page, for 10 s, on THIS thread (TASK-3 item 1). The stack stopped: the old stack is started again UNDER the
    /// lock the session holds, then the lock is released and the menu unlocked. Nothing stopped: the web app comes back.
    fn recover(&mut self, word: &str, stopped: bool) {
        note(&self.app.state::<State>().data, &format!("problem: {word}"));
        show_word(&self.app, word);
        std::thread::sleep(Duration::from_secs(10));
        let app = self.app.clone();
        if stopped && self.session.release_after(|token| boot_locked(&app, token)) {
            return;
        }
        let port = *self.app.state::<State>().port.lock().unwrap();
        if let Some(window) = self.app.get_webview_window("main") {
            let _ = window.eval(&format!("window.location.replace('http://127.0.0.1:{port}/')"));
        }
    }
}

/// The lab's in-flight start (the race knob, feature `lab` only): it begins before the update takes the stack lock, does what a start does before it
/// starts (check-schema), then asks for the lock the way every start does, once the update holds it: it must be refused.
#[cfg(feature = "lab")]
fn lab_delayed_start(app: &AppHandle) {
    let data = app.state::<State>().data.clone();
    note(&data, "update: the lab begins a delayed start");
    // its check-schema is a start like any other: under the lock (TASK-4 section 3 point 3), taken and let go before the update takes it
    if let (Some(binary), Some(err), Some(token)) = (sidecar::binary(app.path().resource_dir().ok()), log_file(&data, "sidecar.log"), STACK.try_take("lab check-schema")) {
        let _ = sidecar::run_mode(&binary, &["check-schema"], &data, err, Duration::from_secs(60), &|line: &str| note(&data, line), &token);
    }
    // it waits, as a start in flight does, and asks for the lock once the update holds it (at most 15 s; a fast Mac does the whole update in about 1 s)
    std::thread::sleep(Duration::from_millis(200));
    let started = Instant::now();
    while STACK.holder() != Some("update") && started.elapsed() < Duration::from_secs(15) {
        std::thread::sleep(Duration::from_millis(5));
    }
    let Some(token) = STACK.try_take("delayed start") else {
        refused(app, "the lab's delayed start");
        return;
    };
    let port = *app.state::<State>().port.lock().unwrap();
    match sidecar::bind_listener(port) {
        Ok(listener) => start_sidecar(app, listener, &token),
        Err(error) => note(&app.state::<State>().data, &format!("the lab's delayed start: the port is not free ({error})")),
    }
}

