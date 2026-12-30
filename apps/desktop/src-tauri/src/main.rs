//! The crewhub desktop shell (CL-297 S3): one window around the sidecar program.
//!
//! Start: the data folder (0700), the port from `settings.json` (default 8091), the sidecar (`serve ... --parent-pid <this app>`), a loading page, then,
//! when `/api/health` answers, the window shows the API's own web app on `http://127.0.0.1:<port>` (same origin as in a browser). The window has NO Tauri
//! capability (see capabilities/default.json): pages cannot call the app; the app only evaluates text into its OWN pages and navigates the window.
//! A taken port is waited for up to 5 s (a probe every 250 ms: the holder is usually this app's own previous sidecar), then told and OFFERED a different one (menu); it is never changed silently. Single instance. Closing the window hides it; Quit stops the
//! sidecar (SIGTERM, 15 s, SIGKILL, by pid). If the app itself is killed, the sidecar's parent-pid watchdog stops it.
//!
//! Development knobs (not settings): `CHL_SIDECAR_BIN` (the sidecar program), `CHL_APP_DATA` (the data folder). The lab's own knobs are in labknobs.rs,
//! compiled in only with the feature `lab`.

mod apprequest;
mod datadir;
mod instance;
mod links;
mod logscrub;
mod notify;
#[cfg(test)]
mod guards;
mod hold;
#[cfg(feature = "lab")]
mod labguard;
#[cfg(feature = "lab")]
mod labknobs;
mod proof;
mod settings;
mod sidecar;
mod stack;
// The updater (TASK-4 step A): compiled in ONLY with the cargo feature `updater`, which the app without updates does not turn on.
#[cfg(feature = "updater")]
mod updateflow;
#[cfg(feature = "updater")]
mod updater;

use std::path::{Path, PathBuf};
use std::process::Child;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use tauri::menu::{MenuBuilder, MenuItemBuilder, SubmenuBuilder};
use tauri::webview::NewWindowResponse;
use tauri::{AppHandle, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent};

const HEALTH_WAIT: Duration = Duration::from_secs(90);
/// A taken port is waited for a SHORT, BOUNDED time before the problem page: the holder is usually this app's own previous sidecar (the app was ended and started
/// again at once; the old sidecar gives the port up within a second once it sees that its parent is gone). A new probe every PORT_STEP for at most PORT_WAIT; a
/// program that keeps the port gets the same problem page as ever, 5 s later.
const PORT_WAIT: Duration = Duration::from_secs(5);
const PORT_STEP: Duration = Duration::from_millis(250);

struct State {
    data: PathBuf,
    port: Mutex<u16>,
    child: Mutex<Option<Child>>,
    jobs: Mutex<Option<Child>>, // the supervisor of the three background jobs
    generation: Mutex<u64>, // bumped on every (re)start, so an old watcher thread ends
    boots: Mutex<u64>,      // bumped by every boot and every stop: a wait for the port that belongs to an older one ends without starting anything
    restarts: Mutex<u64>,   // CL-322: bumped by every "Start again" REQUEST and by nothing else: a request waiting for the stack lock is replaced only by a newer request (the generation moves with every start)
    without: Mutex<sidecar::WithoutFiles>, // the missing uploaded files that the page showed, and the person's yes to go on without them
    away: Mutex<u64>,       // bumped whenever the window navigates to the API's page: a pending log-tail task for the error page must stop
    blocked: Mutex<Option<String>>, // CL-324: why the one-instance lock could not be had (fail closed: nothing is started, the page says why)
    other_item: Mutex<Option<tauri::menu::MenuItem<tauri::Wry>>>, // CL-402: the "Use another port" menu item, to say that the budget of held ports is used
    hold: hold::Hold,       // CL-333: the engine's listening socket, kept by the shell for as long as it runs the engine: nobody else can bind the port while the window may navigate to it
    proof: Mutex<Option<proof::Secret>>, // CL-321: the secret of the engine THIS app started (None: no engine, or between stop and start)
    has_updater: bool,      // built with the feature `updater` AND its config has an updater section (the public key); else there is no update check
}

/// THE stack lock (TASK-3 item 1): the only way to start, stop or update the sidecar and the jobs. Every road that starts anything takes it with `try_take`
/// and does not start without it; the update holds it for its whole stopped phase. The functions that start or stop take a `&StackToken`.
static STACK: stack::Stack = stack::Stack::new();

/// One line when a start is refused because somebody else holds the stack (nothing is started).
fn refused(app: &AppHandle, who: &str) {
    let holder = STACK.holder().unwrap_or("another start");
    note(&app.state::<State>().data, &format!("update: {who}: a start was refused: the stack is held by {holder}"));
}

/// Where the data folder is: `CHL_APP_DATA` (development and the lab), else the system's app-data folder for this identifier. If the system does not
/// say, there is NO folder (an empty path): the app does not invent one (a temp folder would be refused anyway) and tells the person what it is.
fn data_dir(app: &AppHandle) -> PathBuf {
    if let Some(path) = std::env::var_os("CHL_APP_DATA").filter(|v| !v.is_empty()) {
        return PathBuf::from(path);
    }
    app.path().app_data_dir().unwrap_or_default()
}

/// The claimed data folder (datadir.rs): its descriptor and identity. `None` until a claim succeeded, and again after one is refused. Nothing is
/// written in the data folder except through this, and only while the path still leads to the same folder.
static CLAIM: Mutex<Option<datadir::Claimed>> = Mutex::new(None);

/// Run `f` with the claimed folder, only while `data` still leads (link-free) to the very folder that was claimed. Never call `note` inside `f`.
fn with_claim<T>(data: &Path, f: impl FnOnce(&datadir::Claimed) -> T) -> Option<T> {
    let guard = CLAIM.lock().ok()?;
    let claimed = guard.as_ref()?;
    if !claimed.still_ours(data) {
        return None;
    }
    Some(f(claimed))
}

fn log_file(data: &Path, name: &str) -> Option<std::fs::File> {
    with_claim(data, |claimed| claimed.open_log(name).ok()).flatten()
}

fn note(data: &Path, text: &str) {
    use std::io::Write;
    let seconds = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let line = format!("{seconds} {}\n", logscrub::scrub_line(text)); // CL-439: the ONE place every shell.log line passes: the home folder is `~`, account names out, a long line cut
    eprint!("shell: {line}");
    if let Some(mut file) = log_file(data, "shell.log") {
        let _ = file.write_all(line.as_bytes());
    }
}

/// Point the window at one of OUR pages with a fixed word, and put the end of the sidecar log into it. The log text is evaluated ONLY while the
/// window shows the bundled error page (`location.protocol`, `host` and `pathname` compared by `===`: no method a page could replace), at most ten times, and no more after the app
/// started or stopped the sidecar again (the generation changed).
fn show_problem(app: &AppHandle, word: &str) {
    show_problem_text(app, word, None);
}

/// `text`: shown under the sentence instead of the log tail (the foreign folder's path).
fn show_problem_text(app: &AppHandle, word: &str, text: Option<String>) {
    let state = app.state::<State>();
    note(&state.data, &format!("problem: {word}"));
    let generation = *state.generation.lock().unwrap();
    let away = *state.away.lock().unwrap();
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.eval(&format!("window.location.replace('tauri://localhost/index.html#e={word}')"));
        let tail = match text {
            Some(text) => text,
            None if word == "nodatabase" => sidecar::guide_address(option_env!("CREWHUB_RELEASE_TAG")), // the log names the guides of the other ways to run crewhub
            None => with_claim(&state.data, |claimed| claimed.log_tail("sidecar.log", 2000)).unwrap_or_default(),
        };
        if !tail.is_empty() {
            if let Ok(text) = serde_json::to_string(&tail) {
                let app = app.clone();
                let window = window.clone();
                std::thread::spawn(move || {
                    for _ in 0..10 {
                        std::thread::sleep(Duration::from_millis(300));
                        let state = app.state::<State>();
                        if *state.generation.lock().unwrap() != generation || *state.away.lock().unwrap() != away {
                            return; // restarted, or the window went to the API's page: this problem is history
                        }
                        let _ = window.eval(&format!(
                            "if (location.protocol === 'tauri:' && location.host === 'localhost' && location.pathname === '/index.html') {{ var l=document.getElementById('log'); if(l){{l.textContent={text}; l.hidden=false;}} }}"
                        ));
                    }
                });
            }
        }
    }
}

/// How long the shell waits for the supervisor to stop its jobs before it kills it. The supervisor's own worst case is STOP_WORST_S = 12 s in
/// `sidecar/supervisor.py` (5 s grace, SIGKILL, 2 s more, capped at 10 s for the loop, 1 s for a `ps` probe in flight): this must stay LONGER than that.
const STOP_SUPERVISOR_S: u64 = 15;

/// Stop the jobs and the sidecar, under the stack lock.
fn stop_child_locked(app: &AppHandle, token: &stack::StackToken) {
    stop_children(app, Some(token));
}

/// CL-435: a termination signal (TERM, which macOS sends at logout and shutdown; HUP; INT) takes the SAME road as Quit. The handler does the two things that are safe inside a signal
/// handler and nothing else (atomics and `_exit`: no lock, no allocation, no log line). `SIGNALLED` is a REQUEST that stays pending until the exit road is actually entered
/// (`stop_child_at_exit` clears it): a thread of the app (`watch_signals`) asks for the Quit road (`app.exit(0)`: `RunEvent::ExitRequested`, which an update's stack still refuses) and asks AGAIN
/// every `SIGNAL_RETRY` while the request is pending, so a quit refused during an update goes through when the update ends or fails; once the road is entered it stops asking.
/// A signal ends the process at once (`_exit`) only when `QUIESCENT` is set: the copier, the helper, the jobs and the engine are stopped AND reaped and only the release of the instance lock is
/// left, so a reopened app can never run beside something this one still runs. Before that a second signal changes nothing: the road goes on with its own bounds (the helper 1 s, the jobs
/// `STOP_SUPERVISOR_S`, the engine `STOP_SERVER_S`, then SIGKILL).
static EXITING: AtomicBool = AtomicBool::new(false);
static QUIESCENT: AtomicBool = AtomicBool::new(false);
static SIGNALLED: AtomicBool = AtomicBool::new(false);
const SIGNAL_RETRY: Duration = Duration::from_secs(5);
const HELPER_REAP_WAIT: Duration = Duration::from_secs(2); // how long the exit road waits for the killed helper to be reaped before it arms the abrupt end

/// What a signal does, as a pure decision (the handler and the unit test use it): `true` = end the process at once.
fn signal_ends_now(quiescent: bool) -> bool {
    quiescent
}

