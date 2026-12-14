//! CL-453 step 2b: the macOS side of the page's requests (bridge A, `apprequest.rs`). One WORKER thread does every call into macOS, because they block (a permission prompt waits for the person) and the
//! navigation handler runs on the UI thread. A request is a `Job` handed over with `submit`; the queue is small and a full queue is a refusal, counted by the caller. The answers go to the page the way the
//! state announcement does, by `tell_page_state` (a fixed state word and the nonce, one `eval`).
//!
//! Native notifications are `UNUserNotificationCenter` through the crate `mac-usernotifications` (pinned, macOS only): `state` reads the app's real authorization (`not_asked | authorized | provisional | denied`), `ask`
//! shows macOS's prompt (the first time only; the page sends it from the person's click), `post` delivers one notification. Without a bundle identifier (a `cargo run`) or when macOS refuses, the state is
//! `unavailable` and nothing is posted: the page shows "not available yet". NOT `tauri-plugin-notification`: on desktop it answers "granted" without asking macOS and injects a script into every window.
//!
//! The text of a notification is built here from fixed words (`apprequest::label`): the kind of event, never a title, a key, a link or any text of the page. NOTHING of a notification is logged but a fixed word and
//! the kind: `notification: delivered|posted|not posted kind=<kind>`, and the state word `notification state: <word>`.

use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::sync::OnceLock;

use tauri::{AppHandle, Manager};

use crate::apprequest;

/// What the worker does.
pub enum Job {
    /// Read the authorization and tell the page.
    State,
    /// Show macOS's permission prompt, then tell the page the new state.
    Ask,
    /// Post the test notification, then tell the page the state.
    Test,
    /// Post the notification of one event kind.
    Post(&'static str),
}

/// The title of every notification the app posts, but a new ticket's.
const TITLE: &str = "Crewhub";
/// A new ticket's title (the owner, CL-462).
const NEW_TICKET_TITLE: &str = "New ticket";
const TEST_BODY: &str = "Notifications work.";
/// A few jobs wait; more than this are refused (a page that loops is already limited by `apprequest::RateLimit`).
const QUEUE: usize = 16;

static WORKER: OnceLock<SyncSender<Job>> = OnceLock::new();

/// Hand a job to the one worker (started on first use). False when the queue is full.
pub fn submit(handle: &AppHandle, job: Job) -> bool {
    let sender = WORKER.get_or_init(|| {
        let (sender, jobs) = sync_channel::<Job>(QUEUE);
        let for_worker = handle.clone();
        std::thread::spawn(move || run(&for_worker, jobs));
        sender
    });
    sender.try_send(job).is_ok()
}

fn run(handle: &AppHandle, jobs: Receiver<Job>) {
    for job in jobs {
        match job {
            Job::State => tell(handle, backend::state()),
            Job::Ask => tell(handle, backend::ask()),
            Job::Test => {
                post(handle, "test", TEST_BODY);
                tell(handle, backend::state());
            }
            Job::Post(kind) => post(handle, kind, apprequest::label(kind)),
        }
    }
}

/// Tell the page the state (a word of `apprequest::STATES`) and log it: the word is how the lab proves what macOS says about this app.
fn tell(handle: &AppHandle, word: &'static str) {
    crate::note(&handle.state::<crate::State>().data, &format!("notification state: {word}"));
    crate::tell_page_state(handle, word);
}

/// Post one notification and log the fixed words only: `delivered` (macOS lists it among the delivered notifications of this app), `posted` (macOS accepted it, not listed yet) or `not posted`.
fn post(handle: &AppHandle, kind: &str, body: &str) {
    let title = if kind == "new_ticket" { NEW_TICKET_TITLE } else { TITLE };
    let outcome = backend::post(title, body);
    crate::note(&handle.state::<crate::State>().data, &format!("notification: {outcome} kind={kind}"));
}

#[cfg(target_os = "macos")]
mod backend {
    use mac_usernotifications as un;

    /// The app's real authorization, as one of `apprequest::STATES`.
    pub fn state() -> &'static str {
        match un::blocking::get_notification_settings() {
            Ok(settings) => word(settings.authorization_status),
            Err(_) => "unavailable",
        }
    }

    fn word(status: un::AuthorizationStatus) -> &'static str {
        match status {
            un::AuthorizationStatus::NotDetermined => "not_asked",
            un::AuthorizationStatus::Denied => "denied",
            un::AuthorizationStatus::Authorized | un::AuthorizationStatus::Ephemeral => "authorized",
            un::AuthorizationStatus::Provisional => "provisional",
            _ => "unavailable",
        }
    }

    /// macOS's permission prompt (it shows only the first time); the state afterwards.
    pub fn ask() -> &'static str {
        match un::blocking::request_auth() {
            Ok(_) => state(),
            Err(_) => "unavailable",
        }
    }

    /// `delivered` when macOS lists the notification among this app's delivered ones within 3 s, `posted` when it accepted it and does not list it (yet), `not posted` when it refused.
    pub fn post(title: &str, body: &str) -> &'static str {
        let Ok(id) = un::blocking::send(un::Notification::default().title(title).message(body).default_sound()) else {
            return "not posted";
        };
        for _ in 0..12 {
            if un::block_on(un::get_delivered_notification_ids()).contains(&id) {
                return "delivered";
            }
            std::thread::sleep(std::time::Duration::from_millis(250));
        }
        "posted"
    }
}

#[cfg(not(target_os = "macos"))]
mod backend {
    pub fn state() -> &'static str {
        "unavailable"
    }

    pub fn ask() -> &'static str {
        "unavailable"
    }

    pub fn post(_title: &str, _body: &str) -> &'static str {
        "not posted"
    }
}
