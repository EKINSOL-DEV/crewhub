//! The lab's knobs: environment variables that make the shell prove a path without a person. Compiled in ONLY with the Cargo feature `lab` (`mod labknobs`
//! sits behind `#[cfg(feature = "lab")]` in main.rs), so a release holds none of these names and none of this behaviour; the release search of
//! build-app.sh and m10b looks for every name below in the release bundle.
//!
//!   CHL_APP_EXIT_AFTER_S        quit after N s (the quit path, and every lab run's end)
//!   CHL_TEST_RESTART_AFTER_S    choose "Start again" (the menu's own function) after N s
//!   CHL_TEST_HOLD_BEFORE_SETUP_S  hold the stack lock for N s just before the setup code asks for it
//!   CHL_TEST_PROVISION_HOLD_S   provisioning holds the stack lock N s (longer than a part waits per round)
//!   CHL_TEST_BIND_DELAY_S       "Start again" waits N s between the stop and the new bind (another process may take the port in that window)
//!   CHL_TEST_HELPER_HANG        "<mode>" or "<mode>:ignore-term": that helper is `/bin/sleep 600` (a helper that never answers), optionally ignoring SIGTERM
//!   CHL_TEST_HELPER_DEADLINE_S  every helper's deadline (instead of 30 to 120 s)
//!   CHL_TEST_QUIT_DURING_HELPER "<mode>[:<s>]": that helper hangs (unless CHL_TEST_HELPER_HANG says how), and the app quits <s> (3) s after it started or
//!                               after the lab's pause for that mode began
//!   CHL_TEST_PAUSE_BEFORE_SPAWN "<mode>:<s>": sleep <s> INSIDE the start section of that mode (check-schema, serve, supervise, ...) just before its spawn
//!   CHL_TEST_PROOF_PORT         the engine proof (CL-321) asks THIS port instead of the engine's (a fake program stands there: it must be refused)
//!   CHL_TEST_OTHER_PORT_AFTER_S N s after the start the shell chooses "Use another port" (the menu's own function); it acts ONLY while the lab's boundary holds right then (labguard::holds_now)
//!   CHL_TEST_PROOF_RECHECK_AFTER_S  N s after the start the shell asks for the engine's proof again every 0.2 s for 10 s (a relay during the engine's shutdown is provoked)
//!   CHL_TEST_TRUST_PROGRAM      "<absolute path>": the program the trust step's Terminal file runs instead of `claude` (a lab STUB in the lab HOME: Terminal has the person's real PATH, so a bare name would not find it; the sidecar gets it as `--trust-program claude=<path>`; CL-401)
//!   CHL_TEST_NATIVE_NOTIFY     "<kind>": 12 s after the start the lab posts ONE native notification of that kind through the real macOS backend (the page's own road needs a signed-in window, which the lab cannot make); it acts ONLY while the lab's boundary holds right then (labguard::holds_now) (CL-453)
//!   CHL_TEST_CLAUDE_RELEASE_BASE / _KEY / _TEAM_ID / _CODESIGN  (CL-248 Q2) all four together: a loopback stub release server, the lab's own public key file, a Team ID and a stub of `codesign` for "Install Claude Code"; the sidecar gets them as `--claude-release-*` arguments (a release has neither the names nor the arguments)
//!   CHL_TEST_LINKS             "<url> <url> ...": 10 s after the start the lab follows each URL (one per 2 s) as a top-level navigation of the window, the way a clicked link does (CL-417)
//! With the feature `updater` only (the update's hooks):
//!   CHL_UPDATE_ANSWER           answer the update question ("update" or anything else for Later) instead of the dialog (Q8)
//!   CHL_UPDATE_FIRST_CHECK_S    the first update check N s after the first health (instead of 60 s)
//!   CHL_UPDATE_TEST_MENU_AT     "copy": choose "Start again" and Quit while copy-data runs (the stack lock must refuse both)
//!   CHL_UPDATE_DOWNLOAD_TIMEOUT_S  the download's timeout (instead of 600 s)
//!   CHL_UPDATE_PERIOD_S         the time between two checks (instead of 6 hours)
//!   CHL_UPDATE_TEST_RACE        "1": a delayed start begins right after the download, before the update takes the stack lock (it must be refused)
//!   CHL_UPDATE_TEST_PANIC_AT    "copy": a panic at the copy (the update session must start the old stack and unlock the menu)
//!   CHL_UPDATE_TEST_EXIT_AT     "copy": the shell ends at once (_exit, no handler) while copy-data runs (the next start finishes the copy)