/// Whether the watcher asks for the Quit road now: a request is pending, the exit road has not been entered, and it has not asked within `SIGNAL_RETRY` (pure, a unit test).
fn should_ask_again(pending: bool, exiting: bool, since_last_ask: Option<Duration>) -> bool {
    pending && !exiting && since_last_ask.map_or(true, |since| since >= SIGNAL_RETRY)
}

extern "C" fn on_signal(signal: libc::c_int) {
    if signal_ends_now(QUIESCENT.load(Ordering::SeqCst)) {
        unsafe { libc::_exit(128 + signal) };
    }
    SIGNALLED.store(true, Ordering::SeqCst);
}

fn install_signal_handlers() {
    for signal in [libc::SIGTERM, libc::SIGHUP, libc::SIGINT] {
        unsafe {
            let mut action: libc::sigaction = std::mem::zeroed();
            action.sa_sigaction = on_signal as extern "C" fn(libc::c_int) as libc::sighandler_t;
            action.sa_flags = libc::SA_RESTART;
            libc::sigemptyset(&mut action.sa_mask);
            libc::sigaction(signal, &action, std::ptr::null_mut());
        }
    }
}

/// Runs on a thread of the app once its state exists: a signal that arrived (also one that came while the app was still starting) becomes the Quit request, kept and asked again
/// until the exit road is entered.
fn watch_signals(app: AppHandle) {
    let mut asked: Option<Instant> = None;
    loop {
        std::thread::sleep(Duration::from_millis(200));
        if !should_ask_again(SIGNALLED.load(Ordering::SeqCst), EXITING.load(Ordering::SeqCst), asked.map(|at| at.elapsed())) {
            continue;
        }
        if asked.is_none() {
            note(&app.state::<State>().data, "a termination signal arrived: the app takes the Quit road");
        }
        asked = Some(Instant::now());
        quit(&app);
    }
}

/// The app is ending (`RunEvent::Exit`): what runs is stopped whoever holds the lock (the process goes; nothing can start after it).
fn stop_child_at_exit(app: &AppHandle) {
    EXITING.store(true, Ordering::SeqCst); // CL-435: the exit road is entered: the request is done, the watcher stops asking
    SIGNALLED.store(false, Ordering::SeqCst);
    // TASK-4 step A2 item 3: FIRST the stack is closed (nothing is handed out any more, and a holder inside a helper starts nothing after it), then the
    // helper that runs right now is ended by its pid (helpers have no parent watch), then what runs is stopped
    STACK.close();
    note(&app.state::<State>().data, "the app ends: the stack is closed (nothing starts after this)");
    if let Some(pid) = sidecar::stop_helper_at_exit() {
        note(&app.state::<State>().data, &format!("the app ends: the helper (pid {pid}) was ended"));
    }
    // closed now: nothing can take the lock any more, so the exit road stops what runs without it, and says only what is true (TASK-4 step A3-7, N2)
    match STACK.holder() {
        Some(holder) => note(&app.state::<State>().data, &format!("the app ends while {holder} holds the stack: what runs is stopped")),
        None => note(&app.state::<State>().data, "the app ends: what runs is stopped"),
    }
    stop_children(app, None);
    // CL-435 (the outside review): `stop_helper_at_exit` killed the helper without waiting; its owner reaps it and clears the slot. Wait (bounded) for that before anything is armed; past the bound the abrupt end is
    // armed anyway, with ONE fixed line
    if !sidecar::poll_until(HELPER_REAP_WAIT, Duration::from_millis(20), sidecar::helper_gone, std::thread::sleep) {
        note(&app.state::<State>().data, "the app ends: the helper was not reaped within 2 s: a second signal may end the process anyway");
    }
    // CL-435: everything is stopped and reaped (the copier before this call, the helper, the jobs and the engine here): from now on a signal may end the process at once, and the lock is the last thing let go
    QUIESCENT.store(true, Ordering::SeqCst);
    // CL-324: the lock and the FIFO are let go only now, AFTER the supervisor and the sidecar stopped (the updater's new process starts after this callback and must not run beside them)
    instance::release();
}

/// `token` None: the exit road only (stop_child_at_exit), the one named exception of the stack lock.
fn stop_children(app: &AppHandle, token: Option<&stack::StackToken>) {
    let state = app.state::<State>();
    *state.generation.lock().unwrap() += 1;
    *state.boots.lock().unwrap() += 1; // a pending wait for the port is history
    *state.proof.lock().unwrap() = None; // the stopped engine's proof is history: nothing may be navigated to on its say
    // the supervisor first: it stops its jobs (SIGTERM to each group, 5 s, SIGKILL) and then leaves; it gets STOP_SUPERVISOR_S
    let jobs = state.jobs.lock().unwrap().take();
    if let Some(mut supervisor) = jobs {
        match token {
            Some(token) => sidecar::stop_for(&mut supervisor, STOP_SUPERVISOR_S, token),
            None => sidecar::stop_at_exit(&mut supervisor, STOP_SUPERVISOR_S),
        }
        note(&state.data, "the background jobs were stopped");
    }
    let taken = state.child.lock().unwrap().take();
    if let Some(mut child) = taken {
        match token {
            Some(token) => sidecar::stop(&mut child, token),
            None => sidecar::stop_at_exit(&mut child, sidecar::STOP_SERVER_S),
        }
        note(&state.data, "sidecar stopped");
    }
    // CL-439: the engine's and the supervisor's log pipes are closed now: their threads write the last lines (a partial last line, scrubbed) before anything goes on, bounded
    sidecar::join_log_pipes(Duration::from_secs(2));
}

/// CL-324 / CL-359: ONE app per data folder (`instance.rs`): a LOCK in the folder decides who runs; the first instance also reads `<data>/instance.fifo` and shows its window when a second launch writes `show` to it.
/// Called from `setup` BEFORE the window is made, so a second launch makes no window and no WebKit: it asks the first to show its window and ends. LOCK FIRST, MARKER AFTER: the folder is only OPENED here (link-free,
/// ours, 0700: `datadir::open_folder`), the lock is taken relative to that descriptor, and only the holder writes the marker (`datadir::claim_in`): no second launch ever claims or adopts. A folder that cannot be
/// opened gets no lock here and `boot_locked` says why on the page, as before. FAIL CLOSED: a lock that cannot be had (a link or foreign lock file, no flock) is kept in `State.blocked` and `boot_locked` shows ONE
/// sentence and starts nothing; it never falls back to a shared temp folder. A problem with the FIFO never stops the app: it is said and the app runs without "show".
fn single_instance(app: &AppHandle, data: &Path) {
    let Ok(dir) = datadir::open_folder(data) else {
        return;
    };
    match instance::acquire(&dir) {
        Ok(instance::Instance::First(fifo)) => {
            // the marker, UNDER the lock (boot_locked claims again and says why if this fails)
            if let Ok(claimed) = datadir::claim_in(dir) {
                *CLAIM.lock().unwrap() = Some(claimed);
            }
            for why in &fifo.notes {
                note(data, why);
            }
            if let Some(reader) = fifo.reader {
                let handle = app.clone();
                let folder = data.to_path_buf();
                std::thread::spawn(move || instance::serve(reader, move || show_window(&handle), move |text| note(&folder, text)));
            } else {
                note(data, "single instance: a second launch cannot ask this one to show its window");
            }
        }
        Ok(instance::Instance::Second) => {
            match instance::ask_to_show(&dir) {
                Ok(()) => eprintln!("shell: another instance runs on this data folder: it was asked to show its window; this one ends"),
                Err(why) => eprintln!("shell: another instance runs on this data folder; it could not be asked ({why}); this one ends"),
            }
            std::process::exit(0); // the lock says one runs: never a second window
        }
        Err(why) => {
            eprintln!("shell: no instance lock: {why}");
            *app.state::<State>().blocked.lock().unwrap() = Some(why);
        }
    }
}

/// The first start: take the stack lock (nobody else can hold it yet) and boot.
/// The lab's stub program word for the trust step (CL-401): only the lab build can name one. A release has no such knob and always answers None.
#[cfg(feature = "lab")]
fn lab_trust_program() -> Option<String> {
    labknobs::trust_program()
}
#[cfg(not(feature = "lab"))]
fn lab_trust_program() -> Option<String> {
    None
}
/// CL-248 Q2: the lab's stub release for "Install Claude Code": the four `--claude-release-*` arguments, or none. A release has no such knob and always answers empty.
#[cfg(feature = "lab")]
fn lab_claude_release() -> Result<Vec<String>, String> {
    labknobs::claude_release()
}
#[cfg(not(feature = "lab"))]
fn lab_claude_release() -> Result<Vec<String>, String> {
    Ok(Vec::new())
}

fn boot(app: &AppHandle) {
    match STACK.try_take("start") {
        Some(token) => boot_locked(app, &token),
        None => refused(app, "the start"),
    }
}

/// Without the feature `updater` a pending update note or a copy's work folder is LEFT ALONE at start (TASK-4 section 6 point 4): no note is read, no copy is
/// resumed (the `copy-data` mode ships in the sidecar; the app without updates never calls it). One line says what was found.
#[cfg(not(feature = "updater"))]
fn leave_update_leftovers(data: &Path) {
    let note_found = data.join("update-pending.json").exists();
    let work_found = data.join("backup").join(".work").exists();
    if note_found || work_found {
        note(data, &format!("this build has no updater: {} left alone", match (note_found, work_found) {
            (true, true) => "update-pending.json and backup/.work are",
            (true, false) => "update-pending.json is",
            _ => "backup/.work is",
        }));
    }
}

/// (Re)start under the stack lock: claim, settle a pending note, check the port, start the sidecar, wait for health from a thread, then show the web app.
fn boot_locked(app: &AppHandle, token: &stack::StackToken) {
    let state = app.state::<State>();
    if state.data.as_os_str().is_empty() {
        eprintln!("shell: the system did not say where the app's data folder is");
        show_problem_text(app, "nodata", Some(String::new()));
        return;
    }
    // CL-324: EVERY boot (the first one and every Start again) holds the instance lock BEFORE the folder is claimed. A process that does not hold it yet (the folder was refused at the first start,
    // and the owner has fixed it since) takes it now, by the same road and with the same fail-closed rules as at start: a second copy that holds it meanwhile makes this one end; a lock that cannot
    // be had shows `nolock`; a folder that still cannot be opened shows the foreign-folder page. Nothing is claimed or adopted without the lock.
    if !instance::held() {
        *state.blocked.lock().unwrap() = None; // a lock that could not be had is tried again at every boot (the owner may have fixed what it said)
        single_instance(app, &state.data);
    }
    let blocked = state.blocked.lock().unwrap().clone();
    if let Some(why) = blocked {
        show_problem_text(app, "nolock", Some(why)); // fail closed: no lock, no claim, no start
        return;
    }
    if !instance::held() {
        show_problem_text(app, "foreign", Some(state.data.display().to_string())); // the folder could not be opened for the lock: it is refused, as the claim would say
        return;
    }
    // every (re)start claims the folder again: a folder swapped for another meanwhile is judged afresh, never trusted from before
    match datadir::claim(&state.data) {
        Ok(claimed) => {
            *CLAIM.lock().unwrap() = Some(claimed);
            note(&state.data, &format!("shell pid {}", std::process::id()));
            if !state.has_updater {
                note(&state.data, "update: this build has no update key: updates are off");
            }
            // a pending note and a cut-off copy are the updater's business (feature `updater`); without it they are left alone (TASK-4 section 6 point 4)
            #[cfg(feature = "updater")]
            if !updateflow::before_start(app) {
                return;
            }
            #[cfg(not(feature = "updater"))]
            leave_update_leftovers(&state.data);
        }
        Err(why) => {
            *CLAIM.lock().unwrap() = None;
            // a folder that is not ours: nothing is written there, no sidecar is started; the page says so and names the folder
            eprintln!("shell: the data folder {} was refused: {why}", state.data.display());
            show_problem_text(app, "foreign", Some(state.data.display().to_string()));
            return;
        }
    }
    start_on_port(app, token);
}

