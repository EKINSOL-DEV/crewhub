//! CL-453 step 2 (the coordinator's bridge A): what the page may ask of the app, WITHOUT a capability and WITHOUT an injected script. The page navigates to a reserved link `crewhub-app:<verb>?<query>`; the shell's
//! navigation handler (`on_navigation`, main.rs) recognises it BEFORE `links::decide`, denies the navigation (the window stays on its page) and parses it here against a FIXED grammar of four verbs, every one of
//! them carrying the nonce `n`:
//!
//!   `crewhub-app:state?n=<nonce>`                       ask for the notification permission state (answered by `eval`)
//!   `crewhub-app:ask?n=<nonce>`                         ask macOS for the permission (the page sends it from the person's click)
//!   `crewhub-app:test?n=<nonce>`                        post the test notification
//!   `crewhub-app:notify?k=<kind>&t=<tag>&n=<nonce>`     post the notification of one event: `kind` is one of the supported server kinds, `tag` the opaque id the page uses to find its click handler
//!
//! THE NONCE (the outside review FULL, round 1): the shell cannot see which FRAME navigated, so a request must prove it comes from the top document. At each page load the shell's one `eval` (the state announcement) gives the
//! top page a per-start random value made in Rust (nothing from the page); every request must carry the current value and one without it is refused. A cross-origin frame cannot read the top page's state; the
//! web app renders no frame at all today. The value never goes into a log.
//!
//! Nothing else is a request: no other verb, no other query name, no repeated name, no fragment, no percent-escape, nothing but printable ASCII, at most `MAX_URL` bytes. A link that does not parse, or that is not
//! allowed, is refused with a fixed word and COUNTED (`Refusals`): never logged one by one, at most one summary line every 10 s (a flood of navigations must not become a flood of file writes). The answer goes the
//! other way by `eval` into the page: a script built here, only from the fixed state words and the nonce, so no text of the page ever reaches `eval`. Pure functions and two small counters: no tauri, no process.

use std::time::{Duration, Instant};

/// The scheme and colon that mark a request.
pub const PREFIX: &str = "crewhub-app:";
/// A request is short; anything longer is refused before it is looked at.
const MAX_URL: usize = 160;
/// The longest tag (a ticket ref such as `CL-453`, or an action id such as `aa_` and 12 letters).
const MAX_TAG: usize = 40;

/// The kinds the server marks an event with (`NOTIFY_TYPES` in `contracts/notifications.py`).
pub const KINDS: [&str; 11] = [
    "mention",
    "waiting_on_me",
    "new_ticket",
    "comment_on_mine",
    "status_mine",
    "agent_done_question",
    "watchdog",
    "coordinator_blocked",
    "access_restriction",
    "agent_action_ambiguous",
    "agent_action_expired",
];

/// The words the shell tells the page about the permission. `unavailable` = this build or this app cannot post (no native backend, or macOS gives an unsigned app no prompt): the page shows its "not available
/// yet" card. `not_asked`, `authorized`, `provisional` (quiet) and `denied` come from macOS.
pub const STATES: [&str; 5] = ["unavailable", "not_asked", "authorized", "provisional", "denied"];

/// The fixed words of a notification's body, by kind (the shell builds the text itself; nothing of the page is in it).
pub fn label(kind: &str) -> &'static str {
    match kind {
        "mention" => "You were mentioned",
        "waiting_on_me" => "Waiting on you",
        "new_ticket" => "Assigned to you",
        "comment_on_mine" => "New comment",
        "status_mine" => "Status changed",
        "agent_done_question" => "Agent update",
        "watchdog" => "Stalled agent",
        "coordinator_blocked" => "Coordinator waiting for input",
        "access_restriction" => "Access restriction changed",
        "agent_action_ambiguous" => "Needs a person: the restart outcome is unknown",
        "agent_action_expired" => "An agent action expired",
        _ => "Something needs you",
    }
}

/// The nonce is 16 random bytes as 32 lower-case hex characters.
const NONCE_LEN: usize = 32;

/// A request the page may make.
#[derive(Debug, PartialEq, Eq)]
pub enum Request {
    State,
    Ask,
    Test,
    /// The tag is checked here and not carried yet: it is the page's handle for the click, which comes with the native backend.
    Notify { kind: &'static str },
}

impl Request {
    /// The fixed word for the log line (never the tag).
    pub fn verb(&self) -> &'static str {
        match self {
            Request::State => "state",
            Request::Ask => "ask",
            Request::Test => "test",
            Request::Notify { .. } => "notify",
        }
    }
}