use std::time::Duration;

fn seconds(name: &str) -> Option<u64> {
    std::env::var(name).ok().and_then(|v| v.parse::<u64>().ok())
}

pub fn exit_after() -> Option<Duration> {
    seconds("CHL_APP_EXIT_AFTER_S").map(Duration::from_secs)
}

#[cfg(feature = "updater")]
pub fn update_answer() -> Option<String> {
    std::env::var("CHL_UPDATE_ANSWER").ok()
}

#[cfg(feature = "updater")]
pub fn first_check() -> Option<Duration> {
    seconds("CHL_UPDATE_FIRST_CHECK_S").map(Duration::from_secs)
}

#[cfg(feature = "updater")]
pub fn menu_at() -> Option<String> {
    std::env::var("CHL_UPDATE_TEST_MENU_AT").ok()
}

#[cfg(feature = "updater")]
pub fn download_timeout() -> Option<Duration> {
    seconds("CHL_UPDATE_DOWNLOAD_TIMEOUT_S").map(Duration::from_secs)
}

#[cfg(feature = "updater")]
pub fn period() -> Option<Duration> {
    seconds("CHL_UPDATE_PERIOD_S").map(Duration::from_secs)
}

#[cfg(feature = "updater")]
pub fn race() -> bool {
    std::env::var("CHL_UPDATE_TEST_RACE").is_ok_and(|v| v == "1")
}

#[cfg(feature = "updater")]
pub fn panic_at() -> Option<String> {
    std::env::var("CHL_UPDATE_TEST_PANIC_AT").ok()
}

#[cfg(feature = "updater")]
pub fn exit_at() -> Option<String> {
    std::env::var("CHL_UPDATE_TEST_EXIT_AT").ok()
}

/// The kind of the one native notification the lab posts (CL-453 step 2b); none when the variable is not set.
pub fn native_notify() -> Option<String> {
    std::env::var("CHL_TEST_NATIVE_NOTIFY").ok()
}

/// The URLs the lab follows (CL-417), plain space-separated words; none when the variable is not set.
pub fn links() -> Vec<String> {
    std::env::var("CHL_TEST_LINKS").map(|v| v.split_whitespace().map(str::to_string).collect()).unwrap_or_default()
}

pub fn restart_after() -> Option<Duration> {
    seconds("CHL_TEST_RESTART_AFTER_S").map(Duration::from_secs)
}

/// One-shot (the first call only): a restart does not hold again.
pub fn hold_before_setup() -> Option<Duration> {
    static ONCE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
    seconds("CHL_TEST_HOLD_BEFORE_SETUP_S").filter(|_| !ONCE.swap(true, std::sync::atomic::Ordering::SeqCst)).map(Duration::from_secs)
}

/// Whether the provisioning hold is asked for at all (not one-shot: the shell's start orders itself by it once).
pub fn provision_hold_asked() -> bool {
    seconds("CHL_TEST_PROVISION_HOLD_S").is_some()
}

/// One-shot (the first call only): a restart does not hold again.
pub fn provision_hold() -> Option<Duration> {
    static ONCE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
    seconds("CHL_TEST_PROVISION_HOLD_S").filter(|_| !ONCE.swap(true, std::sync::atomic::Ordering::SeqCst)).map(Duration::from_secs)
}

/// The port the engine proof asks (a fake program's), instead of the engine's own.
pub fn proof_port() -> Option<u16> {
    std::env::var("CHL_TEST_PROOF_PORT").ok().and_then(|v| v.parse::<u16>().ok())
}

/// N s after the start the shell asks for the engine's proof again, repeatedly (the shutdown-relay case).
pub fn proof_recheck_after() -> Option<Duration> {
    seconds("CHL_TEST_PROOF_RECHECK_AFTER_S").map(Duration::from_secs)
}

/// N s after the start the shell chooses "Use another port" (CL-333's lab case: the old port must stay held until quit).
pub fn other_port_after() -> Option<Duration> {
    seconds("CHL_TEST_OTHER_PORT_AFTER_S").map(Duration::from_secs)
}

pub fn bind_delay() -> Option<Duration> {
    seconds("CHL_TEST_BIND_DELAY_S").map(Duration::from_secs)
}