/// The port, the loading page, and the start; a taken port is waited for on a thread, which takes the lock AGAIN before it starts anything.
fn start_on_port(app: &AppHandle, token: &stack::StackToken) {
    let state = app.state::<State>();
    let port = settings::read_port(&state.data);
    *state.port.lock().unwrap() = port;
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.eval("window.location.replace('tauri://localhost/index.html')");
    }
    // TASK-4 step A2 item 1: the shell BINDS the port and keeps the listener until the sidecar holds it (no gap in which another process could take it)
    // CL-333: the port the shell kept from the last start is reused (a duplicate of the same socket: the port was never free). A port is never released while the app runs: another port keeps the old one too, until quit
    let listener = match state.hold.take(port) {
        Some(kept) => Ok(kept),
        None => sidecar::bind_listener(port),
    };
    if let Ok(listener) = listener {
        start_sidecar(app, listener, token);
        return;
    }
    // The port is taken. Wait for it a short, bounded time OFF the main thread (the window keeps the loading page it was just given), each probe a REAL bind
    // whose listener is kept; only a port that stays taken gets the problem page. A restart or a quit meanwhile (the ticket changed) ends this wait.
    let ticket = {
        let mut boots = state.boots.lock().unwrap();
        *boots += 1;
        *boots
    };
    let app = app.clone();
    std::thread::spawn(move || {
        let listener = sidecar::wait_for(PORT_WAIT, PORT_STEP, || sidecar::bind_listener(port).ok(), std::thread::sleep);
        if *app.state::<State>().boots.lock().unwrap() != ticket {
            return;
        }
        // the wait was outside the lock: the start itself needs it again, and does not happen without it (TASK-3 item 1)
        let Some(token) = STACK.try_take("port wait") else {
            refused(&app, "the wait for the port");
            return;
        };
        if *app.state::<State>().boots.lock().unwrap() != ticket {
            return;
        }
        match listener {
            Some(listener) => {
                note(&app.state::<State>().data, "the port was free again after a short wait: starting");
                start_sidecar(&app, listener, &token);
            }
            None => show_problem(&app, "port"),
        }
    });
}

/// CL-248 step 2 (S2b): how long the copy before an update may take (a large uploads folder). The deadline is the SHELL's: `run_mode` ends the copier with SIGTERM at it (the
/// copier stops clean, exit 7, nothing left) and SIGKILL after the grace. It is read here and nowhere else.
const START_COPY_DEADLINE: Duration = Duration::from_secs(15 * 60);

/// The window shows a PROGRESS sentence (not a problem): the page's word, `#e=<word>`, in a page that is not titled "problem".
fn show_progress(app: &AppHandle, word: &str) {
    note(&app.state::<State>().data, &format!("progress: {word}"));
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.eval(&format!("window.location.replace('tauri://localhost/index.html#e={word}')"));
    }
}

/// CL-248 step 2 (S2b): BEFORE the engine can migrate older data, the app makes its own checked copy. `copy-data --if-migrating` decides by itself (a migration is pending: copy;
/// the data is at this program's schema, or there is no database yet: nothing; newer: refuse) and runs as a short helper under the stack lock, like `check-schema`, with `--parent-pid`
/// so it also stops when this app is killed. It runs BEFORE `check-schema` on purpose: `check-schema` opens SQLite read-only and can leave `-wal`/`-shm` beside a closed database,
/// which the copier reads as "somebody has it open, the header may be stale: copy", so after it a copy would be made at EVERY start. The copier's header read covers the newer-data
/// refusal too (exit 3), so `check-schema` after it still guards the rest. Fail closed: the engine starts ONLY when this returns true; every other answer shows a page and leaves
/// the data exactly as it was (nothing migrates without a verified copy). No "start without a copy" exists.
fn start_copy(app: &AppHandle, binary: &Path, token: &stack::StackToken) -> bool {
    let state = app.state::<State>();
    let data = state.data.clone();
    let log = |line: &str| note(&data, line);
    let Some(err) = log_file(&data, "sidecar.log") else {
        show_problem_text(app, "foreign", Some(data.display().to_string()));
        return false;
    };
    show_progress(app, "copying");
    let args = sidecar::start_copy_args(std::process::id(), state.without.lock().unwrap().start());
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let answer = sidecar::run_mode(binary, &args, &data, err, START_COPY_DEADLINE, &log, token);
    let Some((code, said)) = answer else {
        note(&data, "copy-data could not be started (or the app is exiting): the engine was not started");
        show_problem(app, "nocopy");
        return false;
    };
    match sidecar::judge_copy(code, &said) {
        sidecar::Copied::Go(what) => {
            note(&data, &format!("copy-data: {what}"));
            true
        }
        sidecar::Copied::Newer => {
            note(&data, "copy-data: the data is newer than this program (exit 3): no copy, the engine was not started");
            show_problem(app, "newerdata");
            false
        }
        sidecar::Copied::NoRoom(bytes) => {
            note(&data, &format!("copy-data: not enough free space (need {bytes} bytes): no copy was kept, the engine was not started"));
            show_problem_text(app, "nospace", Some(sidecar::space_text(bytes)));
            false
        }
        sidecar::Copied::FilesGone(missing, known) => {
            note(&data, &format!("copy-data: {missing} of the {known} uploaded files are not there: no copy was kept, the engine was not started"));
            state.without.lock().unwrap().show(missing);
            show_problem_text(app, "nofiles", Some(sidecar::files_text(missing, known, &data)));
            false
        }
        sidecar::Copied::NoDatabase => {
            note(&data, "copy-data: there is data and no database: the engine was not started");
            show_problem(app, "nodatabase");
            false
        }
        sidecar::Copied::Failed => {
            note(&data, &format!("copy-data exit {code}: no copy was kept, the engine was not started (the sidecar log says why)"));
            show_problem(app, "nocopy");
            false
        }
    }
}

/// Deadlines of the helpers that run under the stack lock (TASK-4 step A2 item 2): no helper can hold it for good.
const CHECK_SCHEMA_DEADLINE: Duration = Duration::from_secs(60);
const SETUP_CODE_DEADLINE: Duration = Duration::from_secs(30);
const INSTALL_COMMAND_DEADLINE: Duration = Duration::from_secs(60);
const PROVISION_DEADLINE: Duration = Duration::from_secs(120);

/// The rest of a (re)start once the shell holds the port's LISTENER, under the stack lock: find the program, check the schema (the listener is kept through
/// it, so nothing else can take the port meanwhile), start the sidecar with the listener as its descriptor 3, watch it. The shell keeps a copy for as long as it
/// runs the engine (CL-333, `hold.rs`): an early return, the engine's death, a restart and a change of port leave every port held.
fn start_sidecar(app: &AppHandle, listener: std::net::TcpListener, token: &stack::StackToken) {
    let state = app.state::<State>();
    let Ok(port) = listener.local_addr().map(|a| a.port()) else {
        show_problem(app, "port");
        return;
    };
    // CL-333: the shell KEEPS a copy of the listening socket from here on, whatever happens next (an early return below, the engine's death, a restart): the port is
    // never free while the window may navigate to it, nor any port it held earlier: they all stay until the app ends (`hold.rs`, outside review round 1 of PR 748).
    match listener.try_clone() {
        Ok(copy) => {
            // the budget lives in `Hold::keep` (CL-402): a port that is new beyond `hold::MAX_HELD` is refused there, and nothing is started on it
            if !state.hold.keep(copy) {
                note(&state.data, &format!("not started: {} ports are held already (quit Crewhub and open it again)", hold::MAX_HELD));
                show_problem(app, "portbudget");
                return;
            }
            port_budget_item(app);
        }
        Err(_) => {
            note(&state.data, "the listening socket could not be kept: not started");
            show_problem(app, "port");
            return;
        }
    }
    let data = state.data.clone();
    let log = |line: &str| note(&data, line);
    let resources = app.path().resource_dir().ok();
    let Some(binary) = sidecar::binary(resources) else {
        show_problem(app, "nobinary");
        return;
    };
    // CL-248 step 2: the app's own checked copy BEFORE anything can migrate older data (see `start_copy`): no copy, no engine
    if !start_copy(app, &binary, token) {
        return;
    }
    let Some(out) = log_file(&state.data, "sidecar.log") else {
        show_problem_text(app, "foreign", Some(state.data.display().to_string()));
        return;
    };
    // U7 (S9c-DECIDED step 13): the data may not be newer than this program. `check-schema` reads only; exit 3 is the page word `newerdata` and NO sidecar
    // (the schema override is never set by the shell), any other failure is `died`.
    let Some(err) = log_file(&state.data, "sidecar.log") else {
        show_problem_text(app, "foreign", Some(state.data.display().to_string()));
        return;
    };
    match sidecar::run_mode(&binary, &["check-schema"], &state.data, err, CHECK_SCHEMA_DEADLINE, &log, token) {
        Some((0, said)) => note(&state.data, &format!("{} (check-schema exit 0)", said.lines().next().unwrap_or("schema: ok"))),
        Some((sidecar::NO_ANSWER, _)) => {
            show_problem(app, "helperstuck");
            return;
        }
        Some((3, said)) => {
            note(&state.data, &format!("{} (check-schema exit 3)", said.lines().next().unwrap_or("schema: NEWER")));
            show_problem(app, "newerdata");
            return;
        }
        Some((code, _)) => {
            note(&state.data, &format!("check-schema exit {code}: the data could not be read (the sidecar log says why)"));
            show_problem(app, "died");
            return;
        }
        None => {
            note(&state.data, "check-schema could not be started");
            show_problem(app, "died");
            return;
        }
    }
    let owner = settings::read_owner(&state.data);
    // the spawn AND its publication into State.child in ONE lifecycle section (TASK-4 step A3-1, A3-4): the line is written inside it too, so no
    // "sidecar pid" can follow "the app ends"
    let Ok(secret) = proof::Secret::generate() else {
        note(&state.data, "no random bytes for the engine's secret: not started");
        show_problem(app, "died");
        return;
    };
    let mut publish = |child: std::process::Child| {
        note(&state.data, &format!("sidecar pid {} on port {port} (the shell's listener handed over as its descriptor 3, the engine's secret as 4)", child.id()));
        *state.proof.lock().unwrap() = Some(secret.clone());
        *state.child.lock().unwrap() = Some(child);
        None
    };
    let trust_program = lab_trust_program();
    let lab_claude = match lab_claude_release() {
        Ok(args) => args,
        Err(why) => {
            note(&state.data, &format!("sidecar not started: {why}"));
            show_problem(app, "died");
            return;
        }
    };
    let spawned = sidecar::spawn(&binary, &state.data, &owner, state.has_updater, trust_program.as_deref(), &lab_claude, &listener, &secret, out, &mut publish, token);
    drop(listener); // Ok and Err alike: this local copy is done; the child has its own duplicate and the shell's KEPT copy (state.hold) keeps the port (CL-333)
    match spawned {
        Ok(_) => {}
        Err(error) => {
            note(&state.data, &format!("sidecar did not start: {error}"));
            show_problem(app, "died");
            return;
        }
    }
    let generation = {
        let mut g = state.generation.lock().unwrap();
        *g += 1;
        *g
    };
    let app = app.clone();
    std::thread::spawn(move || watch(app, port, generation, binary));
}

