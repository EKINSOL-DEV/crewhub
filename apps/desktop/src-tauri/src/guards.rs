//! Text guards over the shell's own source and config (compiled only for `cargo test`, with or without the features): what the code must keep true, read as
//! text, because a mistake here would not show as a failing behaviour.

use crate::{panic_line, CLAIM, DATA_FOR_PANIC};

const SOURCES: [(&str, &str); 16] = [
    ("main.rs", include_str!("main.rs")),
    ("sidecar.rs", include_str!("sidecar.rs")),
    ("updateflow.rs", include_str!("updateflow.rs")),
    ("datadir.rs", include_str!("datadir.rs")),
    ("instance.rs", include_str!("instance.rs")),
    ("labguard.rs", include_str!("labguard.rs")),
    ("settings.rs", include_str!("settings.rs")),
    ("stack.rs", include_str!("stack.rs")),
    ("proof.rs", include_str!("proof.rs")),
    ("updater.rs", include_str!("updater.rs")),
    ("labknobs.rs", include_str!("labknobs.rs")),
    ("hold.rs", include_str!("hold.rs")),
    ("links.rs", include_str!("links.rs")),
    ("logscrub.rs", include_str!("logscrub.rs")),
    ("apprequest.rs", include_str!("apprequest.rs")),
    ("notify.rs", include_str!("notify.rs")),
];

/// CL-322: the inventory reads EVERY compiled source file: a new `.rs` file in src/ that is not in SOURCES (and so never scanned for a spawn or a signal) fails here. guards.rs itself holds the
/// scanned texts as strings and is the one file left out.
#[test]
fn the_spawn_inventory_reads_every_source_file() {
    let mut on_disk: Vec<String> = std::fs::read_dir(concat!(env!("CARGO_MANIFEST_DIR"), "/src"))
        .unwrap()
        .filter_map(|entry| entry.ok()?.file_name().into_string().ok())
        .filter(|name| name.ends_with(".rs") && name != "guards.rs")
        .collect();
    on_disk.sort();
    let mut listed: Vec<String> = SOURCES.iter().map(|(name, _)| name.to_string()).collect();
    listed.sort();
    assert_eq!(on_disk, listed, "a source file is not in SOURCES (or SOURCES names one that is gone)");
}

/// CL-324 / CL-359: the one-instance decision is the LOCK in the claimed data folder; "show" travels through a FIFO in the same folder. Nothing is in /tmp, no path limit applies, no program is started (no spawn
/// site in instance.rs), the plugin whose socket is `/tmp/<identifier>_si.sock` is not registered, and every name is opened relative to the folder's descriptor without following a link.
#[test]
fn the_single_instance_is_a_lock_and_a_fifo_in_the_data_folder_and_nothing_else() {
    let main = include_str!("main.rs");
    assert!(!main.contains(&["tauri_plugin_", "single_instance"].concat()), "the single-instance plugin (a /tmp socket) is registered again");
    let instance = include_str!("instance.rs");
    let code = instance.split("#[cfg(test)]\nmod tests").next().unwrap_or(instance);
    for forbidden in ["/tmp", "temp_dir", "TMPDIR", "UnixListener", "UnixStream", "bind(", "Command::new(", "std::env::var(", "MAX_PATH_BYTES", "libc::mkfifo(", "data.join", "std::path::Path"] {
        assert!(!code.contains(forbidden), "instance.rs names {forbidden}");
    }
    assert!(code.contains("datadir::lock_file_in(dir)") && code.contains("datadir::INSTANCE_FIFO"), "the lock and the FIFO are not inside the claimed data folder");
    assert!(code.contains("LOCK_EX | libc::LOCK_NB") && code.contains("O_NOFOLLOW"), "the lock is not an exclusive, non-blocking flock on a file opened without following a link");
    assert!(code.matches("libc::O_NOFOLLOW").count() >= 3 && code.contains("AT_SYMLINK_NOFOLLOW"), "a FIFO name is opened or looked at following a link");
    assert!(code.contains("libc::O_WRONLY | libc::O_NONBLOCK"), "the second launch could wait for a reader");
    assert!(code.contains("libc::mkfifoat(") && code.contains("dlsym") && !code.contains("fn mkfifoat"), "the FIFO is not made by mkfifoat relative to the folder (looked up at runtime on macOS, never linked statically)");
    assert!(code.contains("SHOW_EVERY") && code.contains("last_shown"), "the reader does not coalesce its window shows");
}

/// No capability for the window, no global Tauri API, no insecure transport in the real config, the install call marked UNPROVEN, and the schema override
/// never set by the shell (D5).
#[test]
fn the_window_gets_nothing_and_the_real_config_has_no_lab_transport() {
    let capability: serde_json::Value = serde_json::from_str(include_str!("../capabilities/default.json")).unwrap();
    assert_eq!(capability["permissions"], serde_json::json!([]));
    let config = include_str!("../tauri.conf.json");
    assert!(!config.contains("withGlobalTauri") && !config.contains("dangerousInsecureTransportProtocol"));
    assert!(include_str!("updateflow.rs").contains("UNPROVEN: an update that the app itself downloads"));
    for (name, text) in SOURCES {
        assert!(!text.contains(&["CHL_ALLOW_", "NEWER_SCHEMA"].concat()), "{name}");
        assert!(!text.contains(&["tauri_plugin_", "dialog"].concat()), "{name}");
    }
}

/// The lab's knobs exist only behind the feature `lab`: the shell's files name none of them (they call labknobs, which is declared only under the feature),
/// and every knob is read in labknobs.rs. Every use of labknobs is the item right under a feature gate, or inside a block such an item opens (braces are
/// counted per line).
#[test]
fn the_lab_knobs_are_compiled_in_only_with_the_feature_lab() {
    let knobs = include_str!("labknobs.rs");
    assert!(include_str!("main.rs").contains("#[cfg(feature = \"lab\")]\nmod labknobs;"));
    let names = [
        "CHL_APP_EXIT_AFTER_S", "CHL_TEST_RESTART_AFTER_S", "CHL_TEST_HOLD_BEFORE_SETUP_S", "CHL_TEST_PROVISION_HOLD_S", "CHL_UPDATE_ANSWER",
        "CHL_UPDATE_FIRST_CHECK_S", "CHL_UPDATE_TEST_MENU_AT", "CHL_UPDATE_DOWNLOAD_TIMEOUT_S", "CHL_UPDATE_PERIOD_S", "CHL_UPDATE_TEST_RACE",
        "CHL_UPDATE_TEST_PANIC_AT", "CHL_UPDATE_TEST_EXIT_AT", "CHL_TEST_BIND_DELAY_S", "CHL_TEST_HELPER_HANG", "CHL_TEST_HELPER_DEADLINE_S",
        "CHL_TEST_QUIT_DURING_HELPER", "CHL_TEST_PAUSE_BEFORE_SPAWN", "CHL_TEST_PROOF_PORT", "CHL_TEST_PROOF_RECHECK_AFTER_S", "CHL_TEST_OTHER_PORT_AFTER_S", "CHL_TEST_LINKS", "CHL_TEST_TRUST_PROGRAM", "CHL_TEST_NATIVE_NOTIFY",
        // CL-248 Q2: the lab's stub release for "Install Claude Code": read only in labknobs.rs, named in no other file
        "CHL_TEST_CLAUDE_RELEASE_BASE", "CHL_TEST_CLAUDE_RELEASE_KEY", "CHL_TEST_CLAUDE_RELEASE_TEAM_ID", "CHL_TEST_CLAUDE_RELEASE_CODESIGN",
    ];
    for name in names {
        assert!(knobs.contains(&format!("\"{name}\"")), "{name} is not read in labknobs.rs");
        for (file, text) in SOURCES {
            if file == "labknobs.rs" {
                continue; // CL-322: the knobs' own file is where every one of them is read (asserted above): it is in SOURCES for the spawn inventory only
            }
            assert!(!text.contains(name), "{name} is named in {file}");
        }
    }
    for (file, text) in [("main.rs", include_str!("main.rs")), ("updateflow.rs", include_str!("updateflow.rs"))] {
        let (mut depth, mut gates, mut pending) = (0i32, Vec::<i32>::new(), false);
        for (at, line) in text.lines().enumerate() {
            if line.trim() == "#[cfg(feature = \"lab\")]" {
                pending = true;
                continue;
            }
            if line.contains("labknobs::") {
                assert!(pending || !gates.is_empty(), "{file}:{} uses labknobs outside the feature gate", at + 1);
            }
            let (opens, closes) = (line.matches('{').count() as i32, line.matches('}').count() as i32);
            if pending && opens > closes {
                gates.push(depth);
            }
            pending = false;
            depth += opens - closes;
            while gates.last().is_some_and(|&d| depth <= d) {
                gates.pop();
            }
        }
    }
}