/// A request as parsed: what it asks, and the nonce it carries (to be compared with the current one by `decide`).
#[derive(Debug, PartialEq, Eq)]
pub struct Parsed {
    pub request: Request,
    pub nonce: String,
}

/// `None`: not a request at all (any other link). `Some(Err(word))`: ours but refused, with a fixed word. `Some(Ok(parsed))`: a request with a well-formed nonce.
pub fn parse(url: &str) -> Option<Result<Parsed, &'static str>> {
    let rest = url.strip_prefix(PREFIX)?;
    Some(parse_rest(url, rest))
}

fn parse_rest(url: &str, rest: &str) -> Result<Parsed, &'static str> {
    if url.len() > MAX_URL {
        return Err("too-long");
    }
    if url.contains('#') {
        return Err("fragment");
    }
    if !url.bytes().all(|b| b.is_ascii_graphic()) || url.contains('%') {
        return Err("bad-character");
    }
    let (verb, query) = rest.split_once('?').ok_or(if matches!(rest, "state" | "ask" | "test" | "notify") { "bad-query" } else { "unknown-verb" })?;
    if !matches!(verb, "state" | "ask" | "test" | "notify") {
        return Err("unknown-verb");
    }
    let (mut kind, mut tag, mut nonce) = (None, None, None);
    for pair in query.split('&') {
        let (name, value) = pair.split_once('=').ok_or("bad-query")?;
        match name {
            "k" if verb == "notify" && kind.is_none() => kind = Some(value),
            "t" if verb == "notify" && tag.is_none() => tag = Some(value),
            "n" if nonce.is_none() => nonce = Some(value),
            _ => return Err("bad-query"),
        }
    }
    let nonce = nonce.filter(|n| is_nonce(n)).ok_or("bad-nonce")?.to_string();
    let request = match verb {
        "state" => Request::State,
        "ask" => Request::Ask,
        "test" => Request::Test,
        _ => {
            let kind = KINDS.iter().copied().find(|known| Some(*known) == kind).ok_or("bad-kind")?;
            tag.filter(|tag| is_tag(tag)).ok_or("bad-tag")?;
            Request::Notify { kind }
        }
    };
    Ok(Parsed { request, nonce })
}