/// CL-321: does the program on `port` prove, with a fresh challenge, that it is the engine THIS app started? Two tries (the engine may have answered health a
/// moment before its proof route is ready is not possible, but a busy machine may time out once). One fixed word in the log, never a value. The lab can point
/// the check at another port (a lab knob, feature `lab`, labknobs.rs) to put a fake program in front of it.
fn engine_proven(app: &AppHandle, port: u16) -> bool {
    let state = app.state::<State>();
    let secret = state.proof.lock().unwrap().clone();
    #[cfg(feature = "lab")]
    let asked = labknobs::proof_port().unwrap_or(port);
    #[cfg(not(feature = "lab"))]
    let asked = port;
    let current = *state.port.lock().unwrap();
    let say = |line: &str| note(&state.data, line);
    check_engine(&state.hold, port, current, asked, secret.as_ref(), &proof::verify_engine, &|d| std::thread::sleep(d), &say)
}

/// The decision of `engine_proven`, with everything it touches passed in (so a test can read it without a window): `port` is the port the window would go to, `current` the
/// engine's CURRENT port (`State.port`), `asked` the port the proof is sent to (the same, but for the lab's knob). CL-333: an answer on a port that is not the current one, or
/// that this app does not HOLD, is never trusted, proof or not (`hold.rs`; old ports stay held until quit but are no longer the engine's): nothing is even asked then
/// (`verify` is not called).
fn check_engine(
    hold: &hold::Hold,
    port: u16,
    current: u16,
    asked: u16,
    secret: Option<&proof::Secret>,
    verify: &dyn Fn(u16, &proof::Secret) -> Result<(), &'static str>,
    pause: &dyn Fn(Duration),
    say: &dyn Fn(&str),
) -> bool {
    if port != current {
        say("engine proof: not the engine's current port: nothing is opened");
        return false;
    }
    if !hold.holds(port) {
        say("engine proof: this app does not hold the port: nothing is opened");
        return false;
    }
    let Some(secret) = secret else {
        say("engine proof: there is no engine of ours to ask");
        return false;
    };
    say("engine proof: checking");
    let mut last = "no answer";
    for attempt in 0..2 {
        match verify(asked, secret) {
            Ok(()) => {
                say("engine proof: ok");
                return true;
            }
            Err(reason) => last = reason,
        }
        if attempt == 0 {
            pause(Duration::from_millis(300));
        }
    }
    say(&format!("engine proof: {last}: nothing is opened"));
    false
}

fn watch(app: AppHandle, port: u16, generation: u64, binary: PathBuf) {
    let started = Instant::now();
    let current = |app: &AppHandle| *app.state::<State>().generation.lock().unwrap() == generation;
    let exited = |app: &AppHandle| {
        let state = app.state::<State>();
        let mut guard = state.child.lock().unwrap();
        match guard.as_mut() {
            Some(child) => matches!(child.try_wait(), Ok(Some(_))),
            None => true,
        }
    };
    let ended_word = |app: &AppHandle| {
        let state = app.state::<State>();
        let mut guard = state.child.lock().unwrap();
        sidecar::ended_word(guard.as_mut().and_then(|child| child.try_wait().ok().flatten()).and_then(|status| status.code()))
    };
    // TASK-4 step A2 item 2: the child's exit is checked FIRST in every turn (not only while unhealthy): an answer on the port from anything but our
    // living child is never trusted
    loop {
        if !current(&app) {
            return;
        }
        if exited(&app) {
            show_problem_for(&app, generation, ended_word(&app));
            return;
        }
        if sidecar::healthy(port) {
            break;
        }
        if started.elapsed() > HEALTH_WAIT {
            show_problem_for(&app, generation, "timeout");
            until_it_ends(&app, generation); // CL-433: the page says timeout, the engine may still die: it is noticed and reaped
            return;
        }
        std::thread::sleep(Duration::from_millis(250));
    }
    // A3-5: the generation check right after health, RESTORED (a watcher of an older start does nothing more)
    if !current(&app) {
        return;
    }
    let state = app.state::<State>();
    note(&state.data, &format!("health ok after {} ms", started.elapsed().as_millis()));
    // CL-321: an answer on the port is not enough: the engine must prove, with a fresh challenge, that it is the one this app started; else nothing
    // is opened and no setup code is asked for
    let proven = engine_proven(&app, port);
    if !current(&app) {
        return; // a restart came during the (blocking) check: this result belongs to an older start and shows nothing
    }
    if !proven {
        show_problem_for(&app, generation, "noproof");
        until_it_ends(&app, generation); // CL-433: ... and it is still watched: an engine that dies now is reaped at once and the page says died
        return;
    }
    #[cfg(feature = "updater")]
    updateflow::after_health(&app);
    if let Some(window) = app.get_webview_window("main") {
        // First run (no account yet): the setup code travels sidecar stdout -> this process -> the address FRAGMENT of /setup, which no server ever
        // receives and the page removes at once. It is never logged here (the address is logged without its fragment below).
        let target = if !exited(&app) && sidecar::setup_open(port) {
            // `setup-code` writes a setup token into the database: a part of the started stack like the others, so it WAITS for the stack lock, at most
            // SETUP_WAIT (TASK-4 section 6 point 1: a person at first run must get a code), and gives up with one line only when the bound passes
            #[cfg(feature = "lab")]
            lab_hold_before_setup();
            let token = STACK.take_unless("setup code", "update", SETUP_WAIT, Duration::from_millis(50));
            if token.is_none() {
                note(&state.data, &format!("setup is open: the setup code waited {} s for the stack lock (held by {}) and was not issued", SETUP_WAIT.as_secs(), STACK.holder().unwrap_or("another start")));
            }
            let data = state.data.clone();
            let log = |line: &str| note(&data, line);
            // the child must still be alive right before the code is asked for (and again before the window goes to it, below)
            let token = token.filter(|_| !exited(&app));
            // A3-5: an older start's watcher that got the lock after a restart issues no code
            if token.is_some() && !current(&app) {
                return;
            }
            match token.and_then(|token| log_file(&state.data, "sidecar.log").and_then(|err| sidecar::setup_code(&binary, &state.data, err, SETUP_CODE_DEADLINE, &log, &token))) {
                Some(code) => {
                    note(&state.data, "setup is open: the code is handed to the page");
                    format!("http://127.0.0.1:{port}/setup#code={code}&id={}", settings::read_owner(&state.data))
                }
                None => {
                    note(&state.data, "setup is open: no code could be issued");
                    format!("http://127.0.0.1:{port}/setup")
                }
            }
        } else {
            format!("http://127.0.0.1:{port}/")
        };
        // CL-322 (A3-5): the check of the generation and the navigation are ONE step: they happen under the stack lock, and a restart bumps the generation (in `stop_children`) only
        // while it holds that lock, so a watcher that holds it here is either current for its whole step or gets no lock for an old generation (`take_for_generation` gives up then)
        let Some(_navigation) = take_for_watcher(&app, "the window", generation) else {
            return; // its generation is over (a restart or a stop): nothing is shown over the new start
        };
        let proven = engine_proven(&app, port);
        if !current(&app) {
            return; // cannot change under the lock; kept as a belt
        }
        if !proven {
            drop(target); // the code, if one was asked for, goes nowhere
            show_problem(&app, "noproof");
            drop(_navigation); // the stack lock is let go before the long wait below (a restart or a stop needs it)
            until_it_ends(&app, generation); // CL-433
            return;
        }
        if exited(&app) {
            // a child that is gone means no code and no navigation: the problem page (TASK-4 step A2 item 2)
            drop(target);
            show_problem(&app, "died");
            return;
        }
        if let Ok(literal) = serde_json::to_string(&target) {
            let _ = window.eval(&format!("window.location.replace({literal})"));
        }
        drop(target);
        // NOT window.url(): wry unwraps WKWebView.URL, which is nil while a page is loading, and panics the main thread. The address is logged
        // by on_navigation (without its fragment, which may hold the code).
    }
    {
        let (app, binary) = (app.clone(), binary.clone());
        std::thread::spawn(move || provisioning(app, binary, generation));
    }
    // the lab's provisioning hold must be in place BEFORE the supervisor asks for the lock, or the case proves nothing (labknobs, feature `lab` only)
    #[cfg(feature = "lab")]
    lab_wait_for_provision_hold();
    {
        let (app, binary) = (app.clone(), binary.clone());
        std::thread::spawn(move || supervising(app, binary, generation));
    }
    // the sidecar must stay up: if it ends by itself, say so (a supervisor with restarts is a later slice)
    until_it_ends(&app, generation);
}

/// What the watcher does in one turn of waiting for its engine to end (pure, so the order is a unit test): an old generation (a restart or a stop made it old) does nothing more, a
/// child that has ended is the `died` page, else it waits.
#[derive(Debug, PartialEq, Eq)]
enum Turn {
    Stop,
    Died,
    Wait,
}

fn next_turn(current: bool, exited: bool) -> Turn {
    if !current {
        Turn::Stop
    } else if exited {
        Turn::Died
    } else {
        Turn::Wait
    }
}