/// THE STACK LOCK BY CONSTRUCTION (TASK-4 section 3 point 3, step A3-6). Every place in the shell's source that STARTS a process (`Command::new(`, and the
/// real spawn: `.spawn()`, `.output()`, `.status()`) or SIGNALS one (`libc::kill(`, `.kill()`) must be inside a function whose signature takes a
/// `StackToken`, or be one of the named exceptions, each with its reason. What it matches: those texts in the source files, outside their `#[cfg(test)]`
/// modules; the enclosing function is the nearest line above that starts with `fn ` or `pub fn ` (after indentation), and its signature runs to the line
/// that ends with `{`. Returns (every site seen as "file:function", every violation).
const EXCEPTIONS: [(&str, &str); 6] = [
    ("stop_helper_at_exit", "the exit road (TASK-4 step A2): the helper that runs is ended by its pid, which its owner does not reap while this holds the lock"),
    ("open_in_browser", "opens an http or https link of an outside origin in the person's browser with /usr/bin/open (links.rs decides): not a process of the stack"),
    ("build_menu", "the menu's 'Show the log folder' opens the folder with /usr/bin/open: not a process of the stack"),
    ("keep_previous", "ditto copies the running bundle (feature updater), while the update session holds the token: not a process of the stack"),
    ("spawn_child", "the ONE way the shell starts a process (CL-321): `command.spawn()` under the spawn lock; every caller of it takes the token or is one of the exceptions above"),
    ("terminate", "the signal itself: called only by stop_for (takes the token), stop_at_exit (the exit road) and a start section (holds the token)"),
];
const SITES: [&str; 6] = ["Command::new(", ".spawn()", ".output()", ".status()", "libc::kill(", ".kill()"];

fn spawn_sites(file: &str, text: &str) -> (Vec<String>, Vec<String>) {
    let code = text.split("#[cfg(test)]\nmod tests").next().unwrap_or(text);
    let lines: Vec<&str> = code.lines().collect();
    let (mut seen, mut bad) = (Vec::new(), Vec::new());
    for (at, line) in lines.iter().enumerate() {
        if line.trim_start().starts_with("//") {
            continue; // a comment (also a doc comment) may NAME `command.spawn()`; it starts nothing (TASK-28b)
        }
        if !SITES.iter().any(|site| line.contains(site)) {
            continue;
        }
        let start = (0..at).rev().find(|&i| {
            let t = lines[i].trim_start();
            t.starts_with("fn ") || t.starts_with("pub fn ")
        });
        let Some(start) = start else {
            bad.push(format!("{file}:{} outside any function", at + 1));
            continue;
        };
        let name = lines[start].trim_start().trim_start_matches("pub ").trim_start_matches("fn ").split(['(', '<']).next().unwrap_or("").to_string();
        let end = (start..lines.len()).find(|&i| lines[i].trim_end().ends_with('{')).unwrap_or(start);
        let signature = lines[start..=end].join(" ");
        if !(signature.contains("StackToken") || EXCEPTIONS.iter().any(|(n, _)| *n == name)) {
            bad.push(format!("{file}:{} in `{name}`", at + 1));
        }
        seen.push(format!("{file}:{name}"));
    }
    (seen, bad)
}

#[test]
fn every_process_start_and_stop_takes_the_stack_token_or_is_a_named_exception() {
    let (mut seen, mut bad) = (Vec::new(), Vec::new());
    for (file, text) in SOURCES {
        let (s, b) = spawn_sites(file, text);
        seen.extend(s);
        bad.extend(b);
    }
    assert!(bad.is_empty(), "a process is started or stopped without the StackToken and outside the named exceptions: {bad:?}");
    // the sites this guard must see today (the real spawns, A3-6): a new one makes it fail above unless it takes the token
    for must in ["sidecar.rs:spawn", "sidecar.rs:spawn_supervisor", "sidecar.rs:run_mode", "sidecar.rs:helper_command", "sidecar.rs:spawn_copy", "sidecar.rs:terminate", "sidecar.rs:stop_helper_at_exit"] {
        assert!(seen.iter().any(|s| s == must), "the guard did not see {must}: {seen:?}");
    }
    // and it does catch one: a planted token-less spawn in a token-less function
    let planted = "fn sneaky(binary: &Path) -> Option<Child> {\n    let mut command = make(binary);\n    command.spawn().ok()\n}\n";
    let (_, caught) = spawn_sites("planted.rs", planted);
    assert_eq!(caught, ["planted.rs:3 in `sneaky`"], "the guard must fail on a token-less .spawn()");
    // a comment that names a spawn is not a site, and the same text as code still is
    let commented = "pub fn fork_guard() -> ForkGuard {\n    ForkGuard\n}\n\n/// The ONE way the shell starts a process: `command.spawn()` under the spawn lock.\n// and `.output()`, `.status()`, `Command::new(` and `libc::kill(`\npub fn start_it(command: &mut Command) -> Child {\n    command.spawn()\n}\n";
    let (seen, caught) = spawn_sites("commented.rs", commented);
    assert_eq!(seen, ["commented.rs:start_it"], "only the real spawn counts, and not as a site of fork_guard");
    assert_eq!(caught, ["commented.rs:8 in `start_it`"], "the real spawn in a function that is no exception is still caught");
}