/// The helper that hangs: CHL_TEST_HELPER_HANG ("<mode>" or "<mode>:ignore-term"), or the mode CHL_TEST_QUIT_DURING_HELPER names.
pub fn helper_hang() -> Option<String> {
    std::env::var("CHL_TEST_HELPER_HANG").ok().or_else(|| quit_during_helper().map(|(mode, _)| mode))
}

pub fn helper_deadline() -> Option<Duration> {
    seconds("CHL_TEST_HELPER_DEADLINE_S").map(Duration::from_secs)
}

/// "<mode>[:<s>]" -> (mode, seconds after the helper started or the pause began; 3 when not said).
pub fn quit_during_helper() -> Option<(String, u64)> {
    let value = std::env::var("CHL_TEST_QUIT_DURING_HELPER").ok()?;
    Some(match value.split_once(':') {
        Some((mode, s)) => (mode.to_string(), s.parse().unwrap_or(3)),
        None => (value, 3),
    })
}

/// "<mode>:<s>" -> (mode, seconds).
pub fn pause_before_spawn() -> Option<(String, u64)> {
    let value = std::env::var("CHL_TEST_PAUSE_BEFORE_SPAWN").ok()?;
    let (mode, s) = value.split_once(':')?;
    Some((mode.to_string(), s.parse().ok()?))
}

/// The lab's stub program for the trust step: an absolute path of `A-Za-z0-9._/@+-` characters, 200 at most, no `..` part (the sidecar checks it again). Anything else is None.
pub fn trust_program() -> Option<String> {
    let value = std::env::var("CHL_TEST_TRUST_PROGRAM").ok()?;
    let chars_ok = value.chars().all(|c| c.is_ascii_alphanumeric() || "._/@+-".contains(c));
    (value.starts_with('/') && value.len() <= 200 && chars_ok && !value.split('/').any(|part| part == "..")).then_some(value)
}

/// CL-248 Q2: the lab's stub release for "Install Claude Code", as the four `serve` arguments the lab sidecar knows. NONE of the four variables set: Ok(empty), the ordinary lab run (the pinned
/// release). ANY set: ALL FOUR must be set and valid, else Err (a fixed sentence, no value in it) and the start is REFUSED: a partial or invalid set never falls back to the pinned values in
/// silence. The base is `http://127.0.0.1:<port>[/path]` or `http://[::1]:<port>[/path]` and nothing else (the lab's own loopback server, never another host); the key and the `codesign` stub
/// are absolute plain paths (the sidecar judges them again: inside the lab home, plain files, no links); the Team ID is ten capital letters or digits.
pub fn claude_release() -> Result<Vec<String>, String> {
    claude_release_from(|name| std::env::var(name).ok())
}

const CLAUDE_RELEASE_NAMES: [&str; 4] = [
    "CHL_TEST_CLAUDE_RELEASE_BASE",
    "CHL_TEST_CLAUDE_RELEASE_KEY",
    "CHL_TEST_CLAUDE_RELEASE_TEAM_ID",
    "CHL_TEST_CLAUDE_RELEASE_CODESIGN",
];
const CLAUDE_RELEASE_REFUSAL: &str = "the CHL_TEST_CLAUDE_RELEASE_* knobs must be given all four together and valid (a loopback http base, two absolute plain paths, a ten-character Team ID)";

fn plain_path(value: &str) -> bool {
    value.starts_with('/') && value.len() <= 200 && value.chars().all(|c| c.is_ascii_alphanumeric() || "._/@+-".contains(c)) && !value.split('/').any(|part| part == "..")
}

fn loopback_base(base: &str) -> bool {
    let rest = base.strip_prefix("http://127.0.0.1:").or_else(|| base.strip_prefix("http://[::1]:"));
    rest.is_some_and(|rest| {
        let (port, path) = rest.split_once('/').unwrap_or((rest, ""));
        !port.is_empty()
            && port.len() <= 5
            && port.chars().all(|c| c.is_ascii_digit())
            && path.len() <= 100
            && path.chars().all(|c| c.is_ascii_alphanumeric() || "._/@+-".contains(c))
            && !path.split('/').any(|part| part == "..")
    })
}