/// CL-433: the watcher keeps watching its engine for as long as its generation is current, AFTER any problem page too (`noproof`, `timeout`): the child's exit is checked once a second
/// with `try_wait`, which reaps it (no zombie is left until someone chooses "Start again"), and the `died` page is shown (`problem: died` in shell.log). The port stays held by the shell
/// (CL-333) all the while. The generation is checked first, so a restart or a stop that took the child ends this watcher without a page over the new start.
fn until_it_ends(app: &AppHandle, generation: u64) {
    loop {
        let current = *app.state::<State>().generation.lock().unwrap() == generation;
        let exited = {
            let state = app.state::<State>();
            let mut guard = state.child.lock().unwrap();
            match guard.as_mut() {
                Some(child) => matches!(child.try_wait(), Ok(Some(_))),
                None => true,
            }
        };
        match next_turn(current, exited) {
            Turn::Stop => return,
            Turn::Died => {
                show_problem_for(app, generation, "died");
                return;
            }
            Turn::Wait => std::thread::sleep(Duration::from_secs(1)),
        }
    }
}

/// How long a part of one started stack waits per round for another part (provisioning, the supervisor), and how long the setup code waits at all.
const PART_WAIT: Duration = Duration::from_secs(30);
const SETUP_WAIT: Duration = Duration::from_secs(30);