/// TASK-4 section 6 point 3: a panic in a thread that HOLDS `CLAIM` (inside a `with_claim` closure) must not hang in the panic hook; the thread unwinds and
/// the test ends within 5 s.
#[test]
fn a_panic_while_the_claim_is_held_does_not_hang_in_the_hook() {
    let _ = DATA_FOR_PANIC.set(std::env::temp_dir().join("guards-panic-data"));
    let before = std::panic::take_hook();
    std::panic::set_hook(Box::new(panic_line));
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let joined = std::thread::spawn(|| {
            let _held = CLAIM.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
            panic!("a panic inside a with_claim closure");
        })
        .join();
        let _ = tx.send(joined.is_err());
    });
    let ended = rx.recv_timeout(std::time::Duration::from_secs(5));
    std::panic::set_hook(before);
    assert_eq!(ended, Ok(true), "the panicking thread did not unwind within 5 s (the hook hung on CLAIM)");
}

/// CL-333: the decision of `engine_proven` asks whether the port is the CURRENT one and whether the app HOLDS it before it asks any program for a proof (the behaviour is also a unit test in main.rs; this reads
/// the order in the text, so a refactor cannot move the question behind the proof).
#[test]
fn the_engine_check_asks_whether_the_port_is_held_before_any_proof() {
    let main = include_str!("main.rs");
    let body = main.split("fn check_engine(").nth(1).expect("check_engine exists");
    let body = body.split("\nfn watch(").next().unwrap_or(body);
    let current = body.find("port != current").expect("check_engine compares the port with the current one");
    let held = body.find("hold.holds(port)").expect("check_engine reads hold.holds(port)");
    assert!(current < held, "the current-port question comes before the held-port one");
    let verify = body.find("verify(asked, secret)").expect("check_engine asks for the proof");
    assert!(held < verify, "the proof is asked before the held-port question");
}

/// the coordinator, 15 October: the release bundle holds NOTHING of the lab's port knob. The release search (`build-app.sh`, `mac-lab/phase1/m10b-bundle.sh`) looks for every needle of
/// `scripts/release-needles.txt` in the release and requires NOT FOUND: the knob's variable name is in that list (one place), and it is read only in labknobs.rs (the test above), which
/// exists only with the feature `lab`.
#[test]
fn the_port_knob_is_a_needle_of_the_release_search_and_acts_only_inside_the_lab() {
    let needles = include_str!("../../scripts/release-needles.txt");
    assert!(needles.lines().any(|l| l == "lab\tCHL_TEST_OTHER_PORT_AFTER_S"), "the release search does not look for the port knob");
    let main = include_str!("main.rs");
    let at = main.find("labknobs::other_port_after()").expect("main.rs uses the port knob");
    let near: String = main[at..].chars().take(900).collect();
    assert!(near.contains("labguard::holds_now("), "the port knob does not re-check the lab's boundary where it acts");
    assert!(near.find("labguard::holds_now(").unwrap() < near.find("use_another_port(").unwrap(), "the boundary is checked after the port is moved");
}