fn claude_release_from(get: impl Fn(&str) -> Option<String>) -> Result<Vec<String>, String> {
    if CLAUDE_RELEASE_NAMES.iter().all(|name| get(name).is_none()) {
        return Ok(Vec::new());
    }
    let refusal = || CLAUDE_RELEASE_REFUSAL.to_string();
    let (Some(base), Some(key), Some(team), Some(codesign)) = (get(CLAUDE_RELEASE_NAMES[0]), get(CLAUDE_RELEASE_NAMES[1]), get(CLAUDE_RELEASE_NAMES[2]), get(CLAUDE_RELEASE_NAMES[3])) else {
        return Err(refusal());
    };
    let team_ok = team.len() == 10 && team.chars().all(|c| c.is_ascii_uppercase() || c.is_ascii_digit());
    if !(loopback_base(&base) && team_ok && plain_path(&key) && plain_path(&codesign)) {
        return Err(refusal());
    }
    Ok(vec![
        "--claude-release-base".to_string(),
        base,
        "--claude-release-key".to_string(),
        key,
        "--claude-release-team-id".to_string(),
        team,
        "--claude-release-codesign".to_string(),
        codesign,
    ])
}

#[cfg(test)]
mod claude_release_tests {
    use super::claude_release_from;
    use std::collections::HashMap;

    fn env(pairs: &[(&str, &str)]) -> impl Fn(&str) -> Option<String> {
        let map: HashMap<String, String> = pairs.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
        move |name| map.get(name).cloned()
    }

    const GOOD: [(&str, &str); 4] = [
        ("CHL_TEST_CLAUDE_RELEASE_BASE", "http://127.0.0.1:18500/rel"),
        ("CHL_TEST_CLAUDE_RELEASE_KEY", "/lab/home/key.asc"),
        ("CHL_TEST_CLAUDE_RELEASE_TEAM_ID", "ABCDE12345"),
        ("CHL_TEST_CLAUDE_RELEASE_CODESIGN", "/lab/home/codesign-stub"),
    ];

    #[test]
    fn none_given_is_the_ordinary_lab_run_and_all_four_good_values_become_eight_arguments() {
        assert_eq!(claude_release_from(env(&[])), Ok(Vec::new()));
        let args = claude_release_from(env(&GOOD)).unwrap();
        assert_eq!(args.len(), 8);
        assert_eq!(args[0], "--claude-release-base");
        assert_eq!(args[1], "http://127.0.0.1:18500/rel");
        let v6 = [("CHL_TEST_CLAUDE_RELEASE_BASE", "http://[::1]:18500")];
        let pairs: Vec<(&str, &str)> = GOOD.iter().filter(|(n, _)| *n != v6[0].0).copied().chain(v6).collect();
        assert!(claude_release_from(env(&pairs)).is_ok());
    }

    #[test]
    fn a_partial_or_bad_set_is_an_error_never_the_pinned_values_in_silence() {
        for skip in 0..4 {
            let partial: Vec<(&str, &str)> = GOOD.iter().enumerate().filter(|(i, _)| *i != skip).map(|(_, p)| *p).collect();
            let refused = claude_release_from(env(&partial));
            assert!(refused.is_err());
            assert!(!refused.unwrap_err().contains("/lab/home"), "the sentence holds no value");
        }
        for (name, bad) in [
            ("CHL_TEST_CLAUDE_RELEASE_BASE", "https://downloads.claude.ai/claude-code-releases"),
            ("CHL_TEST_CLAUDE_RELEASE_BASE", "http://127.0.0.1.evil.example:80/x"),
            ("CHL_TEST_CLAUDE_RELEASE_BASE", "http://localhost:80"),
            ("CHL_TEST_CLAUDE_RELEASE_BASE", "http://10.0.0.1:80"),
            ("CHL_TEST_CLAUDE_RELEASE_KEY", "relative/key.asc"),
            ("CHL_TEST_CLAUDE_RELEASE_KEY", "/a/../b"),
            ("CHL_TEST_CLAUDE_RELEASE_CODESIGN", "/a b"),
            ("CHL_TEST_CLAUDE_RELEASE_TEAM_ID", "abcde12345"),
            ("CHL_TEST_CLAUDE_RELEASE_TEAM_ID", "SHORT"),
            ("CHL_TEST_CLAUDE_RELEASE_TEAM_ID", ""),
        ] {
            let mut pairs: Vec<(&str, &str)> = GOOD.iter().filter(|(n, _)| *n != name).copied().collect();
            pairs.push((name, bad));
            assert!(claude_release_from(env(&pairs)).is_err(), "{name}={bad}");
        }
    }
}