/// CL-357: the WATCHER of a start takes the stack lock for its generation like `take_for_generation`, but it does NOT give up while the update holds the lock: the old stack that an update
/// recovery boots again under the update's token has a NEW watcher of a current generation, which must wait for the token to be let go and then show its window (giving up there lost that
/// watcher for good). It ends only when its generation is over (a restart or a stop made it old: the update's own stop does) or the app exits.
fn take_for_watcher(app: &AppHandle, what: &'static str, generation: u64) -> Option<stack::StackToken<'static>> {
    let data = app.state::<State>().data.clone();
    let current = || *app.state::<State>().generation.lock().unwrap() == generation;
    let mut said = || {
        note(&data, &format!("{what}: waited {} s for the stack lock (held by {}): trying again", PART_WAIT.as_secs(), STACK.holder().unwrap_or("another start")));
    };
    STACK.take_for(what, "", PART_WAIT, Duration::from_millis(50), &current, &mut said)
}

/// CL-357 (A3-5): a problem page for a watcher's own generation, the check and the page ONE step under the stack lock (a restart makes the generation old only while it holds that lock): an old
/// watcher that finds its child gone, its health late or its proof refused after a restart shows nothing over the new start. NOT for a call that already holds the lock (the navigation).
fn show_problem_for(app: &AppHandle, generation: u64, word: &str) {
    let Some(_token) = take_for_watcher(app, "the problem page", generation) else {
        return;
    };
    show_problem(app, word);
}

/// A part of one started stack (provisioning's helpers, the supervisor) takes the stack lock FOR ITS GENERATION (stack::take_for, TASK-4 section 6 point 2):
/// a round that runs out while another part holds the lock is said once and tried again (it never gives up for good, which left the jobs unstarted); it
/// gives up when the update holds the lock (one line) or when its generation is over (a restart: an old thread starts nothing, silently).
fn take_for_generation(app: &AppHandle, what: &'static str, generation: u64) -> Option<stack::StackToken<'static>> {
    let data = app.state::<State>().data.clone();
    let current = || *app.state::<State>().generation.lock().unwrap() == generation;
    let mut said = || {
        note(&data, &format!("{what}: waited {} s for the stack lock (held by {}): trying again", PART_WAIT.as_secs(), STACK.holder().unwrap_or("another start")));
    };
    let token = STACK.take_for(what, "update", PART_WAIT, Duration::from_millis(50), &current, &mut said);
    if token.is_none() && STACK.holder() == Some("update") {
        refused(app, what);
    }
    token
}

/// The command and the keys, once the API is up: `install-command` once, then `provision` every 5 s until it is complete (exit 0) or needs a person
/// (exit 4); exit 5 means it waits for the owner's account or for the lead to be named in the web. The modes print fixed words and file names only.
fn provisioning(app: AppHandle, binary: PathBuf, generation: u64) {
    let (data, port_owner) = {
        let state = app.state::<State>();
        (state.data.clone(), settings::read_owner(&state.data))
    };
    let current = |app: &AppHandle| *app.state::<State>().generation.lock().unwrap() == generation;
    let Some(err) = log_file(&data, "sidecar.log") else {
        return;
    };
    let Some(token) = take_for_generation(&app, "provision", generation) else {
        return;
    };
    // the lab makes this helper hold the lock longer than a part waits per round (TASK-4 section 6 point 2): the jobs must still start afterwards
    #[cfg(feature = "lab")]
    if let Some(hold) = labknobs::provision_hold() {
        note(&data, &format!("the lab holds provisioning's stack lock for {} s", hold.as_secs()));
        std::thread::sleep(hold);
    }
    let log = |line: &str| note(&data, line);
    let installed = sidecar::run_mode(&binary, &["install-command"], &data, err, INSTALL_COMMAND_DEADLINE, &log, &token);
    drop(token);
    match installed {
        Some((0, _)) => note(&data, "the crewhub command is in place"),
        Some((sidecar::NO_ANSWER, _)) => note(&data, "the crewhub command was not set up: install-command did not answer in time"),
        Some((code, _)) => note(&data, &format!("the crewhub command was not written (exit {code}): another command is in the way?")),
        None => note(&data, "the crewhub command could not be set up"),
    }
    let mut last = String::new();
    while current(&app) {
        let Some(err) = log_file(&data, "sidecar.log") else {
            return; // the folder is no longer the claimed one
        };
        let Some(token) = take_for_generation(&app, "provision", generation) else {
            return;
        };
        let ran = sidecar::run_mode(&binary, &["provision", "--owner-id", &port_owner], &data, err, PROVISION_DEADLINE, &log, &token);
        drop(token);
        match ran {
            Some((sidecar::NO_ANSWER, _)) => {
                show_problem(&app, "helperstuck");
                return;
            }
            Some((code, out)) => {
                if out != last {
                    for line in out.lines() {
                        note(&data, line);
                    }
                    last = out;
                }
                if code == 0 || code == 4 {
                    note(&data, if code == 0 { "provision: complete" } else { "provision: needs a person (see above)" });
                    return;
                }
            }
            None => {
                note(&data, "provision could not run");
                return;
            }
        }
        std::thread::sleep(Duration::from_secs(5));
    }
}

/// Keep the supervisor of the background jobs running while this generation lasts. One child. Every time it ends (or cannot be started) that is a FAILURE with a
/// time; the restart waits 1, 2, 4 ... 60 s by the number of failures in the last 5 minutes, and the fifth failure in 5 minutes stops the trying (one line).
/// Exit 3 means another supervisor holds the data folder's jobs.lock: nothing is started a second time. A child is published under the lock `stop_child`
/// also takes, after the generation was checked inside it, so a restart can never leave a supervisor that nobody stops.
fn supervising(app: AppHandle, binary: PathBuf, generation: u64) {
    let (data, owner) = {
        let state = app.state::<State>();
        (state.data.clone(), settings::read_owner(&state.data))
    };
    let current = |app: &AppHandle| *app.state::<State>().generation.lock().unwrap() == generation;
    let mut failures: Vec<Instant> = Vec::new();
    while current(&app) {
        let Some(out) = log_file(&data, "supervisor.log") else {
            note(&data, "the background jobs: the data folder is no longer the claimed one: not started");
            return;
        };
        // the spawn AND its publication under the stack lock: a stop that holds it cannot miss a supervisor started meanwhile (TASK-3 item 1)
        let Some(token) = take_for_generation(&app, "the background jobs", generation) else {
            return;
        };
        // the spawn AND its publication in ONE lifecycle section (A3-1); the generation is checked INSIDE the lock that stop_child takes the supervisor
        // under; a supervisor of an old generation is given back and ended in the same section
        let mut publish = |child: std::process::Child| {
            let state = app.state::<State>();
            let mut slot = state.jobs.lock().unwrap();
            if *state.generation.lock().unwrap() != generation {
                return Some(child);
            }
            note(&data, &format!("the background jobs: supervisor pid {}", child.id()));
            *slot = Some(child);
            None
        };
        let spawned = sidecar::spawn_supervisor(&binary, &data, &owner, out, &mut publish, &token);
        drop(token);
        match spawned {
            Ok(_) => {}
            Err(_) if !current(&app) => return, // a restart came meanwhile: the unpublished one was ended in its section
            Err(error) => {
                if STACK.is_closed() {
                    return;
                }
                note(&data, &format!("the background jobs: the supervisor did not start: {error}"));
                failures.push(Instant::now());
                if backoff_or_stop(&data, &mut failures) {
                    return;
                }
                continue;
            }
        }
        let code = loop {
            std::thread::sleep(Duration::from_secs(1));
            if !current(&app) {
                return; // stop_child takes the supervisor and stops it
            }
            let state = app.state::<State>();
            let mut guard = state.jobs.lock().unwrap();
            let ended = match guard.as_mut().map(|child| child.try_wait()) {
                None => return,
                Some(Ok(Some(status))) => Some(status.code().unwrap_or(-1)),
                _ => None,
            };
            if let Some(code) = ended {
                *guard = None;
                break code;
            }
        };
        note(&data, &format!("the background jobs: the supervisor ended with exit {code}"));
        if code == 3 {
            return; // another supervisor holds jobs.lock
        }
        failures.push(Instant::now());
        if backoff_or_stop(&data, &mut failures) {
            return;
        }
    }
}

/// Count the failures of the last 5 minutes. Five of them: say so and give up (true). Else wait 1, 2, 4 ... 60 s by their number and go on (false).
fn backoff_or_stop(data: &Path, failures: &mut Vec<Instant>) -> bool {
    failures.retain(|t| t.elapsed() < Duration::from_secs(300));
    if failures.len() >= 5 {
        note(data, "the background jobs: the supervisor failed 5 times in 5 minutes: not started again (see logs/supervisor.log)");
        return true;
    }
    let seconds = (1u64 << failures.len().saturating_sub(1).min(6)).min(60);
    std::thread::sleep(Duration::from_secs(seconds));
    false
}

fn show_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

/// The bundled pages, by exact path (the loading/error page and its two files); nothing else of the `tauri` origin is ours.
// ("" is the window's first load: Tauri drops `index.html` from the address of its first page, so it is plain `tauri://localhost`, whose path is empty.)
const OWN_PAGES: [&str; 5] = ["", "/", "/index.html", "/page.css", "/page.js"];

/// Only our own bundled pages (the exact origin `tauri://localhost` and the exact paths above) and the app's own loopback address may be shown in the
/// window; every other URL is a link (links.rs, CL-417): http and https of an outside origin go to the default browser, every other scheme (`about:`, `file:`, another `tauri:` host, ...) is refused.
fn allowed(url: &tauri::Url, port: u16) -> bool {
    match url.scheme() {
        "tauri" => url.host_str() == Some("localhost") && url.port().is_none() && OWN_PAGES.contains(&url.path()),
        "http" => url.host_str() == Some("127.0.0.1") && url.port() == Some(port),
        _ => false,
    }
}

/// How many requests of the page the shell answers (`apprequest::RateLimit`), and the refusals it counts instead of logging them one by one (`apprequest::Refusals`).
static APP_REQUESTS: Mutex<apprequest::RateLimit> = Mutex::new(apprequest::RateLimit::new());
static APP_REFUSALS: Mutex<apprequest::Refusals> = Mutex::new(apprequest::Refusals::new());

/// CL-453 (bridge A): the per-start nonce the top page must send with every request, made here from random bytes (nothing from the page). None when no random bytes could be had: every request is then refused.
fn app_nonce() -> Option<&'static str> {
    static NONCE: std::sync::OnceLock<Option<String>> = std::sync::OnceLock::new();
    NONCE
        .get_or_init(|| {
            let mut bytes = [0u8; 16];
            getrandom::fill(&mut bytes).ok()?;
            Some(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
        })
        .as_deref()
}

/// CL-453 (bridge A): the window is showing the engine's own page (`http://127.0.0.1:<port>`), so a request comes from it and not from a bundled page or a stale one.
fn from_engine_page(handle: &AppHandle) -> bool {
    let port = *handle.state::<State>().port.lock().unwrap();
    handle.get_webview_window("main").and_then(|window| window.url().ok()).is_some_and(|url| url.scheme() == "http" && allowed(&url, port))
}

/// Tell the page the notification state (a fixed word, `apprequest::STATES`) and the nonce by `eval`: the ONE eval of the request road.
fn tell_page_state(handle: &AppHandle, word: &str) {
    if let (Some(window), Some(nonce)) = (handle.get_webview_window("main"), app_nonce()) {
        if let Some(script) = apprequest::state_script(word, nonce) {
            let _ = window.eval(&script);
        }
    }
}

/// A refused request is counted; a summary line is written at most every 10 s.
fn count_refusal(data: &Path, now: Instant) {
    let summary = APP_REFUSALS.lock().unwrap_or_else(std::sync::PoisonError::into_inner).refused(now);
    if let Some((count, seconds)) = summary {
        note(data, &format!("{count} app requests refused in {seconds} s (not from the engine's page, no nonce, too many, or not the grammar)"));
    }
}

/// CL-453 (bridge A): one request of the page, decided by `apprequest::decide` (source, nonce, rate, grammar). A refused request is COUNTED and at most one summary line is written every 10 s, never one line each;
/// an accepted one is logged by verb (and kind). Native notifications are not in this build yet: every request is answered with the state `unavailable`, which the page shows as "not available yet".
fn app_request(handle: &AppHandle, parsed: Result<apprequest::Parsed, &'static str>) {
    let state = handle.state::<State>();
    let now = Instant::now();
    let decision = apprequest::decide(from_engine_page(handle), parsed, app_nonce(), &mut APP_REQUESTS.lock().unwrap_or_else(std::sync::PoisonError::into_inner), now);
    match decision {
        Ok(request) => {
            match &request {
                apprequest::Request::Notify { kind, .. } => note(&state.data, &format!("app request: notify kind={kind}")),
                other => note(&state.data, &format!("app request: {}", other.verb())),
            }
            let job = match request {
                apprequest::Request::State => notify::Job::State,
                apprequest::Request::Ask => notify::Job::Ask,
                apprequest::Request::Test => notify::Job::Test,
                apprequest::Request::Notify { kind } => notify::Job::Post(kind),
            };
            if !notify::submit(handle, job) {
                count_refusal(&state.data, now); // the worker's queue is full
            }
        }
        Err(_) => count_refusal(&state.data, now),
    }
}

/// CL-417: a link that is not one of our pages, or a new-window request: ONE decision (`links::decide`) for both. Only an http or https URL of an OUTSIDE origin is handed to the person's
/// default browser; everything else is refused, with a fixed word (`not-web`, `own-origin`: the current port and every port the shell holds are the app's own and never go to the system).
/// ONE line in shell.log either way (the scheme, and for http(s) the host, port and path: never a query, a fragment or a mail address). The URL is passed exactly as the webview reported it.
fn open_in_browser(handle: &AppHandle, url: &tauri::Url, why: &str) {
    let state = handle.state::<State>();
    let data = &state.data;
    let current = *state.port.lock().unwrap();
    if let links::Link::Refuse(word) = links::decide(url, &|port| port == current || state.hold.holds(port)) {
        note(data, &format!("{why} refused ({word}): {}", links::described(url)));
        return;
    }
    note(data, &format!("{why} handed to the default browser: {}", links::described(url)));
    let mut open = std::process::Command::new("/usr/bin/open");
    open.arg(url.as_str());
    sidecar::harden(&mut open, &[]);
    let _ = sidecar::spawn_child(&mut open); // under the spawn lock (CL-321)
}

/// "Start again" and the lab's hook: stop the stack and start it again, under the stack lock. CL-322: it KEEPS waiting for the lock, round after round (`PART_WAIT` each, one line per
/// round), while it is the newest request (`State.restarts`, which only a request bumps: the generation moves with every start and a start that finishes meanwhile must not cancel it), and
/// the update does not hold the lock. It makes NOTHING old until it holds the lock: the generation is bumped by `stop_children` under it, so a refused or replaced request leaves the
/// running start, its watcher and its jobs exactly as they were (no stack is left unwatched), and a watcher's check of its generation and the act that follows it, both under the
/// lock, are never split by a restart (A3-5). It gives up when a newer request replaced it, when the app is exiting, or when the update holds the lock (the update's own abort restarts).
fn restart_stack(app: &AppHandle) {
    // on its own thread (the menu's is the main one): it waits for another part of the stack like they wait for each other, never for the update
    // the yes to go on without files is the number that the page shows NOW, at the click: this request can wait minutes for the lock, and the page can have changed by then
    let at_the_click = app.state::<State>().without.lock().unwrap().at_the_click();
    let mine = {
        let state = app.state::<State>();
        let mut requests = state.restarts.lock().unwrap();
        *requests += 1;
        *requests
    };
    let app = app.clone();
    std::thread::spawn(move || {
        let current = || *app.state::<State>().restarts.lock().unwrap() == mine;
        let data = app.state::<State>().data.clone();
        let mut said = || note(&data, &format!("Start again: waited {} s for the stack lock (held by {}): waiting on", PART_WAIT.as_secs(), STACK.holder().unwrap_or("another start")));
        let Some(token) = STACK.take_for("restart", "update", PART_WAIT, Duration::from_millis(50), &current, &mut said) else {
            if current() {
                refused(&app, "Start again");
            } else {
                note(&data, "Start again: a newer Start again replaced it");
            }
            return;
        };
        {
            let state = app.state::<State>();
            *state.boots.lock().unwrap() += 1; // under the lock: a pending wait for the port that belongs to the running start is history (`stop_children` bumps it too)
        }
        app.state::<State>().without.lock().unwrap().start_again(at_the_click); // here, under the lock, and on no other road
        stop_child_locked(&app, &token);
        // the lab delays the new bind after the stop (labknobs, feature `lab` only): another process takes the port in that window and must get nothing
        #[cfg(feature = "lab")]
        if let Some(delay) = labknobs::bind_delay() {
            note(&app.state::<State>().data, &format!("the lab delays the bind by {} s after the stop", delay.as_secs()));
            std::thread::sleep(delay);
        }
        boot_locked(&app, &token);
    });
}

/// Quit (the menu item and Cmd-Q): a REQUEST, which `RunEvent::ExitRequested` refuses while an update holds the stack. Not the predefined Quit item: on macOS
/// that sends `terminate:` to the application, which ends it without an ExitRequested (tao 0.37 has no applicationShouldTerminate), so it could not be refused.
fn quit(app: &AppHandle) {
    app.exit(0);
}

fn build_menu(app: &tauri::App) -> tauri::Result<()> {
    let again = MenuItemBuilder::with_id("again", "Start again").build(app)?;
    let other = MenuItemBuilder::with_id("other_port", "Use another port").build(app)?;
    *app.state::<State>().other_item.lock().unwrap() = Some(other.clone());
    let logs = MenuItemBuilder::with_id("logs", "Show the log folder").build(app)?;
    let quit_item = MenuItemBuilder::with_id("quit", "Quit Crewhub").accelerator("CmdOrCtrl+Q").build(app)?;
    #[cfg_attr(not(feature = "updater"), allow(unused_mut))]
    let mut crewhub = SubmenuBuilder::new(app, "Crewhub").about(None).separator().item(&again).item(&other).item(&logs);
    // the menu item of an update exists only with the feature `updater` (TASK-4 step A)
    #[cfg(feature = "updater")]
    {
        let update = MenuItemBuilder::with_id("update", "Check for updates...").build(app)?;
        *app.state::<updateflow::UpdateState>().lockable.lock().unwrap() = vec![again.clone(), other.clone(), update.clone()];
        crewhub = crewhub.item(&update);
    }
    let crewhub = crewhub.separator().item(&quit_item).build()?;
    // the Edit menu is what makes copy and paste work in the web app's fields
    let edit = SubmenuBuilder::new(app, "Edit").undo().redo().separator().cut().copy().paste().select_all().build()?;
    app.set_menu(MenuBuilder::new(app).item(&crewhub).item(&edit).build()?)?;
    app.on_menu_event(|app, event| match event.id().0.as_str() {
        "again" => restart_stack(app),
        "quit" => quit(app),
        "other_port" => {
            // CL-248 step 2b (outside review round 1): NOT on the menu's (main) thread: the start that follows can run the copier for up to START_COPY_DEADLINE. It runs on its own worker thread, like
            // `restart_stack` and the first start, so the window stays live, the progress sentence renders and Quit works.
            let app = app.clone();
            std::thread::spawn(move || use_another_port(&app));
        }
        #[cfg(feature = "updater")]
        "update" => {
            let app = app.clone();
            std::thread::spawn(move || updateflow::check_for_update(&app, true));
        }
        "logs" => {
            let data = app.state::<State>().data.clone();
            if with_claim(&data, |_| ()).is_some() {
                let mut open = std::process::Command::new("/usr/bin/open");
                open.arg(data.join("logs"));
                sidecar::harden(&mut open, &[]);
                let _ = sidecar::spawn_child(&mut open); // under the spawn lock (CL-321)
            }
        }
        _ => {}
    });
    Ok(())
}

/// CL-402: when the budget of held ports is used, the menu item is disabled and says why (a sentence, in the place where the person looks).
fn port_budget_item(app: &AppHandle) {
    let state = app.state::<State>();
    if !state.hold.at_budget() {
        return;
    }
    if let Some(item) = state.other_item.lock().unwrap().as_ref() {
        let _ = item.set_enabled(false);
        let _ = item.set_text(format!("Use another port (limit of {} reached: quit and reopen Crewhub)", hold::MAX_HELD));
    }
    note(&state.data, &format!("the port budget is used: {} ports are held; \"Use another port\" is refused until the app is quit and opened again", hold::MAX_HELD));
}

/// "Use another port" (the menu item, and the lab's knob for it): the next free port is written to settings and the stack restarts on it. CL-248 step 2b: always on a WORKER thread (the menu handler spawns one; the
/// lab's knob already runs on its own), never the main thread: the start that follows can run the copier for up to START_COPY_DEADLINE. CL-333: the OLD port stays held by
/// the shell until the app ends (`hold.rs`).
fn use_another_port(app: &AppHandle) {
    let Some(token) = STACK.try_take("port change") else {
        refused(app, "Use another port");
        return;
    };
    // CL-402 (outside review r1): the budget is asked UNDER the stack lock, before any setting changes or the engine stops: two switches (the menu and the lab's knob) cannot both pass, and
    // `Hold::keep` refuses a sixth port by itself as well (the one place that inserts)
    let data = app.state::<State>().data.clone();
    let current = settings::read_port(&data);
    match hold::plan_switch(&app.state::<State>().hold, current, sidecar::next_free) {
        Ok(port) => {
            let text = settings::with_port(&std::fs::read_to_string(data.join("settings.json")).unwrap_or_default(), port);
            // written through the claimed descriptor, and only while the path still leads to the claimed folder
            if with_claim(&data, |claimed| claimed.write_file("settings.json", text.as_bytes()).is_ok()).unwrap_or(false) {
                note(&data, &format!("port changed to {port} by the person"));
                stop_child_locked(app, &token);
                boot_locked(app, &token);
            } else {
                show_problem_text(app, "foreign", Some(data.display().to_string()));
            }
        }
        Err(hold::SwitchRefusal::Budget) => {
            note(&data, &format!("Use another port refused: {} ports are held already (quit Crewhub and open it again)", hold::MAX_HELD));
            port_budget_item(app); // the item says it (an update that re-enabled it, the lab's knob)
        }
        Err(hold::SwitchRefusal::NoFreePort) => show_problem(app, "port"),
    }
}

/// The lab holds the stack lock for N s just before the setup code asks for it (labknobs, feature `lab` only): the code must still be issued after it.
#[cfg(feature = "lab")]
fn lab_hold_before_setup() {
    let Some(hold) = labknobs::hold_before_setup() else {
        return;
    };
    let data = DATA_FOR_PANIC.get().cloned().unwrap_or_default();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let token = STACK.take_within("lab hold", Duration::from_secs(10), Duration::from_millis(20));
        note(&data, &format!("the lab holds the stack lock for {} s before the setup code", hold.as_secs()));
        let _ = tx.send(());
        std::thread::sleep(hold);
        drop(token);
        note(&data, "the lab let go of the stack lock");
    });
    let _ = rx.recv_timeout(Duration::from_secs(10));
}