/// CL-417: links. The policy is exactly `http`/`https` of an outside origin (links.rs `decide`) and nothing else is ever handed to the system opener (mailto, file, data, javascript and custom
/// schemes are refused; the app's own origin is refused for a navigation and a new window alike); the opener is `/usr/bin/open` in `open_in_browser` only, every outside link and every
/// new-window request goes through it, a new window is always denied (never a window of ours), and the URL is passed as `url.as_str()` (no rewriting).
#[test]
fn links_go_to_the_browser_only_as_http_or_https_of_an_outside_origin_and_never_into_a_window_of_ours() {
    let links = include_str!("links.rs");
    let code = links.split("#[cfg(test)]\nmod tests").next().unwrap_or(links);
    assert!(code.contains(r#""http" | "https" if"#) && code.contains("_ => Link::Refuse(\"not-web\")") && code.contains("Link::Refuse(\"own-origin\")"), "links.rs: the decision is not http/https of an outside origin and refuse the rest");
    for forbidden in ["\"mailto\"", "\"file\"", "\"javascript\"", "\"data\"", "\"tauri\" =>", "Command::new(", ".spawn()"] {
        assert!(!code.contains(forbidden), "links.rs names {forbidden}");
    }
    let main = include_str!("main.rs");
    let code = main.split("#[cfg(test)]\nmod tests").next().unwrap_or(main);
    assert_eq!(code.matches("\"/usr/bin/open\"").count(), 2, "the system opener is named outside open_in_browser and the log-folder menu item");
    assert!(code.contains("open.arg(url.as_str())") && !code.contains("open.arg(format!"), "the link is not passed exactly as reported");
    assert!(code.contains("links::decide(url, &|port| port == current || state.hold.holds(port))"), "the navigation and the new window do not share the decision with the held ports");
    assert!(code.contains("NewWindowResponse::Deny") && !code.contains("NewWindowResponse::Allow") && !code.contains("NewWindowResponse::Create"), "a new-window request is not always denied");
    assert!(code.matches("open_in_browser(&").count() == 2, "both the navigation and the new-window handler hand a link to open_in_browser");
}

/// CL-417 (the outside review): the lab's link knob re-checks the lab's boundary right before EACH link it follows, not once at its start.
#[test]
fn the_link_knob_checks_the_lab_boundary_before_every_link() {
    let main = include_str!("main.rs");
    let at = main.find("for url in urls {").expect("the link knob's loop");
    let body = &main[at..];
    let (check, follow) = (body.find("labguard::holds_now(").expect("no boundary check in the loop"), body.find("window.location.assign(").expect("the link is not followed"));
    assert!(check < follow, "the boundary is checked after the link is followed");
}

/// CL-433: every problem page that leaves the engine running (`timeout`, `noproof`, both places) is followed by `until_it_ends`, so an engine that dies behind the page is reaped
/// (`try_wait`) at once and the page says `died`; the lock of the navigation is let go before the wait.
#[test]
fn a_problem_page_over_a_living_engine_keeps_watching_its_exit() {
    let main = include_str!("main.rs");
    let code = main.split("#[cfg(test)]\nmod tests").next().unwrap_or(main);
    let watch = code.split("fn watch(").nth(1).and_then(|rest| rest.split("\n/// What the watcher does in one turn").next()).expect("fn watch");
    assert_eq!(watch.matches("until_it_ends(&app, generation)").count(), 4, "timeout, noproof (twice) and the final wait each watch the exit");
    let at = watch.find("show_problem(&app, \"noproof\")").expect("the second noproof");
    let after = &watch[at..];
    assert!(after.find("drop(_navigation)").unwrap() < after.find("until_it_ends(").unwrap(), "the stack lock is held through the wait");
}

/// CL-435: the signal handler is async-signal-safe (atomics and `_exit` only: no log line, no lock, no format), the first signal becomes a Quit request through `quit` that is kept and asked
/// again until the exit road is entered, and the abrupt end (`QUIESCENT`) is armed only AFTER `stop_children` (the jobs and the engine reaped; the copier is stopped before this function is called)
/// and BEFORE the last thing, the release of the instance lock.
#[test]
fn a_termination_signal_takes_the_quit_road_and_the_handler_does_nothing_unsafe() {
    let main = include_str!("main.rs");
    let code = main.split("#[cfg(test)]\nmod tests").next().unwrap_or(main);
    let handler = code.split("extern \"C\" fn on_signal(").nth(1).and_then(|rest| rest.split("\nfn install_signal_handlers(").next()).expect("on_signal");
    for forbidden in ["note(", "format!", "println!", "eprint", ".lock()", "String", "Vec", "Box"] {
        assert!(!handler.contains(forbidden), "the signal handler names {forbidden}");
    }
    assert!(handler.contains("libc::_exit(") && handler.contains("QUIESCENT.load") && handler.contains("SIGNALLED.store(true"), "the handler: _exit only when quiescent, a flag otherwise");
    let watcher = code.split("fn watch_signals(").nth(1).and_then(|rest| rest.split("\n/// The app is ending").next()).expect("watch_signals");
    assert!(watcher.contains("quit(&app)") && watcher.contains("should_ask_again("), "a signal does not take the same road as Quit, or a refused quit is not asked again");
    assert!(!watcher.contains(".swap(false"), "the request is consumed before the quit started");
    let exit_road = code.split("fn stop_child_at_exit(").nth(1).and_then(|rest| rest.split("\n/// `token` None").next()).expect("stop_child_at_exit");
    assert!(exit_road.contains("{\n    EXITING.store(true"), "the exit road does not mark itself first");
    let stopped = exit_road.find("stop_children(app, None)").expect("the children are stopped");
    let waited = exit_road.find("sidecar::poll_until(").expect("the exit road does not wait for the killed helper to be reaped");
    let armed = exit_road.find("QUIESCENT.store(true").expect("the abrupt end is armed");
    assert!(stopped < waited && waited < armed, "the helper's reap is waited for after the children are stopped and before the abrupt end is armed");
    let released = exit_road.find("instance::release()").expect("the lock is released");
    assert!(stopped < armed && armed < released, "the abrupt end must come after the children are stopped and before the lock is released");
    assert_eq!(code.matches("QUIESCENT.store(true").count(), 1, "the abrupt end is armed in one place only");
    for signal in ["libc::SIGTERM", "libc::SIGHUP", "libc::SIGINT"] {
        assert!(code.contains(signal), "{signal} is not handled");
    }
}

/// CL-439 (outside review round 1): the log FILE is written only by the shell, through its scrub. No child is ever given a file for its stdout or stderr: every `.stdout(` and `.stderr(` in the shell's own code is a PIPE (read by
/// `sidecar::log_pipe` / `drain_capped`, which scrub per line) or /dev/null, never a `File` such as the log. A new `.stderr(file)` anywhere fails here.
#[test]
fn no_child_is_given_the_log_file_for_its_output() {
    for (name, text) in SOURCES {
        let code = text.split("#[cfg(test)]\nmod tests").next().unwrap_or(text);
        for (number, line) in code.lines().enumerate() {
            let line = line.trim_start();
            if line.starts_with("//") {
                continue;
            }
            for call in [".stdout(", ".stderr("] {
                if let Some(at) = line.find(call) {
                    let argument = line[at + call.len()..].trim_start_matches("std::process::");
                    assert!(argument.starts_with("Stdio::piped())") || argument.starts_with("Stdio::null())"), "{name}:{} gives a child something that is not a pipe or /dev/null: {line}", number + 1);
                }
            }
        }
    }
    // the scrub stands in front of every write of a log pipe: in `log_pipe` a LineScrubber feeds the bounded queue, and the writer thread is the ONLY writer of the sink (the file)
    let sidecar = include_str!("sidecar.rs");
    let start = sidecar.find("pub fn log_pipe<").expect("fn log_pipe");
    let body = &sidecar[start..];
    let log_pipe = &body[..body.find("\n}\n").expect("the end of fn log_pipe")];
    assert!(log_pipe.contains("crate::logscrub::LineScrubber::new()") && log_pipe.contains("scrubber.feed("), "log_pipe does not feed the pipe through a LineScrubber");
    assert!(log_pipe.contains("crate::logscrub::Backpressure") && log_pipe.contains("try_send("), "log_pipe does not offer the scrubbed chunks to the bounded queue");
    assert_eq!(log_pipe.matches("sink").count(), 2, "the sink (the file) is named only in the signature and where the writer thread takes it");
    assert_eq!(log_pipe.matches("write_all(").count(), 1, "log_pipe writes to the file in more than one place");
    let (writer_thread, reader_thread) = (log_pipe.find("let writer = std::thread::spawn").expect("the writer thread"), log_pipe.find("let reading = std::thread::spawn").expect("the reader thread"));
    assert!(writer_thread < log_pipe.find("let mut file = sink;").unwrap() && log_pipe.find("write_all(").unwrap() < reader_thread, "the file is written by something other than the writer thread");
    // the helpers' capped captures write through a LogSink too
    assert!(sidecar.contains("crate::logscrub::LogSink::new(err)"), "a helper's stderr is not written through the scrub");
}

/// CL-321 (the coordinator, 20/10): the spawn lock. macOS has no `pipe2`, so between `pipe` and the close-on-exec flag a child started on another thread would inherit the new ends (and std's own error pipe of a spawn has
/// the same window), hence ONE process-wide lock held around the secret pipe's `pipe` + `fcntl` + copies and around EVERY spawn. This reads the text: a process is started only by `spawn_child` (the one
/// `command.spawn()` of the shell, under the lock), no `.output()` and no `.status()` exists, `libc::pipe(` is called only by `cloexec_pipe`, which takes the proof that the lock is held, and each place that
/// starts a process calls `spawn_child`. A plugin's own spawn (the updater's restart, WebKit's helper processes) is not in these files and cannot be covered: the PR names them.
#[test]
fn every_process_is_started_and_every_secret_pipe_is_made_under_the_one_spawn_lock() {
    let counts = |file: &str, needle: &str| {
        let text = SOURCES.iter().find(|(name, _)| *name == file).expect(file).1;
        let code = text.split("#[cfg(test)]\nmod tests").next().unwrap_or(text);
        code.lines().filter(|line| !line.trim_start().starts_with("//")).map(|line| line.matches(needle).count()).sum::<usize>()
    };
    // every word that can start a process, by TOKENS (comments and strings removed, whitespace between tokens irrelevant): each is allowed in a named function with a reason, or the guard fails
    let mut seen = Vec::new();
    for (file, text) in SOURCES {
        if file == "guards.rs" {
            continue;
        }
        let code = text.split("#[cfg(test)]\nmod tests").next().unwrap_or(text);
        let words = spawn_words(code).unwrap_or_else(|why| panic!("{file}: the source could not be read as tokens ({why}): the guard fails closed"));
        for (line, function, word) in words {
            assert!(SPAWN_WORDS_ALLOWED.iter().any(|(f, n, w, _)| *f == file && *n == function && *w == word), "{file}:{line} `{word}` in `{function}` can start a process and is not allowed");
            seen.push((file.to_string(), function, word));
        }
    }
    for (file, function, word, _reason) in SPAWN_WORDS_ALLOWED {
        assert!(seen.iter().any(|(f, n, w)| f == file && n == function && w == word), "a stale allowed entry: {file} {function} {word}");
    }
    let sidecar = include_str!("sidecar.rs");
    let code = sidecar.split("#[cfg(test)]\nmod tests").next().unwrap_or(sidecar);
    assert!(code.contains("    command.spawn()\n}"), "spawn_child is not the one place that spawns");
    let spawn_child = &code[code.find("pub fn spawn_child(").expect("fn spawn_child")..];
    assert!(spawn_child[..spawn_child.find("\n}\n").expect("the end of spawn_child")].contains("let _fork = fork_guard();"), "spawn_child does not take the lock");
    assert!(!spawn_child[..spawn_child.find("\n}\n").expect("the end of spawn_child")].contains("harden"), "spawn_child hardens the command: the secret-pipe test's plain child would pass for the wrong reason");
    assert!(code.contains("fn cloexec_pipe(_held: &ForkGuard)"), "a secret pipe can be made without the proof that the lock is held");
    assert_eq!(counts("sidecar.rs", "spawn_child(&mut command)"), 4, "the engine, the supervisor, the helpers and the copier each start through spawn_child");
    assert_eq!(counts("main.rs", "sidecar::spawn_child(&mut open)"), 2, "the two /usr/bin/open spawns go through spawn_child");
    assert_eq!(counts("updateflow.rs", "sidecar::spawn_child(&mut ditto)"), 1, "ditto starts through spawn_child");
    assert_eq!(counts("sidecar.rs", "fork_guard()"), 3, "the lock is defined once, taken in spawn_child and around the secret pipe, nowhere else");
    // the secret pipe: pipe, flag and both copies happen in ONE block that holds the lock
    let secret = &code[code.find("let held = fork_guard();").expect("the secret section")..];
    let secret = &secret[..secret.find("};").expect("the end of the secret section")];
    assert!(secret.contains("cloexec_pipe(&held)") && secret.contains("high_dup(secret_read.as_raw_fd())") && secret.contains("high_dup(listener.as_raw_fd())"), "the secret pipe or its copies are made outside the lock");
}

// --- spawn inventory begin (std only: it is run as a stand-alone crate on Linux) -------------------------------------------------------------------------------------------------------------------
/// (file, function, word, reason): the words that can start a process, allowed where the shell needs them. The same list and the same algorithm are in `test_desktop_sidecar.py` (the Linux check).
const SPAWN_WORDS_ALLOWED: [(&str, &str, &str, &str); 10] = [
    ("sidecar.rs", "spawn_child", "spawn(", "the ONE raw spawn of the shell, under the spawn lock"),
    ("sidecar.rs", "cloexec_pipe", "pipe(", "the secret pipe, made with the lock's proof in hand"),
    ("main.rs", "start_sidecar", "spawn(", "calls sidecar::spawn, the engine's start function, which starts through spawn_child"),
    ("sidecar.rs", "spawn", "Command::", "builds the engine's command"),
    ("sidecar.rs", "spawn_supervisor", "Command::", "builds the supervisor's command"),
    ("sidecar.rs", "helper_command", "Command::", "builds a helper's command (and the lab's sleep)"),
    ("sidecar.rs", "spawn_copy", "Command::", "builds the copier's command"),
    ("main.rs", "open_in_browser", "Command::", "builds /usr/bin/open, started through spawn_child"),
    ("main.rs", "build_menu", "Command::", "builds /usr/bin/open (logs), started through spawn_child"),
    ("updateflow.rs", "keep_previous", "Command::", "builds /usr/bin/ditto (feature updater), started through spawn_child"),
];

const CALL_WORDS: [&str; 18] = ["spawn", "output", "status", "exec", "shell", "opener", "system", "popen", "fork", "vfork", "forkpty", "pipe", "pipe2", "command", "sidecar", "open_url", "open_path", "open_with"];

fn is_ident_start(c: char) -> bool {
    c.is_ascii_alphabetic() || c == '_'
}

/// (token, line) without comments, strings and character literals. An unterminated one is an Err (the guard fails closed).
fn lex(text: &str) -> Result<Vec<(String, usize)>, String> {
    let chars: Vec<char> = text.chars().collect();
    let (mut tokens, mut i, mut line) = (Vec::new(), 0usize, 1usize);
    let starts = |at: usize, pattern: &str| chars[at..].iter().take(pattern.chars().count()).copied().eq(pattern.chars());
    while i < chars.len() {
        let c = chars[i];
        if c == '\n' {
            line += 1;
            i += 1;
        } else if c.is_whitespace() {
            i += 1;
        } else if starts(i, "//") {
            while i < chars.len() && chars[i] != '\n' {
                i += 1;
            }
        } else if starts(i, "/*") {
            let mut j = i + 2;
            while j < chars.len() && !starts(j, "*/") {
                line += usize::from(chars[j] == '\n');
                j += 1;
            }
            if j >= chars.len() {
                return Err(format!("an unterminated comment at line {line}"));
            }
            i = j + 2;
        } else if (c == 'r' || (c == 'b' && starts(i, "br"))) && {
            let mut j = i + usize::from(c == 'b') + 1;
            while j < chars.len() && chars[j] == '#' {
                j += 1;
            }
            j < chars.len() && chars[j] == '"' && (j > i + usize::from(c == 'b') + 1 || chars[i + usize::from(c == 'b')] == 'r')
        } {
            let mut j = i + usize::from(c == 'b') + 1;
            let mut hashes = 0;
            while chars[j] == '#' {
                hashes += 1;
                j += 1;
            }
            j += 1;
            let end: String = std::iter::once('"').chain(std::iter::repeat('#').take(hashes)).collect();
            while j < chars.len() && !starts(j, &end) {
                line += usize::from(chars[j] == '\n');
                j += 1;
            }
            if j >= chars.len() {
                return Err(format!("an unterminated raw string at line {line}"));
            }
            i = j + end.chars().count();
            tokens.push(("\"str\"".to_string(), line));
        } else if c == '"' || starts(i, "b\"") {
            i += if c == '"' { 1 } else { 2 };
            while i < chars.len() && chars[i] != '"' {
                if chars[i] == '\\' {
                    i += 1;
                }
                if i < chars.len() && chars[i] == '\n' {
                    line += 1;
                }
                i += 1;
            }
            if i >= chars.len() {
                return Err(format!("an unterminated string at line {line}"));
            }
            i += 1;
            tokens.push(("\"str\"".to_string(), line));
        } else if c == '\'' {
            if i + 1 < chars.len() && chars[i + 1] == '\\' {
                let mut j = i + 3; // past the backslash and the escaped character (`'\''`)
                while j < chars.len() && chars[j] != '\'' {
                    j += 1;
                }
                if j >= chars.len() {
                    return Err(format!("an unterminated character literal at line {line}"));
                }
                i = j + 1;
                tokens.push(("'c'".to_string(), line));
            } else if i + 2 < chars.len() && chars[i + 2] == '\'' && chars[i + 1] != '\'' {
                i += 3;
                tokens.push(("'c'".to_string(), line));
            } else if i + 1 < chars.len() && is_ident_start(chars[i + 1]) {
                i += 2;
                while i < chars.len() && (chars[i].is_ascii_alphanumeric() || chars[i] == '_') {
                    i += 1;
                }
                tokens.push(("'lifetime".to_string(), line));
            } else {
                return Err(format!("an odd quote at line {line}"));
            }
        } else if is_ident_start(c) {
            let start = i;
            while i < chars.len() && (chars[i].is_ascii_alphanumeric() || chars[i] == '_') {
                i += 1;
            }
            tokens.push((chars[start..i].iter().collect(), line));
        } else if starts(i, "::") {
            tokens.push(("::".to_string(), line));
            i += 2;
        } else {
            tokens.push((c.to_string(), line));
            i += 1;
        }
    }
    Ok(tokens)
}

/// (line, enclosing function, word) of every word in `text` that can start a process; see the comment on the guard.
fn spawn_words(text: &str) -> Result<Vec<(usize, String, String)>, String> {
    let tokens = lex(text)?;
    let word = |at: usize| tokens.get(at).map_or("", |(t, _)| t.as_str());
    let (mut found, mut depth, mut stack, mut pending): (Vec<(usize, String, String)>, usize, Vec<(String, usize)>, Option<String>) = (Vec::new(), 0, Vec::new(), None);
    for (k, (t, line)) in tokens.iter().enumerate() {
        match t.as_str() {
            "fn" if k + 1 < tokens.len() => pending = Some(word(k + 1).to_string()),
            "{" => {
                depth += 1;
                if let Some(name) = pending.take() {
                    stack.push((name, depth));
                }
            }
            "}" => {
                if stack.last().is_some_and(|(_, d)| *d == depth) {
                    stack.pop();
                }
                depth = depth.saturating_sub(1);
            }
            ";" => pending = None,
            _ => {}
        }
        let name = stack.last().map_or("<outside>", |(n, _)| n.as_str()).to_string();
        let prev = if k > 0 { word(k - 1) } else { "" };
        let mut j = k + 1;
        if word(j) == "::" && word(j + 1) == "<" {
            let mut angle = 0i32;
            j += 1;
            while j < tokens.len() {
                angle += i32::from(word(j) == "<") - i32::from(word(j) == ">");
                j += 1;
                if angle == 0 && word(j - 1) == ">" {
                    break;
                }
            }
        }
        let (after, next, low) = (word(j), word(k + 1), t.to_lowercase());
        if CALL_WORDS.contains(&t.as_str()) && after == "(" && prev != "fn" {
            let thread_or_task = t == "spawn" && k >= 2 && word(k - 1) == "::" && matches!(word(k - 2), "thread" | "async_runtime");
            if !thread_or_task {
                found.push((*line, name, format!("{t}(")));
            }
        } else if low.starts_with("posix_spawn") || t.starts_with("exec") || matches!(t.as_str(), "fork" | "vfork" | "forkpty" | "system" | "popen") {
            found.push((*line, name, t.clone()));
        } else if t == "Command" && next == "::" {
            found.push((*line, name, "Command::".to_string()));
        } else if (low.contains("shell") || low.contains("opener")) && (matches!(next, "::" | "(") || matches!(prev, "." | "::") || *t != low || t.contains('_')) {
            found.push((*line, name, t.clone()));
        }
    }
    Ok(found)
}

#[test]
fn a_planted_way_to_start_a_process_makes_the_inventory_fail_and_decoys_do_not() {
    for planted in [
        "fn x(c: &mut Command) { Command::spawn(c); }",
        "fn x(c: &mut Command) { c.spawn( ); }",
        "fn x(c: &mut Command) { c . spawn\n(); }",
        "fn x(c: &mut Command) { c.spawn::<>(); }",
        "fn x(c: &mut Command) { c.output(); }",
        "fn x(c: &mut Command) { c.status ( ); }",
        "fn x() { std::process::Command::new(\"a\"); }",
        "fn x() { unsafe { libc::posix_spawnp(a, b); } }",
        "fn x() { unsafe { libc::posix_spawn(a, b); } }",
        "fn x() { unsafe { libc::fork(); } }",
        "fn x() { unsafe { libc::vfork(); } }",
        "fn x() { unsafe { libc::execve(a, b, c); } }",
        "fn x() { unsafe { libc::execvp(a, b); } }",
        "fn x() { unsafe { libc::system(a); } }",
        "fn x() { unsafe { libc::popen(a, b); } }",
        "use libc::fork;",
        "fn x() { unsafe { libc::pipe(p); } }",
        "fn x() { unsafe { libc::pipe2(p, 0); } }",
        "fn x(a: AppHandle) { a.shell().command(\"x\"); }",
        "fn x(a: AppHandle) { a.shell().sidecar(\"x\"); }",
        "fn x(a: AppHandle) { a.opener().open_url(\"u\", None::<&str>); }",
        "fn x(a: AppHandle) { a.opener().open_path(\"u\", None::<&str>); }",
        "use tauri_plugin_shell::ShellExt;",
        "use tauri_plugin_opener::OpenerExt;",
        "fn x() { tauri_plugin_opener::init(); }",
        "fn x(c: &mut Command) { std::os::unix::process::CommandExt::exec(c); }",
        "fn x(c: &mut Command) { c.exec(); }",
    ] {
        let words = spawn_words(planted).unwrap();
        assert!(!words.is_empty(), "the inventory let this through: {planted}");
        assert!(words.iter().all(|(_, function, word)| !SPAWN_WORDS_ALLOWED.iter().any(|(f, n, w, _)| *f == "planted.rs" && n == function && w == word)));
    }
    let clean = "fn x() { let a = \"c.spawn( )\"; let b = r#\"Command::new(\\\"x\\\")\"#; // c.spawn()\n /* libc::fork() */ let opener = 1; let l: &'static str = \"s\"; let c = 'x'; std::thread::spawn(|| ()); tauri::async_runtime::spawn(async move {}); let status = 3; let _ = status + opener; }";
    assert_eq!(spawn_words(clean).unwrap(), Vec::new());
    // character and byte literals with escapes (a quote, a backslash, a double quote) are one token each: they must not eat the code after them
    assert_eq!(spawn_words(r#"fn x() { let a = b'\''; let b = b'\\'; let c = '"'; let d = '\u{1F600}'; }"#).unwrap(), Vec::new());
    assert_eq!(spawn_words(r#"fn x(c: &mut Command) { let a = b'\''; c.spawn(); }"#).unwrap().len(), 1, "code after an escaped quote is still read");
    for broken in ["fn x() { let a = \"never closed; }", "fn x() { /* never closed }", "fn x() { let a = r#\"never closed; }", "fn x() { let a = '; }"] {
        assert!(spawn_words(broken).is_err(), "a broken literal passed: {broken}");
    }
}
// --- spawn inventory end ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------


/// CL-453 (bridge A, the coordinator): the page asks the app ONLY through the reserved link. No capability, no plugin, no injected script, no `withGlobalTauri`; the handler runs BEFORE `links::decide`, and the
/// only things evaluated into the page are the two scripts built in `apprequest.rs` from fixed words and a validated kind and tag.


/// CL-453 (bridge A, the coordinator): the page asks the app ONLY through the reserved link. No capability, no plugin, no injected script, no `withGlobalTauri`; the handler runs BEFORE `links::decide`; every request goes
/// through `apprequest::decide` (source, nonce, rate), and the only thing evaluated into the page for a request is the script built in `apprequest.rs` from a fixed word and the nonce. The EVALS of the whole
/// shell file are counted: each one is a known call, so a new one anywhere fails here.
#[test]
fn the_page_asks_the_app_only_through_the_reserved_link() {
    let capabilities = include_str!("../capabilities/default.json");
    assert!(capabilities.contains("\"permissions\": []"), "the capability file grants a permission: a page may call the app");
    let config = include_str!("../tauri.conf.json");
    assert!(!config.contains("withGlobalTauri"), "withGlobalTauri injects the global API into every page");
    let main = include_str!("main.rs");
    let code = main.split("#[cfg(test)]\nmod tests").next().unwrap_or(main);
    for (at, _) in code.match_indices(".plugin(") {
        assert!(code[at..].starts_with(".plugin(tauri_plugin_updater::"), "a plugin other than the updater (called from Rust only, behind its feature): it may inject a script and commands");
    }
    assert!(!code.contains("invoke_handler"), "an app command is a way for the page to call the app");
    let request = code.find("apprequest::parse(url.as_str())").expect("the request branch");
    let decide = code.find("open_in_browser(&handle, url, \"link\")").expect("the link branch");
    assert!(request < decide, "the reserved link must be recognised before the link policy");
    // every eval of the file, by what it evaluates: the known navigations of the shell's own pages, the lab's link knob, and ONE fixed script
    let known = ["&script)", "&format!(\"window.location.replace(", "&format!(\"window.location.assign(", "\"window.location.replace(", "&format!(\n"];
    let mut script_evals = 0;
    for (at, _) in code.match_indices(".eval(") {
        let argument = &code[at + ".eval(".len()..];
        assert!(known.iter().any(|start| argument.starts_with(start)), "an eval of something that is not a known call: {}", &argument[..argument.len().min(60)]);
        script_evals += usize::from(argument.starts_with("&script)"));
    }
    assert_eq!(script_evals, 1, "the fixed script is evaluated in more than one place");
    let tell = &code[code.find("fn tell_page_state(").expect("fn tell_page_state")..];
    let tell = &tell[..tell.find("\n}\n").expect("the end of fn tell_page_state")];
    assert!(tell.contains("apprequest::state_script(") && tell.contains(".eval(&script)"), "the state is not evaluated into the page from the fixed script");
    assert_eq!(code.matches("apprequest::state_script(").count(), 1, "the fixed script is built in more than one place");
    assert!(!code.contains("crewhub-app"), "the page's reserved link is named outside apprequest.rs");
    // the decision is the pure function, with the source check as its first argument and the nonce made in Rust
    let handler = &code[code.find("fn app_request(").expect("fn app_request")..];
    let handler = &handler[..handler.find("\n}\n").expect("the end of fn app_request")];
    assert!(handler.contains("apprequest::decide(from_engine_page(handle), parsed, app_nonce(), "), "a request is not decided by apprequest::decide with the source and the nonce");
    assert!(!handler.contains(".eval("), "app_request evaluates something itself");
    let nonce = &code[code.find("fn app_nonce(").expect("fn app_nonce")..];
    let nonce = &nonce[..nonce.find("\n}\n").expect("the end of fn app_nonce")];
    assert!(nonce.contains("getrandom::fill("), "the nonce is not made from random bytes");
    let loaded = &code[code.find(".on_page_load(").expect("the page-load announcement")..];
    let loaded = &loaded[..loaded.find(".build()?;").expect("the end of the window builder")];
    assert_eq!(loaded.matches("notify::submit(").count(), 1, "a page load asks the worker for something other than the state");
    assert!(!loaded.contains("tell_page_state("), "a page load tells the page directly");
    assert!(loaded.contains("allowed(payload.url(), port)"), "the state is announced to a page that is not the engine's");
}

/// CL-453 step 2b: the macOS crate is called from `notify.rs` only, inside the macOS module; the worker is the only thread; nothing is evaluated into the page there, and no `note(` line can carry a title, a tag, a link
/// or any text of the page (they name `kind` and fixed words only).
#[test]
fn the_notification_worker_calls_macos_only_and_logs_fixed_words_only() {
    let notify = include_str!("notify.rs");
    let code = notify.split("#[cfg(test)]\nmod tests").next().unwrap_or(notify);
    let macos = code.find("#[cfg(target_os = \"macos\")]\nmod backend").expect("the macOS backend module");
    let other = code.find("#[cfg(not(target_os = \"macos\"))]\nmod backend").expect("the other targets' backend module");
    assert!(macos < other);
    for (at, _) in code.match_indices("mac_usernotifications") {
        assert!(at > macos && at < other, "mac_usernotifications is named outside the macOS backend module");
    }
    assert_eq!(code.matches("std::thread::spawn(").count(), 1, "more than one thread talks to macOS");
    assert!(!code.contains(".eval("), "notify.rs evaluates something into the page itself");
    for (at, _) in code.match_indices("crate::note(") {
        let line = &code[at..at + code[at..].find('\n').unwrap_or(code.len() - at)];
        assert!((line.contains("kind={kind}") || line.contains("\"notification state: {word}\"")) && !line.contains("body") && !line.contains("title") && !line.contains("tag"), "a log line carries more than the kind or the state word: {line}");
    }
    let entries = dependency_entries(include_str!("../Cargo.toml"));
    assert!(
        entries.iter().any(|(table, key, value)| table == "target.'cfg(target_os = \"macos\")'.dependencies" && key == "mac-usernotifications" && value == "\"=0.3.1\""),
        "mac-usernotifications is not pinned exactly and gated to macOS"
    );
    assert!(dependency_entries_are_all_known(&entries), "Cargo.toml has a dependency key or table name in a form the guard's parser does not know");
    assert!(!entries.iter().any(|(_, key, _)| key == "tauri-plugin-notification"), "the Tauri notification plugin is a dependency");
    // the pin sits in its own macOS table and took no ordinary dependency with it (a table header in the middle of [dependencies] moves every line after it)
    for name in ["tauri", "serde_json", "libc", "hmac", "sha2", "getrandom"] {
        assert!(entries.iter().any(|(table, key, _)| table == "dependencies" && key == name), "{name} is not an ordinary dependency any more");
    }
}

// --- manifest parser begin (std only: it is run as a stand-alone crate on Linux) -------------------------------------------------------------------------------------------------------------------
/// The text of a manifest line without its `#` comment (a `#` inside a quoted string is not a comment).
fn strip_comment(line: &str) -> &str {
    let mut in_string: Option<char> = None;
    for (at, c) in line.char_indices() {
        match (in_string, c) {
            (None, '#') => return &line[..at],
            (None, '"' | '\'') => in_string = Some(c),
            (Some(quote), c) if c == quote => in_string = None,
            _ => {}
        }
    }
    line
}

/// How many brackets or braces a text opens beyond those it closes, quoted strings aside (a value that opens more than it closes goes on in the next lines).
fn bracket_delta(text: &str) -> i32 {
    let mut in_string: Option<char> = None;
    let mut delta = 0;
    for c in text.chars() {
        match (in_string, c) {
            (None, '"' | '\'') => in_string = Some(c),
            (Some(quote), c) if c == quote => in_string = None,
            (None, '[' | '{') => delta += 1,
            (None, ']' | '}') => delta -= 1,
            _ => {}
        }
    }
    delta
}

/// The name a dependency key stands for: a bare key (`name`), a key in double or single quotes (`"name"`, `'name'`) or a dotted key whose first part is one of those (`name.version`, `'name'.version`), where the name is letters,
/// digits, `_` and `-`. None for any other form: the caller does NOT skip it, it records it as unknown and the guard fails (a form the parser does not know must not slip past).
fn dependency_name(raw: &str) -> Option<String> {
    let raw = raw.trim();
    let plain = |name: &str| !name.is_empty() && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-');
    let (name, rest) = match raw.chars().next()? {
        quote @ ('"' | '\'') => {
            let inner = &raw[1..];
            let close = inner.find(quote)?;
            (&inner[..close], &inner[close + 1..])
        }
        _ => match raw.split_once('.') {
            Some((first, rest)) => (first, &raw[first.len()..=first.len() + rest.len()]),
            None => (raw, ""),
        },
    };
    let dotted_ok = rest.is_empty() || (rest.starts_with('.') && rest.len() > 1);
    (plain(name) && dotted_ok).then(|| name.to_string())
}

/// What stands in place of a key or table name the parser does not know: a name that can never be a dependency, which `dependency_entries_are_all_known` refuses.
const UNKNOWN: &str = "?unknown-form?";

/// Every dependency of a Cargo.toml as (table, key, value): the entries of `[dependencies]`, `[dev-dependencies]`, `[build-dependencies]` and `[target.<cfg>.dependencies]`, and the table form
/// `[dependencies.<name>]` (value empty). Comments are stripped, quotes of both kinds are normalised and a value that goes on over several lines is one entry, so the KEY is what is compared, never a substring
/// of the file. A key or a table name in a form it does not know becomes an entry named `UNKNOWN` (never skipped).
fn dependency_entries(manifest: &str) -> Vec<(String, String, String)> {
    let (mut table, mut depth, mut entries) = (String::new(), 0i32, Vec::new());
    for raw in manifest.lines() {
        let line = strip_comment(raw).trim();
        if depth > 0 {
            depth += bracket_delta(line);
            continue;
        }
        if line.is_empty() {
            continue;
        }
        if line.starts_with('[') {
            table = line.trim_matches(|c| c == '[' || c == ']').trim().to_string();
            if let Some((_, name)) = table.rsplit_once("dependencies.") {
                entries.push((table.clone(), dependency_name(name).unwrap_or_else(|| UNKNOWN.to_string()), String::new()));
            } else if table.contains("dependencies") && !table.ends_with("dependencies") {
                entries.push((table.clone(), UNKNOWN.to_string(), String::new())); // a table that names dependencies in a form it does not read
            }
            continue;
        }
        let Some((key, value)) = line.split_once('=') else { continue };
        depth = bracket_delta(value);
        if table.ends_with("dependencies") {
            entries.push((table.clone(), dependency_name(key).unwrap_or_else(|| UNKNOWN.to_string()), value.trim().to_string()));
        }
    }
    entries
}

/// The guard's fail-closed condition: no entry is in a form the parser does not know.
fn dependency_entries_are_all_known(entries: &[(String, String, String)]) -> bool {
    !entries.iter().any(|(_, key, _)| key == UNKNOWN)
}

#[test]
fn the_manifest_parser_compares_dependency_keys_not_text() {
    let names = |manifest: &str| dependency_entries(manifest).into_iter().map(|(_, key, _)| key).collect::<Vec<_>>();
    // a comment, a feature value and a plain string that name the plugin are not dependencies
    let mentioned = "# not tauri-plugin-notification: it answers granted\n[dependencies]\ntauri = \"2\" # tauri-plugin-notification is NOT used\nserde_json = { version = \"1\",\n  features = [\"tauri-plugin-notification\"] }\n\n[features]\nupdater = [\"dep:tauri-plugin-notification\"]\n[package.metadata]\nnote = \"tauri-plugin-notification\"\n";
    assert_eq!(names(mentioned), vec!["tauri", "serde_json"]);
    // a real dependency of that name, in each form, is seen
    for real in [
        "[dependencies]\ntauri-plugin-notification = \"2\"\n",
        "[dependencies]\n\"tauri-plugin-notification\" = { version = \"2\" }\n",
        "[dependencies]\ntauri-plugin-notification = { version = \"2\",\n features = [] }\n",
        "[dependencies.tauri-plugin-notification]\nversion = \"2\"\n",
        "[target.'cfg(target_os = \"macos\")'.dependencies]\ntauri-plugin-notification = \"2\" # macOS\n",
        "[build-dependencies]\ntauri-plugin-notification = \"2\"\n",
    ] {
        assert!(names(real).iter().any(|key| key == "tauri-plugin-notification"), "not seen in: {real}");
    }
    // the keys of a multi-line value and of other tables are not dependencies; the value of a pinned one is kept
    let pinned = "[target.'cfg(target_os = \"macos\")'.dependencies]\nmac-usernotifications = \"=0.3.1\"\n[features]\nlab = []\n";
    assert_eq!(dependency_entries(pinned), vec![("target.'cfg(target_os = \"macos\")'.dependencies".to_string(), "mac-usernotifications".to_string(), "\"=0.3.1\"".to_string())]);
}
#[test]
fn single_quoted_keys_and_table_names_are_seen_and_a_form_it_does_not_know_fails_closed() {
    let names = |manifest: &str| dependency_entries(manifest).into_iter().map(|(_, key, _)| key).collect::<Vec<_>>();
    for real in [
        "[dependencies]\n'tauri-plugin-notification' = '2'\n",
        "[dependencies]\n'tauri-plugin-notification' = { version = '2' }\n",
        "[dependencies.'tauri-plugin-notification']\nversion = '2'\n",
        "[dependencies.\"tauri-plugin-notification\"]\nversion = \"2\"\n",
        "[dependencies]\ntauri-plugin-notification.version = \"2\"\n",
        "[dependencies]\n'tauri-plugin-notification'.version = \"2\"\n",
        "[target.'cfg(target_os = \"macos\")'.dependencies.'tauri-plugin-notification']\nversion = \"2\"\n",
    ] {
        let entries = dependency_entries(real);
        assert!(names(real).iter().any(|key| key == "tauri-plugin-notification"), "not seen in: {real}");
        assert!(dependency_entries_are_all_known(&entries), "a known form was refused in: {real}");
    }
    // a form it does not read is not skipped: the guard fails
    for odd in [
        "[dependencies]\n'tauri-plugin-notification = \"2\"\n",
        "[dependencies]\n\"tauri plugin\" = \"2\"\n",
        "[dependencies]\n\"a\"b = \"2\"\n",
        "[dependencies . tauri-plugin-notification]\nversion = \"2\"\n",
        "[dependencies.'tauri-plugin-notification]\nversion = \"2\"\n",
        "[dependencies]\n\"\" = \"2\"\n",
    ] {
        assert!(!dependency_entries_are_all_known(&dependency_entries(odd)), "an unknown form passed: {odd}");
    }
    // the ordinary manifest is all known
    assert!(dependency_entries_are_all_known(&dependency_entries("[dependencies]\ntauri = { version = \"2\", features = [] }\nlibc = \"0.2\"\n[features]\nlab = []\n")));
}
// --- manifest parser end ---------------------------------------------------------------------------------------------------------------------------------------------------------------------