fn is_nonce(nonce: &str) -> bool {
    nonce.len() == NONCE_LEN && nonce.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// A tag is letters, digits, `_` and `-`, 1 to `MAX_TAG` of them: enough for a ticket ref and an action id, and nothing that could be a quote, a slash or markup.
fn is_tag(tag: &str) -> bool {
    !tag.is_empty() && tag.len() <= MAX_TAG && tag.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

/// The script that tells the page the permission state and the current nonce; None unless `word` is one of `STATES` and `nonce` is well-formed.
pub fn state_script(word: &str, nonce: &str) -> Option<String> {
    (STATES.contains(&word) && is_nonce(nonce)).then(|| format!("window.__crewhubApp&&window.__crewhubApp('state','{word}','{nonce}')"))
}

/// The nonce compared in constant time: after the exact-length check every byte is looked at, whatever the first difference (a fold of the xor), so how long the comparison takes says nothing about how much matched.
fn nonce_matches(current: Option<&str>, given: &str) -> bool {
    let Some(current) = current else { return false };
    current.len() == given.len() && current.bytes().zip(given.bytes()).fold(0u8, |difference, (a, b)| difference | (a ^ b)) == 0
}

/// The decision about one request, in this order: the SOURCE (the window shows the engine's own page), then the request must have parsed, then its NONCE must be the current one, then the RATE; the first
/// that fails is the fixed word. A request that does not parse or has the wrong nonce costs no token, so a flood of garbage cannot starve the real page. Pure: the caller does the I/O.
pub fn decide(source_is_engine_page: bool, parsed: Result<Parsed, &'static str>, current_nonce: Option<&str>, limit: &mut RateLimit, now: Instant) -> Result<Request, &'static str> {
    if !source_is_engine_page {
        return Err("source");
    }
    let parsed = parsed?;
    if !nonce_matches(current_nonce, &parsed.nonce) {
        return Err("nonce");
    }
    if !limit.allow(now) {
        return Err("too-many");
    }
    Ok(parsed.request)
}

/// Refused requests are COUNTED, never logged one by one: `refused` returns a summary (how many, over how long) at most once every `SUMMARY_EVERY`, the first refusal at once.
pub struct Refusals {
    count: u64,
    since: Option<Instant>,
    last_summary: Option<Instant>,
}

const SUMMARY_EVERY: Duration = Duration::from_secs(10);

impl Refusals {
    pub const fn new() -> Self {
        Refusals { count: 0, since: None, last_summary: None }
    }

    /// One more refused request: Some((how many since the last summary, seconds since the first of them)) when a summary line is due.
    pub fn refused(&mut self, now: Instant) -> Option<(u64, u64)> {
        self.count += 1;
        let since = *self.since.get_or_insert(now);
        if self.last_summary.is_some_and(|last| now.saturating_duration_since(last) < SUMMARY_EVERY) {
            return None;
        }
        let summary = (self.count, now.saturating_duration_since(since).as_secs());
        self.count = 0;
        self.since = None;
        self.last_summary = Some(now);
        Some(summary)
    }
}

/// At most `BURST` requests at once and one more every `REFILL`: a page that loops cannot flood the person with notifications.
pub struct RateLimit {
    tokens: u32,
    last: Option<Instant>,
}

const BURST: u32 = 5;
const REFILL: Duration = Duration::from_millis(500);

impl RateLimit {
    pub const fn new() -> Self {
        RateLimit { tokens: BURST, last: None }
    }

    /// Takes one token if there is one.
    pub fn allow(&mut self, now: Instant) -> bool {
        if let Some(last) = self.last {
            let earned = (now.saturating_duration_since(last).as_millis() / REFILL.as_millis()) as u32;
            if earned > 0 {
                self.tokens = (self.tokens + earned).min(BURST);
                self.last = Some(last + REFILL * earned);
            }
        } else {
            self.last = Some(now);
        }
        if self.tokens == 0 {
            return false;
        }
        self.tokens -= 1;
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const N: &str = "0123456789abcdef0123456789abcdef";

    fn ok(url: &str) -> Request {
        parse(url).expect("ours").expect("valid").request
    }

    fn refused(url: &str) -> &'static str {
        parse(url).expect("ours").expect_err("refused")
    }

    #[test]
    fn only_the_reserved_scheme_is_ours() {
        assert!(parse("https://example.com/").is_none());
        assert!(parse("http://127.0.0.1:8091/").is_none());
        assert!(parse("crewhub-lab-x://z").is_none());
        assert!(parse("crewhub-app").is_none(), "no colon: not ours");
        assert!(parse("CREWHUB-APP:state").is_none(), "the webview lower-cases the scheme; anything else is not ours");
    }

    #[test]
    fn the_four_verbs_parse_with_their_nonce_and_nothing_else_does() {
        assert_eq!(ok(&format!("crewhub-app:state?n={N}")), Request::State);
        assert_eq!(ok(&format!("crewhub-app:ask?n={N}")), Request::Ask);
        assert_eq!(ok(&format!("crewhub-app:test?n={N}")), Request::Test);
        assert_eq!(ok(&format!("crewhub-app:notify?k=new_ticket&t=CL-453&n={N}")), Request::Notify { kind: "new_ticket" });
        assert_eq!(ok(&format!("crewhub-app:notify?n={N}&t=aa_0123456789AB&k=agent_action_expired")), Request::Notify { kind: "agent_action_expired" });
        assert_eq!(parse(&format!("crewhub-app:ask?n={N}")).unwrap().unwrap().nonce, N);
        for (url, why) in [
            ("crewhub-app:".to_string(), "unknown-verb"),
            (format!("crewhub-app:quit?n={N}"), "unknown-verb"),
            (format!("crewhub-app:Notify?k=mention&t=CL-1&n={N}"), "unknown-verb"),
            (format!("crewhub-app://notify?n={N}"), "unknown-verb"),
            (format!("crewhub-app:/state?n={N}"), "unknown-verb"),
            ("crewhub-app:state".to_string(), "bad-query"),
            ("crewhub-app:ask?".to_string(), "bad-query"),
            (format!("crewhub-app:state?x=1&n={N}"), "bad-query"),
            (format!("crewhub-app:state?k=mention&n={N}"), "bad-query"),
            (format!("crewhub-app:test?t=CL-1&n={N}"), "bad-query"),
            (format!("crewhub-app:notify?n={N}"), "bad-kind"),
            (format!("crewhub-app:ask?n={N}&n={N}"), "bad-query"),
        ] {
            assert_eq!(refused(&url), why, "{url}");
        }
    }

    #[test]
    fn the_nonce_is_exactly_32_lower_case_hex_characters() {
        for bad in ["", "0123", "0123456789ABCDEF0123456789ABCDEF", "0123456789abcdef0123456789abcdeg", "0123456789abcdef0123456789abcdef0", "0123456789abcdef-123456789abcdef"] {
            assert_eq!(refused(&format!("crewhub-app:state?n={bad}")), "bad-nonce", "{bad}");
        }
        assert_eq!(refused(&format!("crewhub-app:notify?k=mention&t=CL-1")), "bad-nonce", "no n at all");
    }

    #[test]
    fn owner_notices_use_fixed_words_without_page_content() {
        for (kind, tag, body) in [
            ("access_restriction", "restriction-1", "Access restriction changed"),
            ("coordinator_blocked", "lv_0123456789AB", "Coordinator waiting for input"),
        ] {
            assert_eq!(ok(&format!("crewhub-app:notify?k={kind}&t={tag}&n={N}")), Request::Notify { kind });
            assert_eq!(label(kind), body);
        }
    }

    #[test]
    fn the_notify_query_is_exactly_a_known_kind_and_a_plain_tag() {
        for kind in KINDS {
            assert_eq!(ok(&format!("crewhub-app:notify?k={kind}&t=CL-1&n={N}")), Request::Notify { kind });
        }
        for (query, why) in [
            ("k=other&t=CL-1", "bad-kind"),
            ("t=CL-1", "bad-kind"),
            ("k=mention", "bad-tag"),
            ("k=mention&t=", "bad-tag"),
            ("k=mention&t=a.b", "bad-tag"),
            ("k=mention&t=a/b", "bad-tag"),
            ("k=mention&t=a'b", "bad-tag"),
            ("k=mention&k=watchdog&t=CL-1", "bad-query"),
            ("k=mention&t=CL-1&t=CL-2", "bad-query"),
            ("k=mention&t=CL-1&title=x", "bad-query"),
            ("k=mention&t=CL-1&", "bad-query"),
            ("k&t=CL-1", "bad-query"),
        ] {
            assert_eq!(refused(&format!("crewhub-app:notify?{query}&n={N}")), why, "{query}");
        }
        let long_tag = "A".repeat(MAX_TAG + 1);
        assert_eq!(refused(&format!("crewhub-app:notify?k=mention&t={long_tag}&n={N}")), "bad-tag");
        assert_eq!(ok(&format!("crewhub-app:notify?k=mention&t={}&n={N}", "A".repeat(MAX_TAG))), Request::Notify { kind: "mention" });
    }

    #[test]
    fn a_fragment_an_escape_a_space_a_control_or_a_long_link_is_refused_before_anything_else() {
        assert_eq!(refused(&format!("crewhub-app:state?n={N}#x")), "fragment");
        assert_eq!(refused(&format!("crewhub-app:notify?k=mention&t=CL-1&n={N}#x")), "fragment");
        assert_eq!(refused(&format!("crewhub-app:notify?k=mention&t=CL%2D1&n={N}")), "bad-character");
        assert_eq!(refused(&format!("crewhub-app:notify?k=mention&t=CL 1&n={N}")), "bad-character");
        assert_eq!(refused(&format!("crewhub-app:notify?k=mention&t=CL-1&n={N}\n")), "bad-character");
        assert_eq!(refused(&format!("crewhub-app:notify?k=mention&t=CL-é&n={N}")), "bad-character");
        let long = format!("crewhub-app:notify?k=mention&t=CL-1&n={N}&{}", "x".repeat(MAX_URL));
        assert_eq!(refused(&long), "too-long");
    }

    #[test]
    fn the_script_is_built_only_from_the_fixed_words_and_a_well_formed_nonce() {
        for word in STATES {
            let script = state_script(word, N).expect(word);
            assert_eq!(script, format!("window.__crewhubApp&&window.__crewhubApp('state','{word}','{N}')"));
            assert!(!script.contains('"') && !script.contains("dispatchEvent"));
        }
        assert!(state_script("granted", N).is_none() && state_script("", N).is_none() && state_script("authorized'});alert(1);//", N).is_none());
        assert!(state_script("authorized", "").is_none() && state_script("authorized", "x'});alert(1);//").is_none() && state_script("authorized", &N.to_uppercase()).is_none());
    }

    fn valid() -> Result<Parsed, &'static str> {
        parse(&format!("crewhub-app:notify?k=mention&t=CL-1&n={N}")).unwrap()
    }

    #[test]
    fn a_request_is_decided_by_source_then_nonce_then_rate_and_a_refusal_costs_no_token() {
        let now = Instant::now();
        let mut limit = RateLimit::new();
        assert_eq!(decide(true, valid(), Some(N), &mut limit, now), Ok(Request::Notify { kind: "mention" }));
        // a wrong source is refused first, whatever else is wrong or right
        assert_eq!(decide(false, valid(), Some(N), &mut limit, now), Err("source"));
        assert_eq!(decide(false, Err("unknown-verb"), None, &mut limit, now), Err("source"));
        // a request that did not parse is refused with its own word; the wrong nonce, and no nonce made yet, are refused
        assert_eq!(decide(true, Err("unknown-verb"), Some(N), &mut limit, now), Err("unknown-verb"));
        assert_eq!(decide(true, valid(), Some("ffffffffffffffffffffffffffffffff"), &mut limit, now), Err("nonce"));
        assert_eq!(decide(true, valid(), None, &mut limit, now), Err("nonce"), "no nonce was made: fail closed");
        // none of those used a token: the burst is still 4 after the first accepted one
        let granted = (0..20).filter(|_| decide(true, valid(), Some(N), &mut limit, now).is_ok()).count();
        assert_eq!(granted, BURST as usize - 1);
        assert_eq!(decide(true, valid(), Some(N), &mut limit, now), Err("too-many"));
        assert_eq!(decide(true, valid(), Some(N), &mut limit, now + Duration::from_millis(500)), Ok(Request::Notify { kind: "mention" }));
    }

    #[test]
    fn a_nonce_that_differs_in_one_byte_anywhere_or_in_length_is_refused() {
        let now = Instant::now();
        let mut limit = RateLimit::new();
        let with = |nonce: &str| parse(&format!("crewhub-app:ask?n={nonce}")).unwrap();
        assert_eq!(decide(true, with(N), Some(N), &mut limit, now), Ok(Request::Ask));
        let mut first = N.to_string();
        first.replace_range(0..1, "f");
        let mut last = N.to_string();
        last.replace_range(NONCE_LEN - 1..NONCE_LEN, "0");
        assert_ne!(first, N);
        assert_ne!(last, N);
        assert_eq!(decide(true, with(&first), Some(N), &mut limit, now), Err("nonce"), "the first byte differs");
        assert_eq!(decide(true, with(&last), Some(N), &mut limit, now), Err("nonce"), "the last byte differs");
        assert!(!nonce_matches(Some(N), &N[..NONCE_LEN - 1]) && !nonce_matches(Some(&N[..NONCE_LEN - 1]), N), "a different length");
        assert!(nonce_matches(Some(N), N) && !nonce_matches(None, N));
    }

    #[test]
    fn every_kind_has_its_own_fixed_words_and_an_unknown_one_a_neutral_sentence() {
        let mut seen = std::collections::HashSet::new();
        for kind in KINDS {
            let words = label(kind);
            assert!(!words.is_empty() && words.len() <= 120 && words != label("nothing"), "{kind}");
            assert!(words.bytes().all(|b| b.is_ascii_graphic() || b == b' '), "{kind}");
            assert!(seen.insert(words), "two kinds share the words {words}");
        }
        assert_eq!(label("nothing"), "Something needs you");
    }

    #[test]
    fn a_flood_of_refusals_makes_one_summary_every_ten_seconds_and_the_first_one_at_once() {
        let start = Instant::now();
        let mut refusals = Refusals::new();
        assert_eq!(refusals.refused(start), Some((1, 0)), "the first refusal says so");
        for ms in 0..500u64 {
            assert_eq!(refusals.refused(start + Duration::from_millis(ms * 10)), None, "within ten seconds of the last summary");
        }
        let later = start + Duration::from_secs(10);
        assert_eq!(refusals.refused(later), Some((501, 10)), "500 counted since the summary, plus this one");
        assert_eq!(refusals.refused(later + Duration::from_secs(1)), None);
        assert_eq!(refusals.refused(later + Duration::from_secs(10)), Some((2, 9)));
    }

    #[test]
    fn a_page_that_loops_gets_a_burst_and_then_one_request_per_half_second() {
        let start = Instant::now();
        let mut limit = RateLimit::new();
        let granted = (0..20).filter(|_| limit.allow(start)).count();
        assert_eq!(granted, BURST as usize);
        assert!(!limit.allow(start + Duration::from_millis(400)), "not yet");
        assert!(limit.allow(start + Duration::from_millis(500)), "one token earned");
        assert!(!limit.allow(start + Duration::from_millis(500)));
        assert!(limit.allow(start + Duration::from_millis(1000)));
        // a long pause refills to the burst and no further
        let later = start + Duration::from_secs(60);
        assert_eq!((0..20).filter(|_| limit.allow(later)).count(), BURST as usize);
    }
}