/// The first time only, when the lab's provisioning hold is asked for: wait (at most 10 s) until provisioning holds the stack lock.
#[cfg(feature = "lab")]
fn lab_wait_for_provision_hold() {
    static ONCE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
    if !labknobs::provision_hold_asked() || ONCE.swap(true, std::sync::atomic::Ordering::SeqCst) {
        return;
    }
    let started = Instant::now();
    while STACK.holder() != Some("provision") && started.elapsed() < Duration::from_secs(10) {
        std::thread::sleep(Duration::from_millis(10));
    }
}

/// The identifier of the real app (tauri.conf.json).
const REAL_IDENTIFIER: &str = "be.ekinsol.crewhub";

static DATA_FOR_PANIC: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();

/// The panic hook (TASK-4 section 6 point 3). It may run in a thread that HOLDS `CLAIM` (a panic inside a `with_claim` closure): `note` would take that lock
/// again and the app would hang before unwinding, with the stack lock held. So the line goes to shell.log only when `CLAIM` is free right now (`try_lock`),
/// and always to stderr.
fn panic_line(info: &std::panic::PanicHookInfo) {
    use std::io::Write;
    let line = logscrub::scrub_line(&format!("PANIC {info}")); // CL-439: the same writer scrub (a panic message can carry a path or a value)
    eprintln!("shell: {line}");
    let Some(data) = DATA_FOR_PANIC.get() else {
        return;
    };
    if let Ok(guard) = CLAIM.try_lock() {
        if let Some(claimed) = guard.as_ref().filter(|claimed| claimed.still_ours(data)) {
            if let Ok(mut file) = claimed.open_log("shell.log") {
                let seconds = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
                let _ = file.write_all(format!("{seconds} {line}\n").as_bytes());
            }
        }
    }
}

fn main() {
    // a panic is written to shell.log before the process ends, so the cause is never silent; never by taking a lock the panicking thread may hold
    std::panic::set_hook(Box::new(panic_line));
    install_signal_handlers(); // CL-435: TERM/HUP/INT take the Quit road (before the window and the engine exist; the thread that acts on them starts with the state)
    let context = tauri::generate_context!();
    // A build with the feature `lab` (both binaries of the lab bundle) runs only inside the Mac lab's scratch folder, or not at all (labguard.rs).
    #[cfg(feature = "lab")]
    labguard::enforce(&context.config().identifier);
    // CL-248 Q2: a partial or invalid set of the stub-release knobs REFUSES the start (never the pinned release in silence)
    #[cfg(feature = "lab")]
    {
        if let Err(why) = lab_claude_release() {
            eprintln!("shell: LAB REFUSES TO START: {why}");
            std::process::exit(2);
        }
    }
    // THE LAB NEVER RUNS THE REAL IDENTIFIER: the development knobs (a sidecar program or a data folder named by the environment) are for builds made with
    // another identifier (the lab sets TAURI_CONFIG when it builds). With the real one the app would use the real WebKit store and caches of the real app.
    if (std::env::var_os("CHL_APP_DATA").is_some() || std::env::var_os("CHL_SIDECAR_BIN").is_some()) && context.config().identifier == REAL_IDENTIFIER {
        eprintln!("shell: the development knobs are refused with the real identifier {REAL_IDENTIFIER}: build with another one (TAURI_CONFIG)");
        std::process::exit(2);
    }
    // The updater plugin needs a public key in its config. The checked-in config has none until the real key exists (the owner makes it; it is never checked in
    // by a lab agent): without an updater section the plugin is not registered and the app does not check. The lab merges a THROWAWAY key (build-app.sh).
    // Without the feature `updater` (TASK-4 step A) there is no update code at all, whatever the config says.
    let has_updater = cfg!(feature = "updater") && context.config().plugins.0.contains_key("updater");
    #[cfg_attr(not(feature = "updater"), allow(unused_mut))]
    let mut builder = tauri::Builder::default(); // CL-324: no single-instance plugin (its socket is in /tmp): `instance.rs`, in the claimed data folder
    #[cfg(feature = "updater")]
    if has_updater {
        builder = builder.plugin(tauri_plugin_updater::Builder::new().build());
    }
    let app = builder
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close(); // closing hides; Quit (menu or Cmd-Q) ends the app and its sidecar
                let _ = window.hide();
            }
        })
        .setup(move |app| {
            let data = data_dir(app.handle());
            let _ = DATA_FOR_PANIC.set(data.clone());
            app.manage(State {
                data: data.clone(),
                port: Mutex::new(settings::DEFAULT_PORT),
                child: Mutex::new(None),
                jobs: Mutex::new(None),
                generation: Mutex::new(0),
                boots: Mutex::new(0),
                restarts: Mutex::new(0),
                without: Mutex::default(),
                away: Mutex::new(0),
                blocked: Mutex::new(None),
                other_item: Mutex::new(None),
                hold: hold::Hold::new(),
                proof: Mutex::new(None),
                has_updater,
            });
            #[cfg(feature = "updater")]
            app.manage(updateflow::UpdateState::default());
            single_instance(app.handle(), &data); // CL-324: BEFORE the window: a second launch ends here, without a window
            build_menu(app)?;
            let handle = app.handle().clone();
            let opener = app.handle().clone();
            WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Crewhub")
                .inner_size(1200.0, 800.0)
                .min_inner_size(900.0, 600.0)
                .on_navigation(move |url| {
                    let port = *handle.state::<State>().port.lock().unwrap();
                    if allowed(url, port) {
                        // CL-321: every top-level navigation to the engine is checked again (the shell's own, and a page's)
                        if url.scheme() == "http" {
                            // the generation is taken BEFORE the (blocking) check and compared AFTER it: a restart meanwhile makes the result stale, and a
                            // stale result neither shows the problem page over the new start nor approves a navigation (the new start navigates by itself)
                            let before = *handle.state::<State>().generation.lock().unwrap();
                            let proven = engine_proven(&handle, port);
                            if *handle.state::<State>().generation.lock().unwrap() != before {
                                note(&handle.state::<State>().data, "navigation dropped: a restart came during the engine proof");
                                return false;
                            }
                            if !proven {
                                note(&handle.state::<State>().data, &format!("navigation refused: {} (no proof from the engine)", links::window_described(&url)));
                                show_problem(&handle, "noproof"); // a callback-only failure shows the problem page too
                                return false;
                            }
                        }
                        if url.scheme() == "http" {
                            *handle.state::<State>().away.lock().unwrap() += 1; // the API's page: stop any log-tail task for the error page
                            // CL-439: the origin and the first path segment only: no query, no fragment (it may hold the setup code), no project slug or ticket key
                            note(&handle.state::<State>().data, &format!("window url {}", links::window_described(&url)));
                        }
                        true
                    } else if let Some(parsed) = apprequest::parse(url.as_str()) {
                        // CL-453: a reserved link the page uses to ask the app (bridge A: no capability, no injected script); it is never navigated to and never reaches `links::decide`
                        app_request(&handle, parsed);
                        false
                    } else {
                        open_in_browser(&handle, url, "link"); // the window never leaves its own page for an outside link
                        false
                    }
                })
                .on_new_window(move |url, _features| {
                    // target=_blank and window.open: NEVER a window of ours, not even for our own address; the browser (or nothing, for a forbidden scheme)
                    open_in_browser(&opener, &url, "new window");
                    NewWindowResponse::Deny
                })
                .on_page_load({
                    let announcer = app.handle().clone();
                    move |_window, payload| {
                        // CL-453: when the ENGINE's page has loaded, tell it the notification state: that event is also how the page knows it is inside the app window (a browser never gets it), so it sends no
                        // request to a browser that cannot answer one
                        if payload.event() == tauri::webview::PageLoadEvent::Finished {
                            let port = *announcer.state::<State>().port.lock().unwrap();
                            if payload.url().scheme() == "http" && allowed(payload.url(), port) {
                                notify::submit(&announcer, notify::Job::State); // the worker reads the real state and tells the page
                            }
                        }
                    }
                })
                .build()?;
            // the first start runs on its OWN thread (TASK-4 step A2): its check-schema may take up to its deadline, and the main thread must keep running
            // the window and the event loop (a quit meanwhile is then handled at once)
            let first = app.handle().clone();
            std::thread::spawn(move || boot(&first));
            let signals = app.handle().clone();
            std::thread::spawn(move || watch_signals(signals));
            #[cfg(feature = "lab")]
            if let Some(after) = labknobs::exit_after() {
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(after);
                    handle.exit(0);
                });
            }
            // the lab quits 3 s after the named helper started (that helper hangs), through the same request the Quit item makes
            #[cfg(feature = "lab")]
            if let Some((mode, after)) = labknobs::quit_during_helper() {
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    let started = Instant::now();
                    while !sidecar::helper_running(&mode) && !sidecar::paused_in(&mode) && started.elapsed() < Duration::from_secs(120) {
                        std::thread::sleep(Duration::from_millis(50));
                    }
                    std::thread::sleep(Duration::from_secs(after));
                    note(&handle.state::<State>().data, "the lab quits while the helper runs");
                    quit(&handle);
                });
            }
            // the lab asks for the engine's proof again and again from N s on (labknobs, feature `lab` only): a relay during the engine's shutdown must be refused
            #[cfg(feature = "lab")]
            if let Some(after) = labknobs::proof_recheck_after() {
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(after);
                    note(&handle.state::<State>().data, "the lab asks for the engine's proof again");
                    for _ in 0..50 {
                        let port = *handle.state::<State>().port.lock().unwrap();
                        let _ = engine_proven(&handle, port);
                        std::thread::sleep(Duration::from_millis(200));
                    }
                });
            }
            // CL-417: the lab follows links (labknobs, feature `lab` only): each is a top-level navigation of the window, which goes through on_navigation exactly as a click does
            #[cfg(feature = "lab")]
            {
                let urls = labknobs::links();
                if !urls.is_empty() {
                    let handle = app.handle().clone();
                    std::thread::spawn(move || {
                        std::thread::sleep(Duration::from_secs(10));
                        for url in urls {
                            // checked right before EACH link: it acts only while the lab's own boundary holds right then (labguard), a stray variable in any other environment follows nothing
                            if !labguard::holds_now(&handle.config().identifier) {
                                note(&handle.state::<State>().data, "the lab's link knob was refused: this is not the lab's scratch folder");
                                return;
                            }
                            note(&handle.state::<State>().data, "the lab follows a link");
                            if let (Some(window), Ok(text)) = (handle.get_webview_window("main"), serde_json::to_string(&url)) {
                                let _ = window.eval(&format!("window.location.assign({text})"));
                            }
                            std::thread::sleep(Duration::from_secs(2));
                        }
                    });
                }
            }
            // CL-453 step 2b: the lab posts ONE native notification through the real backend (labknobs, feature `lab` only): the page's road needs a signed-in window, which the lab cannot make
            #[cfg(feature = "lab")]
            if let Some(kind) = labknobs::native_notify().and_then(|wanted| apprequest::KINDS.iter().copied().find(|known| *known == wanted)) {
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_secs(12));
                    // checked right before the post, like the link knob: only while the lab's own boundary holds
                    if !labguard::holds_now(&handle.config().identifier) {
                        note(&handle.state::<State>().data, "the lab's notification knob was refused: this is not the lab's scratch folder");
                        return;
                    }
                    note(&handle.state::<State>().data, "the lab posts a notification");
                    notify::submit(&handle, notify::Job::Post(kind));
                });
            }
            // the lab chooses "Start again" through the menu's own function after N s (labknobs, feature `lab` only): the jobs must run again after it
            #[cfg(feature = "lab")]
            if let Some(after) = labknobs::restart_after() {
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(after);
                    note(&handle.state::<State>().data, "the lab chooses Start again");
                    restart_stack(&handle);
                });
            }
            // the lab chooses "Use another port" through the menu's own function after N s (labknobs, feature `lab` only). It acts ONLY while the lab's own boundary holds RIGHT NOW
            // (labguard: the lab identifier, and HOME, the data folder and the secrets folder inside the lab's scratch folder): a stray variable in any other environment moves nothing
            #[cfg(feature = "lab")]
            if let Some(after) = labknobs::other_port_after() {
                let handle = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(after);
                    if labguard::holds_now(&handle.config().identifier) {
                        note(&handle.state::<State>().data, "the lab chooses Use another port");
                        use_another_port(&handle);
                    } else {
                        note(&handle.state::<State>().data, "the lab's port knob was refused: this is not the lab's scratch folder");
                    }
                });
            }
            Ok(())
        })
        .build(context)
        .expect("building the app failed");
    app.run(|app, event| match event {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => show_window(app),
        // a quit request while an update holds the stack (the copy, the install) is refused; the update's own restart always passes
        #[cfg(feature = "updater")]
        RunEvent::ExitRequested { code, api, .. } if code != Some(tauri::RESTART_EXIT_CODE) && STACK.holder() == Some("update") => {
            api.prevent_exit();
            note(&app.state::<State>().data, "update: quit refused: the stack is being updated");
        }
        // THE EXIT ROAD, the one named exception of the stack lock: what runs is stopped without waiting for anybody
        RunEvent::Exit => {
            #[cfg(feature = "updater")]
            updateflow::stop_copier_at_exit(app);
            stop_child_at_exit(app);
        }
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::{allowed, check_engine, next_turn, should_ask_again, signal_ends_now, Turn, SIGNAL_RETRY};
    use std::cell::{Cell, RefCell};
    use std::net::TcpListener;
    use std::time::Duration;

    fn secret() -> crate::proof::Secret {
        crate::proof::Secret::from_parts([1; 32], [2; 16])
    }

    /// CL-333: an answer on a port the app does not hold is refused BEFORE any proof is asked (so a program on that port is not even sent a challenge); on the held port
    /// the proof decides as before.
    #[test]
    fn a_port_the_app_does_not_hold_is_refused_before_any_proof_is_asked() {
        let hold = crate::hold::Hold::new();
        let asked = Cell::new(0);
        let said = RefCell::new(Vec::<String>::new());
        let say = |line: &str| said.borrow_mut().push(line.to_string());
        let right = |_: u16, _: &crate::proof::Secret| {
            asked.set(asked.get() + 1);
            Ok(())
        };
        let no_pause = |_: Duration| {};
        // nothing held at all
        assert!(!check_engine(&hold, 8091, 8091, 8091, Some(&secret()), &right, &no_pause, &say));
        assert_eq!(asked.get(), 0, "nothing was asked of whatever answers on the port");
        assert!(said.borrow().iter().any(|l| l.contains("does not hold the port")));
        // another port held: the one the window would go to is still refused
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let held = listener.local_addr().unwrap().port();
        hold.keep(listener);
        assert!(!check_engine(&hold, held.wrapping_add(1), held.wrapping_add(1), held.wrapping_add(1), Some(&secret()), &right, &no_pause, &say));
        assert_eq!(asked.get(), 0);
        // the held port: a right proof passes, a wrong one is refused (twice tried), no engine of ours is refused
        assert!(check_engine(&hold, held, held, held, Some(&secret()), &right, &no_pause, &say));
        assert_eq!(asked.get(), 1);
        let wrong = |_: u16, _: &crate::proof::Secret| Err("proof mismatch");
        assert!(!check_engine(&hold, held, held, held, Some(&secret()), &wrong, &no_pause, &say));
        assert!(!check_engine(&hold, held, held, held, None, &right, &no_pause, &say));
        assert_eq!(asked.get(), 1, "no engine of ours: nothing asked");
        // The outside review, PR 748 round 1: after "Use another port" the OLD port is still held (never released) but it is no longer the engine's: a late navigation to it is refused too
        let second = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let current = second.local_addr().unwrap().port();
        hold.keep(second);
        assert!(hold.holds(held) && hold.holds(current));
        assert!(!check_engine(&hold, held, current, held, Some(&secret()), &right, &no_pause, &say), "the old port is not the current one");
        assert_eq!(asked.get(), 1, "nothing was asked on the old port");
        assert!(check_engine(&hold, current, current, current, Some(&secret()), &right, &no_pause, &say));
    }

    #[test]
    fn only_our_pages_and_our_own_loopback_address_are_shown() {
        let url = |text: &str| tauri::Url::parse(text).unwrap();
        assert!(allowed(&url("tauri://localhost"), 8091)); // the first load of the window
        assert!(allowed(&url("tauri://localhost/index.html#e=port"), 8091));
        assert!(allowed(&url("tauri://localhost/page.js"), 8091));
        assert!(!allowed(&url("tauri://localhost/other.html"), 8091));
        assert!(!allowed(&url("tauri://other-host/index.html"), 8091));
        assert!(!allowed(&url("about:blank"), 8091));
        assert!(allowed(&url("http://127.0.0.1:8091/login"), 8091));
        assert!(!allowed(&url("http://127.0.0.1:9999/"), 8091));
        assert!(!allowed(&url("http://localhost:8091/"), 8091));
        assert!(!allowed(&url("https://example.com/"), 8091));
        assert!(!allowed(&url("file:///etc/passwd"), 8091));
    }

    #[test]
    fn the_watcher_notices_an_exit_after_a_problem_page_and_an_old_generation_shows_nothing() {
        assert_eq!(next_turn(true, false), Turn::Wait); // noproof / timeout is shown, the engine lives: keep watching
        assert_eq!(next_turn(true, true), Turn::Died); // the engine ended meanwhile: reaped, the died page
        assert_eq!(next_turn(false, true), Turn::Stop); // a restart or a stop took the child: nothing over the new start
        assert_eq!(next_turn(false, false), Turn::Stop);
    }

    #[test]
    fn a_signal_ends_the_process_at_once_only_when_everything_is_stopped_and_reaped() {
        assert!(!signal_ends_now(false)); // before: the copier, the helper, the jobs or the engine may still run: nothing is cut short
        assert!(signal_ends_now(true)); // after: only the lock is left, the system lets it go with the process
    }

    #[test]
    fn a_refused_quit_is_asked_again_until_the_exit_road_is_entered() {
        assert!(should_ask_again(true, false, None)); // the first time
        assert!(!should_ask_again(true, false, Some(Duration::from_secs(1)))); // not every 200 ms
        assert!(should_ask_again(true, false, Some(SIGNAL_RETRY))); // again after the retry time: the update has ended or failed
        assert!(!should_ask_again(false, false, None)); // nothing pending
        assert!(!should_ask_again(true, true, Some(SIGNAL_RETRY))); // the exit road is entered: the request is done
    }
}
