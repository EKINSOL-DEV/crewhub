//! The sidecar process: where it is, how it is started, how it is stopped. Nothing here uses a key; the child gets a small environment built
//! from fixed names (CL-297, the coordinator G5), never what the app happened to inherit.
//!
//! THE STACK LOCK BY CONSTRUCTION (TASK-4 step A): every function here that STARTS or STOPS a process takes a `&StackToken` (stack.rs), so it cannot be
//! called without holding the lock. The ONE named exception is `stop_at_exit`: the exit road (`RunEvent::Exit`) stops what runs without waiting for anybody,
//! because the process is ending and nothing can start after it. A test over the source (guards.rs) fails when a process is started anywhere else.

use std::fs::File;
use std::io::{ErrorKind, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::os::fd::AsRawFd;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use crate::stack::StackToken;

/// What a helper answers when it did not answer in time: it was ended by the pid held (the convention of `timeout(1)`; no helper mode uses 124).
pub const NO_ANSWER: i32 = 124;

/// The pid of the helper that runs right now (TASK-4 step A2 items 2 and 3): helpers have no parent watch, so the shell is what ends one at exit. The pid is
/// set while its owner waits for it, and cleared UNDER THIS LOCK before the owner reaps it, so the exit road never signals a pid that was reaped.
static HELPER: Mutex<Option<(u32, String)>> = Mutex::new(None);

const SYSTEM_PATH: &str = "/usr/bin:/bin:/usr/sbin:/sbin";

/// Only for "Use another port" (`next_free`): that choice only writes settings.json and restarts, and the restart binds for real, so this probe's gap is
/// harmless. A START never uses it: it binds (`bind_listener`) and keeps the listener.
pub fn port_free(port: u16) -> bool {
    TcpListener::bind(("127.0.0.1", port)).is_ok()
}

/// The shell binds the API's port ITSELF (TASK-4 step A2 item 1) and keeps the listener until the sidecar holds it: there is no moment in which the port is
/// free between the shell's look and the sidecar's bind, so no other local process can stand in for the API and receive the setup code. std sets
/// SO_REUSEADDR on Unix, so a TIME_WAIT the previous sidecar left is no obstacle; a socket another process LISTENS with on 127.0.0.1 is.
pub fn bind_listener(port: u16) -> std::io::Result<TcpListener> {
    TcpListener::bind(("127.0.0.1", port))
}

/// Waits for something to become available: `probe` at once, then after every `step` of `sleep`, for at most `total` of waiting (so `total / step + 1`
/// probes). The first `Some` is returned and KEPT (the port wait keeps the listener it got); None when the last probe still had nothing. The probe and the
/// sleep are PARAMETERS: a test needs no socket and no time.
pub fn wait_for<T>(total: Duration, step: Duration, mut probe: impl FnMut() -> Option<T>, mut sleep: impl FnMut(Duration)) -> Option<T> {
    let mut waited = Duration::ZERO;
    loop {
        if let Some(found) = probe() {
            return Some(found);
        }
        if waited >= total {
            return None;
        }
        sleep(step);
        waited += step;
    }
}

/// The next free port after `from` (at most 20 further); the app OFFERS it, it never takes it by itself.
pub fn next_free(from: u16) -> Option<u16> {
    (from.saturating_add(1)..=from.saturating_add(20)).find(|port| port_free(*port))
}

/// One GET on the loopback, by hand (no http crate): the whole answer text when it is a 200, else None.
fn get(port: u16, path: &str) -> Option<String> {
    let address: SocketAddr = ([127, 0, 0, 1], port).into();
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_millis(500)).ok()?;
    let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
    let request = format!("GET {path} HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n");
    stream.write_all(request.as_bytes()).ok()?;
    let mut answer = String::new();
    let _ = stream.read_to_string(&mut answer);
    (answer.starts_with("HTTP/1.0 200") || answer.starts_with("HTTP/1.1 200")).then_some(answer)
}

/// True only for a 200 of /api/health that says ok.
pub fn healthy(port: u16) -> bool {
    get(port, "/api/health").is_some_and(|answer| answer.replace(' ', "").contains("\"ok\":true"))
}

/// True while first-run setup is open (no account yet): `GET /api/setup/status` says `needsSetup: true`.
pub fn setup_open(port: u16) -> bool {
    get(port, "/api/setup/status").is_some_and(|answer| answer.replace(' ', "").contains("\"needsSetup\":true"))
}

/// The shape of a setup code: `chs_` and 43 url-safe characters. The app hands on nothing else.
pub fn valid_code(text: &str) -> bool {
    text.len() == 47 && text.starts_with("chs_") && text[4..].bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

/// Ask the sidecar program for a fresh setup code (`setup-code --data-dir D`). The code comes back on a PIPE (its stdout), is checked for its
/// shape and returned; it is never an argument, an environment value or a log line (the child's stderr goes to the sidecar log, and says only
/// "closed" or a date). Setup closed, a failure, no answer within `deadline` or a malformed answer: None.
pub fn setup_code(binary: &Path, data: &Path, err: File, deadline: Duration, log: &dyn Fn(&str), token: &StackToken) -> Option<String> {
    let (code, out) = run_mode(binary, &["setup-code"], data, err, deadline, log, token)?;
    if code != 0 {
        return None;
    }
    let code = out.trim().to_string();
    valid_code(&code).then_some(code)
}

/// The environment of the child: HOME, USER, LOGNAME, LANG and TMPDIR when the app has them, and a fixed system PATH. Nothing else.
pub fn child_env() -> Vec<(String, String)> {
    let mut env: Vec<(String, String)> = ["HOME", "USER", "LOGNAME", "LANG", "TMPDIR"]
        .iter()
        .filter_map(|name| std::env::var(name).ok().map(|value| (name.to_string(), value)))
        .collect();
    env.push(("PATH".to_string(), SYSTEM_PATH.to_string()));
    env
}

/// The arguments of `serve` after `--data-dir D` (the data path itself is passed as bytes, never converted: datadir.rs rule 1). `updater_on`: the build has
/// an update key (TASK-2 section 10): `--updater on|off`, which the sidecar turns into the status page's line. Only `serve` gets it.
pub fn serve_args(port: u16, parent: u32, owner: &str, updater_on: bool) -> Vec<String> {
    let updater = if updater_on { "on" } else { "off" };
    // `--listen-fd 3`: the socket the shell bound is the child's descriptor 3 (`spawn`), which the sidecar takes over only when it is a listening IPv4 TCP
    // socket bound to exactly 127.0.0.1:<--port> (entry.py `adopt_listener`)
    ["--port", &port.to_string(), "--parent-pid", &parent.to_string(), "--owner-id", owner, "--updater", updater, "--listen-fd", "3", "--secret-fd", "4"]
        .iter()
        .map(|s| s.to_string())
        .collect()
}

/// CL-401: the two extra arguments of the lab's stub program for the trust step. They exist ONLY in the lab build (feature `lab`): a release binary holds neither the
/// option's name nor a way to build it, and the release sidecar does not know the option either (it answers an unknown argument with exit 2).
#[cfg(feature = "lab")]
pub fn lab_trust_args(word: &str) -> [String; 2] {
    ["--trust-program".to_string(), format!("claude={word}")]
}

/// CL-439 (the outside review): the log FILE is written ONLY by the shell. A child's stdout or stderr is a PIPE; a READER thread drains it as BYTES, scrubs it per line (`LineScrubber`) and OFFERS the scrubbed chunks to a bounded
/// queue; a WRITER thread writes the queue to the file. The reader never waits for the disk (the child behind the pipe would wait with it): when the queue is full it keeps draining, counts what it cannot queue
/// and says so ONCE when there is room again (`Backpressure`); lines already queued are never dropped. At the end of the pipe a partial last line (scrubbed) and any owed marker get up to `LOG_TAIL_BOUND` (2 s) to find
/// room. The threads end when every writer of the pipe has closed it; `join_log_pipes` waits for them, bounded, at shutdown.
pub fn log_pipe<R: Read + Send + 'static>(mut reader: R, sink: File) {
    let (tx, rx) = std::sync::mpsc::sync_channel::<Vec<u8>>(LOG_QUEUE_CHUNKS);
    let writer = std::thread::spawn(move || {
        let mut file = sink;
        for chunk in rx {
            let _ = file.write_all(&chunk);
        }
        let _ = file.flush();
    });
    let reading = std::thread::spawn(move || {
        let mut scrubber = crate::logscrub::LineScrubber::new();
        let mut back = crate::logscrub::Backpressure::default();
        let try_queue = |chunk: Vec<u8>| tx.try_send(chunk).is_ok();
        let mut buf = [0u8; 8192];
        loop {
            match reader.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => {
                    let mut out = Vec::new();
                    scrubber.feed(&buf[..n], &mut out);
                    if !out.is_empty() {
                        back.offer(out, |chunk| try_queue(chunk));
                    }
                }
                Err(error) if error.kind() == ErrorKind::Interrupted => continue,
                Err(_) => break,
            }
        }
        let mut tail = Vec::new();
        scrubber.finish(&mut tail);
        let deadline = Instant::now() + LOG_TAIL_BOUND;
        while Instant::now() < deadline {
            if back.settle(|chunk| try_queue(chunk)) && (tail.is_empty() || tx.try_send(tail.clone()).is_ok()) {
                break;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
    });
    let mut pipes = LOG_PIPES.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    pipes.push(writer);
    pipes.push(reading);
}

/// How long the end of a pipe (a partial last line, an owed drop marker) may wait for room in the queue: the same bound as `join_log_pipes` at shutdown.
const LOG_TAIL_BOUND: Duration = Duration::from_secs(2);

/// How many scrubbed chunks (each at most one read of a pipe) wait between a pipe's reader and the disk before the reader starts counting drops.
const LOG_QUEUE_CHUNKS: usize = 256;

/// The reader and writer threads of every log pipe that was started and not yet joined.
static LOG_PIPES: Mutex<Vec<std::thread::JoinHandle<()>>> = Mutex::new(Vec::new());

/// Wait, at most `bound` in all, for the log pipes' threads to finish (they do when the children behind the pipes have ended and closed them), so the last lines and a partial last line are written before the
/// app goes on or ends. What has not finished by then is left running (a grandchild holding a pipe open, a stuck disk): nothing waits for ever.
pub fn join_log_pipes(bound: Duration) {
    let handles = std::mem::take(&mut *LOG_PIPES.lock().unwrap_or_else(std::sync::PoisonError::into_inner));
    join_within(handles, bound);
}

fn join_within(handles: Vec<std::thread::JoinHandle<()>>, bound: Duration) {
    let deadline = Instant::now() + bound;
    let mut waiting = handles;
    while !waiting.is_empty() && Instant::now() < deadline {
        let (done, still): (Vec<_>, Vec<_>) = waiting.into_iter().partition(|handle| handle.is_finished());
        for handle in done {
            let _ = handle.join();
        }
        waiting = still;
        if !waiting.is_empty() {
            std::thread::sleep(Duration::from_millis(10));
        }
    }
}

/// Start the sidecar: `serve --data-dir D --port P --parent-pid <this app> --owner-id O --updater on|off --listen-fd 3 --secret-fd 4`, stdout and stderr appended to the
/// log (0600, rotated at 5 MB). The spawn AND its publication (`publish`, which gives the child back when it may not be kept) run in ONE lifecycle section
/// (TASK-4 step A3-1, A3-4): when the app is exiting nothing is spawned; a child that cannot be published is ended by its pid in the same section. Ok(pid).
pub fn spawn(
    binary: &Path,
    data: &Path,
    owner: &str,
    updater_on: bool,
    trust_program: Option<&str>,
    lab_claude_release: &[String],
    listener: &TcpListener,
    secret: &crate::proof::Secret,
    out: File,
    publish: &mut dyn FnMut(Child) -> Option<Child>,
    token: &StackToken,
) -> std::io::Result<u32> {
    use std::os::fd::AsRawFd;
    use std::os::unix::process::CommandExt;
    let port = listener.local_addr()?.port();
    // Both descriptors the child gets are COPIES at numbers >= 10 (close-on-exec in the shell, F_DUPFD_CLOEXEC), so the dup2 targets 3 and 4 below can never
    // be the source of the other dup2.
    // The secret pipe is made, flagged and copied with the spawn lock in hand (CL-321): no other process of the shell starts while its read end exists without close-on-exec.
    let (listener_copy, secret_write, secret_copy) = {
        let held = fork_guard();
        let listener_copy = high_dup(listener.as_raw_fd())?;
        let (secret_read, secret_write) = cloexec_pipe(&held)?;
        let secret_copy = high_dup(secret_read.as_raw_fd())?;
        drop(secret_read);
        (listener_copy, secret_write, secret_copy)
    };
    let (fd, secret_fd) = (listener_copy.as_raw_fd(), secret_copy.as_raw_fd());
    let sink_out = out.try_clone()?;
    let sink_err = out;
    let mut command = Command::new(binary);
    command
        .args(["serve", "--data-dir"])
        .arg(data)
        .args(serve_args(port, std::process::id(), owner, updater_on))
        .env_clear()
        .envs(child_env())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(feature = "lab")]
    if let Some(word) = trust_program {
        command.args(lab_trust_args(word));
    }
    #[cfg(not(feature = "lab"))]
    let _ = trust_program; // a release never hands one over
    // CL-248 Q2: the lab's stub release for "Install Claude Code" (the four `--claude-release-*` arguments, already judged by labknobs.rs; empty unless all four were given)
    #[cfg(feature = "lab")]
    command.args(lab_claude_release);
    #[cfg(not(feature = "lab"))]
    let _ = lab_claude_release; // a release never hands one over
    // In the child, between fork and exec (async-signal-safe calls only): the listener becomes descriptor 3 and the secret pipe's READ end descriptor 4, both
    // without close-on-exec (dup2 clears the flag on its target); the shell's own copies are close-on-exec, so exactly this child gets them.
    unsafe {
        command.pre_exec(move || {
            if libc::dup2(fd, 3) < 0 || libc::dup2(secret_fd, 4) < 0 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
    harden(&mut command, &[3, 4]); // after the dup2 above: exactly 3 and 4 survive
    let started = token.while_open(|| {
        lab_pause("serve");
        let mut child = spawn_child(&mut command)?;
        let pid = child.id();
        // CL-439: the engine's stdout and stderr are PIPES read by the shell (scrubbed per line before they reach the log), never the file itself
        if let Some(stdout) = child.stdout.take() {
            log_pipe(stdout, sink_out);
        }
        if let Some(stderr) = child.stderr.take() {
            log_pipe(stderr, sink_err);
        }
        // the secret and the start id: written ONCE, then the write end is closed (the engine reads to EOF); a failed write ends the child
        let mut writer = File::from(secret_write);
        if let Err(error) = writer.write_all(&secret.wire()) {
            terminate(&mut child, 5);
            return Err(std::io::Error::other(format!("the secret could not be handed over: {error}")));
        }
        drop(writer);
        if let Some(mut back) = publish(child) {
            terminate(&mut back, 5);
            return Err(std::io::Error::other("it could not be published: it was ended"));
        }
        Ok(pid)
    });
    started.unwrap_or_else(|| Err(std::io::Error::other("the app is exiting")))
}

/// THE SPAWN LOCK (CL-321, the coordinator 20/10): ONE process-wide lock, held while a pipe of the stack is made (`pipe`, `fcntl`, the copies: macOS has no `pipe2`, so between `pipe` and the close-on-exec flag a child started
/// on another thread would inherit the new ends) and around EVERY process the shell starts (`spawn_child`: the engine, the supervisor, the helpers, the copier, `/usr/bin/open`, `ditto`; std's own error pipe of a
/// spawn has the same window on macOS, so two spawns must not overlap either). It is held for the fork and exec only, never while waiting for a child. A pipe is made only with the `ForkGuard` in hand (`cloexec_pipe`
/// takes it), so the compiler checks that the lock is held.
static FORK_GUARD: Mutex<()> = Mutex::new(());

/// The proof that the spawn lock is held.
pub struct ForkGuard {
    _lock: std::sync::MutexGuard<'static, ()>,
}

pub fn fork_guard() -> ForkGuard {
    ForkGuard { _lock: FORK_GUARD.lock().unwrap_or_else(std::sync::PoisonError::into_inner) }
}

/// The ONE way the shell starts a process: `command.spawn()` under the spawn lock. (The lock is not re-entrant: do not call this while holding a `ForkGuard`.)
pub fn spawn_child(command: &mut Command) -> std::io::Result<Child> {
    let _fork = fork_guard();
    command.spawn()
}

/// CL-339: every child the app starts keeps ONLY the descriptors it is meant to have. The child gets close-on-exec on every descriptor from 3 up to the
/// table size EXCEPT the numbers in `keep` (the engine: 3 and 4; every other child: none), so after `exec` it holds nothing the shell happened to have open
/// (a lock file, a socket, a pipe of the stack, a descriptor of a library). Run it as the LAST `pre_exec` of a command: the engine's `dup2` into 3 and 4 comes
/// first and the loop then skips exactly those two. Async-signal-safe: `fcntl` only, no allocation, no lock; the table size is read HERE, in the parent
/// (`getdtablesize` is not on the async-signal-safe list). The size is clamped to 256..=65536 so a strange limit cannot make the loop empty or endless.
/// Why close-on-exec and not `close`: std's `spawn` reports a failed `exec` through a close-on-exec pipe it owns at some number >= 3; `close(2)` on it would
/// turn a failed exec into a silent success, `FD_CLOEXEC` leaves it working and the descriptor is gone all the same at a successful exec (`close(2)` also
/// allows deleting descriptors before `execve`; `fcntl(2)` `F_SETFD` is the flag the shell already relies on for fd 3). `getdtablesize(3)` on macOS: its man
/// page could not be retrieved while this was written; `getrlimit(2)` (Mac OS X 10.9.1) says `RLIMIT_NOFILE` is "the maximum number of open files for this
/// process" and `rlim_cur` is `min(OPEN_MAX, rlim_max)`, and a descriptor number can never reach the soft limit, so the loop ends there.
pub fn harden(command: &mut Command, keep: &'static [i32]) {
    use std::os::unix::process::CommandExt;
    let limit = unsafe { libc::getdtablesize() }.clamp(256, 65536);
    unsafe {
        command.pre_exec(move || {
            let mut fd = 3;
            while fd < limit {
                if !keep.contains(&fd) {
                    libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC); // EBADF for a closed number: nothing to do
                }
                fd += 1;
            }
            Ok(())
        });
    }
}

/// A copy of `fd` at a number >= 10, close-on-exec (`F_DUPFD_CLOEXEC`).
fn high_dup(fd: i32) -> std::io::Result<std::os::fd::OwnedFd> {
    use std::os::fd::FromRawFd;
    let copy = unsafe { libc::fcntl(fd, libc::F_DUPFD_CLOEXEC, 10) };
    if copy < 0 {
        return Err(std::io::Error::last_os_error());
    }
    Ok(unsafe { std::os::fd::OwnedFd::from_raw_fd(copy) })
}

/// A pipe whose two ends are close-on-exec in THIS process (macOS has no `pipe2`: `pipe` then `fcntl`, so another thread's fork between the two calls could
/// inherit an end). The caller holds the spawn lock (`_held` is its proof) for the whole of `pipe`, `fcntl` and whatever copies it makes, and every spawn takes the same lock, so no process
/// is started between `pipe()` and the flag. The lab's m13 lists the descriptors of a helper to prove none leaks.
fn cloexec_pipe(_held: &ForkGuard) -> std::io::Result<(std::os::fd::OwnedFd, std::os::fd::OwnedFd)> {
    use std::os::fd::FromRawFd;
    let mut fds = [0i32; 2];
    if unsafe { libc::pipe(fds.as_mut_ptr()) } < 0 {
        return Err(std::io::Error::last_os_error());
    }
    let (read, write) = unsafe { (std::os::fd::OwnedFd::from_raw_fd(fds[0]), std::os::fd::OwnedFd::from_raw_fd(fds[1])) };
    for fd in fds {
        if unsafe { libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) } < 0 {
            return Err(std::io::Error::last_os_error());
        }
    }
    Ok((read, write))
}

/// How long the server gets to leave (CL-917). A ceiling: an ordinary stop takes under a second, one with a job that does not listen 4.5 s; a write that is
/// still open then gets the rest. The same as `stop_grace_period` in compose.yaml.
pub const STOP_SERVER_S: u64 = 15;

/// Stop the server by the pid we hold: SIGTERM, up to STOP_SERVER_S for it to leave, then SIGKILL. Never by name.
pub fn stop(child: &mut Child, token: &StackToken) {
    stop_for(child, STOP_SERVER_S, token);
}

/// The same with a chosen number of seconds of grace (the supervisor needs longer: it stops its own jobs first).
pub fn stop_for(child: &mut Child, seconds: u64, _token: &StackToken) {
    terminate(child, seconds);
}

/// THE EXIT ROAD, the one named exception of the stack lock: the app is ending (`RunEvent::Exit`), so what runs is stopped without waiting for whoever holds
/// the lock (nothing can start after it). Used only there.
pub fn stop_at_exit(child: &mut Child, seconds: u64) {
    terminate(child, seconds);
}

fn terminate(child: &mut Child, seconds: u64) {
    if matches!(child.try_wait(), Ok(Some(_))) {
        return;
    }
    unsafe {
        libc::kill(child.id() as i32, libc::SIGTERM);
    }
    let started = Instant::now();
    while started.elapsed() < Duration::from_secs(seconds) {
        if matches!(child.try_wait(), Ok(Some(_))) {
            return;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    let _ = child.kill();
    let _ = child.wait();
}

/// Start the supervisor of the three background jobs: `supervise --data-dir D --owner-id O --parent-pid <this app>`, the fixed-name environment, its
/// output appended to the supervisor log. It starts, restarts and stops the jobs itself (sidecar/supervisor.py). Spawn AND publication in ONE lifecycle
/// section, as `spawn`. Ok(pid).
pub fn spawn_supervisor(binary: &Path, data: &Path, owner: &str, out: File, publish: &mut dyn FnMut(Child) -> Option<Child>, token: &StackToken) -> std::io::Result<u32> {
    let sink_out = out.try_clone()?;
    let sink_err = out;
    let mut command = Command::new(binary);
    command
        .args(["supervise", "--data-dir"])
        .arg(data)
        .args(["--owner-id", owner, "--parent-pid", &std::process::id().to_string()])
        .env_clear()
        .envs(child_env())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    harden(&mut command, &[]);
    // CL-322: the spawn AND its publication are ONE lifecycle section (A3-1); a supervisor that could not be published (its generation is old) is only handed back out of the
    // section and ended AFTER it: `terminate` waits up to 15 s, and a `close()` (the exit road) waits for this section, so ending it inside would hold the exit up
    let mut unpublished: Option<Child> = None;
    let started = token.while_open(|| {
        lab_pause("supervise");
        let mut child = spawn_child(&mut command)?;
        let pid = child.id();
        if let Some(stdout) = child.stdout.take() {
            log_pipe(stdout, sink_out); // CL-439: the supervisor's output reaches the log only through the shell's scrub
        }
        if let Some(stderr) = child.stderr.take() {
            log_pipe(stderr, sink_err);
        }
        unpublished = publish(child);
        Ok::<u32, std::io::Error>(pid)
    });
    if let Some(mut back) = unpublished {
        terminate(&mut back, 15);
        return Err(std::io::Error::other("it could not be published: it was ended"));
    }
    started.unwrap_or_else(|| Err(std::io::Error::other("the app is exiting")))
}

/// The most a helper's answer may hold (TASK-4 step A3-7): its modes print a few fixed lines.
const HELPER_OUTPUT_CAP: u64 = 64 * 1024;
/// The ONE line a log gets where a helper's output went past `HELPER_OUTPUT_CAP`.
const HELPER_CUT_LINE: &str = "helper output cut: over 64 KiB";
/// SIGTERM, then this long, then SIGKILL (A3-3).
const HELPER_GRACE: Duration = Duration::from_secs(5);

/// Run one of the sidecar program's short modes (`check-schema`, `install-command`, `provision`, `setup-code`) with a fixed argument list and the
/// fixed-name environment, AT MOST `deadline` (TASK-4 step A2 item 2). Its stdout AND stderr are read through capped captures (HELPER_OUTPUT_CAP each). The spawn and the registration of its pid in the helper slot run in ONE lifecycle
/// section (A3-1: when the app is exiting nothing is spawned). A3-3: at the deadline SIGTERM, after HELPER_GRACE SIGKILL, both UNDER the helper slot's lock,
/// and the slot is cleared only after the reap (the exit road can never miss it nor signal a reaped pid); the answer is then (NO_ANSWER, ""). `log` gets
/// "<mode> pid N" and "<mode>: no answer in N s: ended". A3-7: the answer is read by a thread, at most HELPER_OUTPUT_CAP bytes, and waited for at most
/// 2 s after the helper ended (a grandchild that keeps the pipe open cannot hold the caller). None: not started (or the app is exiting).
pub fn run_mode(binary: &Path, args: &[&str], data: &Path, err: File, deadline: Duration, log: &dyn Fn(&str), token: &StackToken) -> Option<(i32, String)> {
    let mode = args.first().copied().unwrap_or("");
    let (mut command, hang) = helper_command(binary, mode, token);
    if !hang {
        command.args(args.iter().skip(1)).arg("--data-dir").arg(data).env_clear().envs(child_env());
    }
    command.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let started = token.while_open(|| {
        lab_pause(mode);
        let child = spawn_child(&mut command).ok()?;
        *HELPER.lock().unwrap_or_else(std::sync::PoisonError::into_inner) = Some((child.id(), mode.to_string()));
        log(&format!("{mode} pid {}", child.id()));
        Some(child)
    });
    let mut child = match started {
        Some(Some(child)) => child,
        Some(None) => return None,
        None => {
            log(&format!("{mode}: not started: the app is exiting"));
            return None;
        }
    };
    let pid = child.id() as i32;
    // CL-248 step 2b (outside review rounds 1 and 2): BOTH pipes of a helper are read through a CAPPED capture (`drain_capped`), on a thread that is JOINED after the helper ended (never detached):
    // stdout comes back to the caller with a "cut" flag (a cut stdout is never mistaken for a whole one), stderr goes into the log file, at most HELPER_OUTPUT_CAP bytes, the rest read and dropped.
    // A grandchild that keeps a pipe open cannot hold a reader longer than PIPE_GRACE after the helper ended: the reader gives up, drops its end, and no thread or descriptor piles up.
    let ended = Arc::new(AtomicBool::new(false));
    let out_reader = child.stdout.take().map(|stdout| {
        let ended = Arc::clone(&ended);
        std::thread::spawn(move || drain_capped(stdout, HELPER_OUTPUT_CAP as usize, None::<crate::logscrub::LogSink<File>>, &ended, PIPE_GRACE))
    });
    let err_reader = child.stderr.take().map(|stderr| {
        let ended = Arc::clone(&ended);
        std::thread::spawn(move || drain_capped(stderr, HELPER_OUTPUT_CAP as usize, Some(crate::logscrub::LogSink::new(err)), &ended, PIPE_GRACE))
    });
    let deadline = helper_deadline(deadline);
    let begun = Instant::now();
    let mut termed: Option<Instant> = None;
    let mut killed = false;
    let code = loop {
        {
            // every signal and the reap under the slot's lock; the slot is cleared only after the reap
            let mut held = HELPER.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
            match child.try_wait() {
                Ok(Some(status)) => {
                    *held = None;
                    break if termed.is_some() { NO_ANSWER } else { status.code().unwrap_or(-1) };
                }
                Ok(None) => {}
                Err(_) => {
                    *held = None;
                    break -1;
                }
            }
            match termed {
                None if begun.elapsed() >= deadline => {
                    unsafe {
                        libc::kill(pid, libc::SIGTERM);
                    }
                    termed = Some(Instant::now());
                    log(&format!("{mode}: no answer in {} s: ended", deadline.as_secs()));
                }
                Some(at) if !killed && at.elapsed() >= HELPER_GRACE => {
                    unsafe {
                        libc::kill(pid, libc::SIGKILL);
                    }
                    killed = true;
                }
                _ => {}
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    };
    ended.store(true, Ordering::SeqCst); // the helper is reaped: the readers have PIPE_GRACE to finish, then they let go
    let (bytes, cut) = out_reader.and_then(|reader| reader.join().ok()).unwrap_or((Vec::new(), true));
    if let Some(reader) = err_reader {
        let _ = reader.join();
    }
    Some((code, if code == NO_ANSWER { String::new() } else { capture_text(&bytes, cut) }))
}

/// How long a reader waits for a pipe to close after its helper ended (a grandchild that keeps it open must not hold the caller or leave a thread behind).
const PIPE_GRACE: Duration = Duration::from_secs(2);

/// The line a CUT capture ends with, so a reader of the text can never mistake a cut for a whole answer (`judge_copy` takes exactly one non-empty line: this makes two).
const CUT_LINE: &str = "[helper output cut]";

/// The helper's stdout as text: lossy UTF-8, and when the capture was cut, a final line that says so.
fn capture_text(bytes: &[u8], cut: bool) -> String {
    let mut text = String::from_utf8_lossy(bytes).into_owned();
    if cut {
        if !text.ends_with('\n') {
            text.push('\n');
        }
        text.push_str(CUT_LINE);
        text.push('\n');
    }
    text
}

/// Read one pipe of a helper until it closes, keeping at most `cap` bytes (returned, and written to `sink` when there is one); the rest is read and dropped, so the helper never blocks on a full
/// pipe. `cut` is true when more than `cap` bytes came, when the pipe never reached EOF (the reader gave up after the grace), or when the pipe could not be made non-blocking (fail closed, nothing is read). The pipe is NON-BLOCKING so that a read can be given up: once
/// `ended` is set the reader stops `grace` later even if the pipe is still open (a grandchild holds it), drops its end and returns.
fn drain_capped<R: Read + AsRawFd, W: Write>(mut pipe: R, cap: usize, mut sink: Option<crate::logscrub::LogSink<W>>, ended: &AtomicBool, grace: Duration) -> (Vec<u8>, bool) {
    let fd = pipe.as_raw_fd();
    let flags = unsafe { libc::fcntl(fd, libc::F_GETFL) };
    if flags < 0 || unsafe { libc::fcntl(fd, libc::F_SETFL, flags | libc::O_NONBLOCK) } < 0 {
        return (Vec::new(), true);
    }
    let (mut kept, mut cut, mut ended_at) = (Vec::new(), false, None::<Instant>);
    let mut buf = [0u8; 8192];
    loop {
        match pipe.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => {
                let take = n.min(cap.saturating_sub(kept.len()));
                if take > 0 {
                    kept.extend_from_slice(&buf[..take]);
                    if let Some(sink) = sink.as_mut() {
                        sink.write_chunk(&buf[..take]); // CL-439: scrubbed per line before it reaches the file
                    }
                }
                let was_cut = cut;
                cut |= n > take;
                if cut && !was_cut {
                    if let Some(sink) = sink.as_mut() {
                        sink.write_fixed(HELPER_CUT_LINE); // CL-439: past the cap ONE fixed marker, never a silent cut
                    }
                }
            }
            Err(error) if error.kind() == ErrorKind::Interrupted => continue,
            Err(error) if error.kind() == ErrorKind::WouldBlock => std::thread::sleep(Duration::from_millis(20)),
            Err(_) => break,
        }
        if ended.load(Ordering::SeqCst) && ended_at.get_or_insert_with(Instant::now).elapsed() >= grace {
            cut = true; // fail closed: the helper ended but its pipe never reached EOF, so what was read is not known to be the whole answer
            break; // let go: the pipe is still open (a grandchild) or still noisy
        }
    }
    if let Some(sink) = sink.as_mut() {
        sink.finish();
    }
    (kept, cut)
}

/// The lab's pause INSIDE a start section, just before the spawn (labknobs, feature `lab` only): the app is quit meanwhile, and close() must wait for it.
#[cfg(feature = "lab")]
static PAUSED: Mutex<Option<String>> = Mutex::new(None);

#[cfg(feature = "lab")]
fn lab_pause(mode: &str) {
    if let Some((which, seconds)) = crate::labknobs::pause_before_spawn() {
        if which == mode {
            *PAUSED.lock().unwrap_or_else(std::sync::PoisonError::into_inner) = Some(mode.to_string());
            std::thread::sleep(Duration::from_secs(seconds));
            *PAUSED.lock().unwrap_or_else(std::sync::PoisonError::into_inner) = None;
        }
    }
}

#[cfg(not(feature = "lab"))]
fn lab_pause(_mode: &str) {}

/// The lab's pause for this mode is going on right now.
#[cfg(feature = "lab")]
pub fn paused_in(mode: &str) -> bool {
    PAUSED.lock().unwrap_or_else(std::sync::PoisonError::into_inner).as_deref() == Some(mode)
}

/// The helper's program: the sidecar with its mode, or (the lab, feature `lab` only) `/bin/sleep 600` for the mode the lab names, a helper that never
/// answers. True in the second field: the lab's hang (no further arguments).
fn helper_command(binary: &Path, mode: &str, _token: &StackToken) -> (Command, bool) {
    // `<mode>` hangs as /bin/sleep 600; `<mode>:ignore-term` hangs and ignores SIGTERM (only SIGKILL ends it)
    #[cfg(feature = "lab")]
    if let Some(hang) = crate::labknobs::helper_hang() {
        let (which, ignore) = hang.split_once(':').map_or((hang.as_str(), false), |(m, how)| (m, how == "ignore-term"));
        if which == mode {
            let mut sleep = Command::new("/bin/sh");
            sleep.args(["-c", if ignore { "trap '' TERM; exec /bin/sleep 600" } else { "exec /bin/sleep 600" }]);
            harden(&mut sleep, &[]);
            return (sleep, true);
        }
    }
    let mut command = Command::new(binary);
    command.arg(mode);
    harden(&mut command, &[]);
    (command, false)
}

/// A helper's deadline; the lab may shorten every one (feature `lab` only).
fn helper_deadline(deadline: Duration) -> Duration {
    #[cfg(feature = "lab")]
    if let Some(short) = crate::labknobs::helper_deadline() {
        return short;
    }
    deadline
}

/// The helper of this mode runs right now (the lab's quit-during-a-helper waits for it).
#[cfg(feature = "lab")]
pub fn helper_running(mode: &str) -> bool {
    HELPER.lock().unwrap_or_else(std::sync::PoisonError::into_inner).as_ref().is_some_and(|(_, m)| m == mode)
}

/// THE EXIT ROAD (TASK-4 step A2 item 3): the helper that runs right now is ended (SIGTERM, 1 s, SIGKILL) by its pid, which is not reaped while this holds
/// the lock (its owner clears it under the same lock before it reaps). No token: the app is ending.
pub fn stop_helper_at_exit() -> Option<u32> {
    let held = HELPER.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    let pid = held.as_ref()?.0;
    unsafe {
        libc::kill(pid as i32, libc::SIGTERM);
    }
    std::thread::sleep(Duration::from_secs(1));
    unsafe {
        libc::kill(pid as i32, libc::SIGKILL);
    }
    Some(pid)
}

/// CL-435 (the outside review): the helper slot is empty once its owner REAPED the helper (the owner clears the slot only after `try_wait` reaped it, under the slot's lock). `stop_helper_at_exit` sends its
/// SIGKILL and returns without waiting; the exit road waits here, bounded, before it arms the abrupt end of a second signal.
pub fn helper_gone() -> bool {
    HELPER.lock().unwrap_or_else(std::sync::PoisonError::into_inner).is_none()
}

/// Poll `done` every `step` until it is true or `bound` has been spent (the time is counted in steps, `pause` does the waiting: a unit test passes a pause that waits for nothing). Whether it was done.
pub fn poll_until(bound: Duration, step: Duration, mut done: impl FnMut() -> bool, mut pause: impl FnMut(Duration)) -> bool {
    let mut spent = Duration::ZERO;
    loop {
        if done() {
            return true;
        }
        if spent >= bound {
            return false;
        }
        pause(step);
        spent += step;
    }
}

/// The arguments of `copy-data` after `--data-dir D` (TASK-3 item 3; feature `updater`: the app without updates never calls copy-data): it stops when its parent goes away. `--parent-pipe`: fd 0 is a pipe whose write end the
/// shell holds and never writes to; when the shell ends for any reason (also SIGKILL, also `_exit`) the kernel closes it, the copier reads EOF and stops
/// (exit 7, nothing left). `--parent-pid` is the second line (the sidecar's own parent watcher).
#[cfg(feature = "updater")]
pub fn copy_args(parent: u32) -> Vec<String> {
    vec!["--parent-pipe".to_string(), "--parent-pid".to_string(), parent.to_string()]
}

/// Start `copy-data` with a PIPED stdin: the caller keeps the returned write end until the child has ended, and only then drops it. stdout is piped (its
/// fixed words), stderr goes to the sidecar log.
#[cfg(feature = "updater")]
pub fn spawn_copy(
    binary: &Path,
    data: &Path,
    err: File,
    register: &mut dyn FnMut(Child),
    token: &StackToken,
) -> std::io::Result<(std::process::ChildStdin, Option<std::process::ChildStdout>)> {
    let mut command = Command::new(binary);
    command
        .arg("copy-data")
        .arg("--data-dir")
        .arg(data)
        .args(copy_args(std::process::id()))
        .env_clear()
        .envs(child_env())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    harden(&mut command, &[]);
    // the spawn and the registration in the copier slot in ONE lifecycle section (A3-1)
    let started = token.while_open(|| {
        let mut child = spawn_child(&mut command)?;
        if let Some(stderr) = child.stderr.take() {
            log_pipe(stderr, err); // CL-439: through the shell's scrub, never the file itself
        }
        let pipe = child.stdin.take().ok_or_else(|| std::io::Error::other("no stdin pipe"))?;
        let stdout = child.stdout.take();
        register(child);
        Ok((pipe, stdout))
    });
    started.unwrap_or_else(|| Err(std::io::Error::other("the app is exiting")))
}

/// What `copy-data --if-migrating` (CL-248 step 2) answered, judged by its exit code AND its own fixed line (fail closed: an exit 0 without one of its lines is NOT a go).
/// Exit 3: the data is newer than this program (no copy was made); exit 8: not enough free space, with the bytes it needs in one fixed line; exit 9: uploaded files are missing, how many of how many; exit 10: data of an earlier database is there and no database; anything else, a deadline
/// (`NO_ANSWER`), a stop (7) or a failure (4): no copy was kept. The caller starts the engine ONLY on `Go`.
#[derive(Debug, PartialEq)]
pub enum Copied {
    Go(&'static str),
    Newer,
    NoRoom(u64),
    FilesGone(u64, u64),
    NoDatabase,
    Failed,
}

/// The copier's COMPLETE line grammar (copydata.py / entry.py `mode_copy_data`), anchored: the whole line, digits only where digits go. A prefix is not enough: anything the copier does not
/// say exactly is not a go.
fn all_digits(text: &str, min: usize, max: usize) -> bool {
    (min..=max).contains(&text.len()) && text.bytes().all(|b| b.is_ascii_digit())
}

/// `[A-Za-z0-9][A-Za-z0-9._+-]{0,63}`: the version in a copy's name (copydata.py `NAME_RE`).
fn copy_version_ok(version: &str) -> bool {
    version.len() <= 64
        && version.chars().next().is_some_and(|c| c.is_ascii_alphanumeric())
        && version.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '+' | '-'))
}

/// `YYYYMMDDTHHMMSSZ`.
fn copy_stamp_ok(stamp: &str) -> bool {
    let b = stamp.as_bytes();
    b.len() == 16 && b[..8].iter().all(u8::is_ascii_digit) && b[8] == b'T' && b[9..15].iter().all(u8::is_ascii_digit) && b[15] == b'Z'
}

/// `crewhub-backup-<version>-<UTC stamp>[-<1 to 3 digits>].tar`
fn copy_name_ok(name: &str) -> bool {
    let Some(core) = name.strip_prefix("crewhub-backup-").and_then(|rest| rest.strip_suffix(".tar")) else {
        return false;
    };
    let Some((head, last)) = core.rsplit_once('-') else {
        return false;
    };
    if copy_stamp_ok(last) {
        return copy_version_ok(head);
    }
    if all_digits(last, 1, 3) {
        if let Some((version, stamp)) = head.rsplit_once('-') {
            return copy_stamp_ok(stamp) && copy_version_ok(version);
        }
    }
    false
}

/// `copy-data ok: <name> (verified; kept the newest <n>)` or `... (verified; kept the newest <n>, removed <m>)`.
fn copy_ok_line(line: &str) -> bool {
    let Some(rest) = line.strip_prefix("copy-data ok: ") else {
        return false;
    };
    let Some((name, tail)) = rest.split_once(" (verified; kept the newest ") else {
        return false;
    };
    let Some(tail) = tail.strip_suffix(')') else {
        return false;
    };
    copy_name_ok(name)
        && match tail.split_once(", removed ") {
            None => all_digits(tail, 1, 3),
            Some((kept, removed)) => all_digits(kept, 1, 3) && all_digits(removed, 1, 6),
        }
}

/// `copy-data: not needed (schema <digits> is current)`.
fn copy_not_needed_line(line: &str) -> bool {
    line.strip_prefix("copy-data: not needed (schema ")
        .and_then(|rest| rest.strip_suffix(" is current)"))
        .is_some_and(|digits| all_digits(digits, 1, 10))
}

/// Fail closed: the answer must be exactly ONE non-empty line of the grammar above, with the exit code that goes with it. Two lines, a leading or trailing space, a forged tail: not a go.
pub fn judge_copy(code: i32, said: &str) -> Copied {
    let mut lines = said.lines().filter(|line| !line.is_empty());
    let (first, more) = (lines.next(), lines.next());
    if code == 3 {
        return Copied::Newer; // the copier's own refusal; the exit code alone is enough (it can only ever lead to a page)
    }
    let (Some(line), None) = (first, more) else {
        return Copied::Failed;
    };
    match code {
        0 if copy_ok_line(line) => Copied::Go("a verified copy was made"),
        0 if copy_not_needed_line(line) => Copied::Go("no copy needed: the data is at this program's schema"),
        0 if line == "copy-data: no database yet: nothing to copy" || line == "copy-data: no data folder yet: nothing to copy" => Copied::Go("nothing to copy: a fresh install"),
        8 => line
            .strip_prefix("copy-data: no room: need ")
            .and_then(|rest| rest.strip_suffix(" bytes"))
            .filter(|digits| all_digits(digits, 1, 20))
            .and_then(|digits| digits.parse::<u64>().ok())
            .filter(|bytes| *bytes > 0)
            .map_or(Copied::Failed, Copied::NoRoom),
        9 => line
            .strip_prefix("copy-data: files gone: ")
            .and_then(|rest| rest.split_once(" of "))
            .filter(|(missing, known)| all_digits(missing, 1, 9) && all_digits(known, 1, 9))
            .and_then(|(missing, known)| Some((missing.parse::<u64>().ok()?, known.parse::<u64>().ok()?)))
            .filter(|(missing, known)| *missing > 0 && missing <= known)
            .map_or(Copied::Failed, |(missing, known)| Copied::FilesGone(missing, known)),
        10 if line == "copy-data: no database" => Copied::NoDatabase,
        _ => Copied::Failed,
    }
}

/// The engine ends with this when crewhub ran here before and its database is not found (`crewhub_loops/has_run.py`, `EXIT_NOT_THERE`).
pub const ENGINE_NO_DATABASE: i32 = 7;
/// What the page `nodatabase` shows under its sentence: the user guide of the release this app belongs to (`build-app.sh --tag`). A build without a tag (a lab build, one from source) names the
/// guide of `main`: that address is always there.
pub fn guide_address(tag: Option<&str>) -> String {
    let release = tag.filter(|tag| {
        let mut numbers = tag.strip_prefix('v').unwrap_or("").split('.');
        tag.contains('.') && numbers.all(|number| all_digits(number, 1, 9))
    });
    format!("https://github.com/EKINSOL-DEV/crewhub/blob/{}/docs/cli-user-guide.md", release.unwrap_or("main"))
}

/// The page for an engine that ended by itself with this exit code.
pub fn ended_word(code: Option<i32>) -> &'static str {
    if code == Some(ENGINE_NO_DATABASE) { "nodatabase" } else { "died" }
}

/// The arguments of the copy before the server starts. `without`: the number of missing files that the page showed when the person chose "Start again".
pub fn start_copy_args(parent: u32, without: Option<u64>) -> Vec<String> {
    let mut args = vec!["copy-data".to_string(), "--if-migrating".to_string(), "--parent-pid".to_string(), parent.to_string()];
    if let Some(missing) = without {
        args.extend(["--without-files".to_string(), missing.to_string()]);
    }
    args
}

/// The lines the `nofiles` page shows under its sentence.
pub fn files_text(missing: u64, known: u64, data: &Path) -> String {
    format!("{missing} of the {known} uploaded files that Crewhub knows are not there. They belong in the folder: {}", data.join("uploads").display())
}

/// The number of missing files that the page `nofiles` shows, and the person's yes to it. Only "Start again" makes the one from the other; every start uses both up, so a yes holds for one
/// start, and another road to a start asks again. In memory only: quitting forgets it.
#[derive(Default)]
pub struct WithoutFiles {
    shown: Option<u64>,
    yes: Option<u64>,
}

impl WithoutFiles {
    pub fn show(&mut self, missing: u64) {
        self.shown = Some(missing);
    }
    /// What a click on "Start again" is a yes to: the number on the page at that moment, None when that page is not there. A click can wait minutes for its turn, and what the page shows by then
    /// is not what the person read.
    pub fn at_the_click(&self) -> Option<u64> {
        self.shown
    }
    pub fn start_again(&mut self, at_the_click: Option<u64>) {
        self.yes = at_the_click;
    }
    pub fn start(&mut self) -> Option<u64> {
        self.shown = None;
        self.yes.take()
    }
}

/// The line the "no room" page shows under its sentence: the space the copy needs, rounded UP (a person is told a number that is enough), in words only.
pub fn space_text(bytes: u64) -> String {
    const MB: u64 = 1_000_000;
    const GB: u64 = 1_000_000_000;
    if bytes >= GB {
        format!("About {} GB of free space is needed.", bytes.div_ceil(GB))
    } else {
        format!("About {} MB of free space is needed.", bytes.div_ceil(MB).max(1))
    }
}

/// Where the bundled program is: `CHL_SIDECAR_BIN` (development and the lab), else inside the app's resources.
pub fn binary(resources: Option<PathBuf>) -> Option<PathBuf> {
    if let Some(path) = std::env::var_os("CHL_SIDECAR_BIN").filter(|v| !v.is_empty()) {
        return Some(PathBuf::from(path)).filter(|p| p.is_file());
    }
    let path = resources?.join("sidecar").join("crewhub-sidecar").join("crewhub-sidecar");
    path.is_file().then_some(path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_exit_road_waits_a_bounded_time_for_the_killed_helper_to_be_reaped() {
        use std::cell::Cell;
        let step = Duration::from_millis(20);
        // reaped at once: no wait at all
        let waited = Cell::new(0u32);
        assert!(poll_until(Duration::from_secs(2), step, || true, |_| waited.set(waited.get() + 1)));
        assert_eq!(waited.get(), 0);
        // reaped after three polls: three pauses, then done
        let polls = Cell::new(0u32);
        let pauses = Cell::new(0u32);
        assert!(poll_until(Duration::from_secs(2), step, || { polls.set(polls.get() + 1); polls.get() > 3 }, |_| pauses.set(pauses.get() + 1)));
        assert_eq!(pauses.get(), 3);
        // never reaped: gives up after the bound (100 steps of 20 ms = 2 s), never waits longer
        let pauses = Cell::new(0u32);
        assert!(!poll_until(Duration::from_secs(2), step, || false, |_| pauses.set(pauses.get() + 1)));
        assert_eq!(pauses.get(), 100);
    }

    #[test]
    fn the_guide_is_that_of_the_release_or_else_of_main() {
        let at = |tag| guide_address(tag).replace("https://github.com/EKINSOL-DEV/crewhub/blob/", "").replace("/docs/cli-user-guide.md", "");
        assert_eq!(at(Some("v2026.12.16.1")), "v2026.12.16.1");
        for none in [None, Some(""), Some("0.3.1"), Some("v"), Some("v1."), Some("v2026.12/x"), Some("develop")] {
            assert_eq!(at(none), "main", "{none:?}");
        }
    }

    #[test]
    fn only_start_again_goes_on_without_the_files_that_the_page_showed() {
        let mut files = WithoutFiles::default();
        files.start_again(files.at_the_click());
        assert_eq!(files.start(), None); // no page was shown: an ordinary "Start again" is no yes
        files.show(12);
        assert_eq!(files.start(), None); // another road to a start (another port, a new launch) asks again
        files.show(12);
        files.start_again(files.at_the_click());
        assert_eq!(files.start(), Some(12));
        assert_eq!(files.start(), None); // and only for that start
        assert_eq!(start_copy_args(7, Some(12)).join(" "), "copy-data --if-migrating --parent-pid 7 --without-files 12");
        assert_eq!(start_copy_args(7, None).join(" "), "copy-data --if-migrating --parent-pid 7");
        assert_eq!(files_text(12, 40, Path::new("/data")), "12 of the 40 uploaded files that Crewhub knows are not there. They belong in the folder: /data/uploads");
    }

    #[test]
    fn a_click_that_waited_is_no_yes_to_a_page_that_came_later() {
        let mut files = WithoutFiles::default();
        assert_eq!(files.start(), None); // the copy runs
        let click = files.at_the_click(); // "Start again" now: it waits for that copy
        files.show(40);
        files.start_again(click);
        assert_eq!(files.start(), None); // nobody read the page with 40: asked again
        files.show(40);
        let (first, second) = (files.at_the_click(), files.at_the_click()); // a double click on 40
        files.start_again(first);
        assert_eq!(files.start(), Some(40));
        files.show(41); // one more is gone meanwhile
        files.start_again(second);
        assert_eq!(files.start(), Some(40)); // still the yes to 40, which is none to 41
    }

    #[test]
    fn the_copy_answer_is_a_go_only_with_exit_0_and_one_complete_line_of_its_own_grammar() {
        for said in [
            "copy-data ok: crewhub-backup-0.1.0-20261015T101010Z.tar (verified; kept the newest 5)\n",
            "copy-data ok: crewhub-backup-0.1.0-20261015T101010Z-2.tar (verified; kept the newest 5)\n",
            "copy-data ok: crewhub-backup-1.2.3+beta_4-20261015T101010Z-17.tar (verified; kept the newest 5, removed 1)\n",
            "copy-data: not needed (schema 78 is current)\n",
            "copy-data: no database yet: nothing to copy\n",
            "copy-data: no data folder yet: nothing to copy\n",
        ] {
            assert!(matches!(judge_copy(0, said), Copied::Go(_)), "{said:?}");
        }
        // forged or damaged lines, every one of them NOT a go: a prefix is not enough
        for said in [
            "",
            "ok\n",
            "copy-data: something else\n",
            "  copy-data ok: crewhub-backup-0.1.0-20261015T101010Z.tar (verified; kept the newest 5)\n",
            "copy-data ok: x\n",
            "copy-data ok: crewhub-backup-0.1.0-20261015T101010Z.tar (verified; kept the newest 5) && rm -rf /\n",
            "copy-data ok: crewhub-backup-0.1.0-20261015T101010Z.tar (verified; kept the newest 5)  \n",
            "copy-data ok: crewhub-backup-0.1.0-20261015T101010Z.tar (verified; kept the newest five)\n",
            "copy-data ok: crewhub-backup-0.1.0-20261015T101010Z.tar (verified; kept the newest 5, removed x)\n",
            "copy-data ok: ../crewhub-backup-0.1.0-20261015T101010Z.tar (verified; kept the newest 5)\n",
            "copy-data ok: crewhub-backup-0.1.0-2026101T101010Z.tar (verified; kept the newest 5)\n",
            "copy-data ok: crewhub-backup-0.1.0-20261015T101010Z-1234.tar (verified; kept the newest 5)\n",
            "copy-data ok: crewhub-backup-0/1-20261015T101010Z.tar (verified; kept the newest 5)\n",
            "copy-data ok: crewhub-backup--20261015T101010Z.tar (verified; kept the newest 5)\n",
            "copy-data ok: crewhub-backup-0.1.0-20261015T101010Z.tar.evil (verified; kept the newest 5)\n",
            "copy-data: not needed (schema 7x is current)\n",
            "copy-data: not needed (schema  is current)\n",
            "copy-data: not needed (schema 7 is current) and more\n",
            "copy-data: not needed (schema 99999999999 is current)\n",
            "copy-data: no database yet: nothing to copy now\n",
            // two lines: a good one cannot launder a second one, in either order
            "copy-data: not needed (schema 7 is current)\ncopy-data ok: evil\n",
            "copy-data ok: evil\ncopy-data: not needed (schema 7 is current)\n",
            "copy-data: not needed (schema 7 is current)\ncopy-data: not needed (schema 7 is current)\n",
        ] {
            assert_eq!(judge_copy(0, said), Copied::Failed, "{said:?}");
        }
        // a failure, a stop, a deadline, an unknown exit: no copy was kept, whatever it printed
        for code in [1, 2, 4, 7, 124, 137, -1] {
            assert_eq!(judge_copy(code, "copy-data: not needed (schema 7 is current)\n"), Copied::Failed, "exit {code}");
        }
        assert_eq!(judge_copy(3, ""), Copied::Newer);
        assert_eq!(judge_copy(10, "copy-data: no database\n"), Copied::NoDatabase);
        assert_eq!(judge_copy(10, ""), Copied::Failed);
        assert_eq!((ended_word(Some(7)), ended_word(Some(1)), ended_word(None)), ("nodatabase", "died", "died"));
        assert_eq!(judge_copy(9, "copy-data: files gone: 12 of 40\n"), Copied::FilesGone(12, 40));
        for said in ["", "copy-data: files gone: 0 of 40\n", "copy-data: files gone: 41 of 40\n", "copy-data: files gone: 12 of 40 more\n", "copy-data: files gone: -1 of 40\n"] {
            assert_eq!(judge_copy(9, said), Copied::Failed, "{said:?}");
        }
        assert_eq!(judge_copy(0, "copy-data: files gone: 12 of 40\n"), Copied::Failed);
    }

    #[test]
    fn a_cut_capture_says_so_and_a_cut_answer_is_never_a_go() {
        // The outside review's case: a good line, blank padding past the cap, then a contradicting line: only the first cap bytes are kept, the capture says it was cut
        let cap = 64;
        let mut said = b"copy-data: not needed (schema 7 is current)\n".to_vec();
        said.resize(cap, b'\n');
        said.extend_from_slice(b"copy-data ok: evil\n");
        let (kept, cut) = (said[..cap].to_vec(), said.len() > cap);
        assert!(cut);
        let text = capture_text(&kept, cut);
        assert!(text.ends_with(&format!("{CUT_LINE}\n")));
        assert_eq!(judge_copy(0, &text), Copied::Failed, "a cut stdout is nocopy even when its kept part is a good line");
        // the same good line, whole: a go
        assert!(matches!(judge_copy(0, &capture_text(b"copy-data: not needed (schema 7 is current)\n", false)), Copied::Go(_)));
        // a non-UTF-8 byte does not panic and is not a go
        assert_eq!(judge_copy(0, &capture_text(b"copy-data: not needed (schema \xff is current)\n", false)), Copied::Failed);
    }

    #[test]
    fn the_capped_reader_cuts_at_the_cap_ends_at_eof_and_lets_go_of_a_pipe_a_grandchild_holds() {
        use std::os::unix::net::UnixStream;
        let never = AtomicBool::new(false);
        // more than the cap: exactly the cap is kept, cut is true, the reader still drains to EOF
        let (mut writer, reader) = UnixStream::pair().unwrap();
        let sender = std::thread::spawn(move || {
            let _ = writer.write_all(&vec![b'x'; 100_000]);
        });
        let (kept, cut) = drain_capped(reader, 1000, None::<crate::logscrub::LogSink<Vec<u8>>>, &never, Duration::from_millis(50));
        sender.join().unwrap();
        assert_eq!((kept.len(), cut), (1000, true));
        // exactly the cap, then EOF: not cut
        let (mut writer, reader) = UnixStream::pair().unwrap();
        writer.write_all(&[b'y'; 1000]).unwrap();
        drop(writer);
        let (kept, cut) = drain_capped(reader, 1000, None::<crate::logscrub::LogSink<Vec<u8>>>, &never, Duration::from_millis(50));
        assert_eq!((kept.len(), cut), (1000, false));
        // the pipe stays open (a grandchild) and the helper ended: the reader gives up after the grace and returns what it has
        let (_holder, reader) = UnixStream::pair().unwrap();
        let ended = AtomicBool::new(true);
        let begun = Instant::now();
        let (kept, cut) = drain_capped(reader, 1000, None::<crate::logscrub::LogSink<Vec<u8>>>, &ended, Duration::from_millis(100));
        assert!(kept.is_empty() && cut && begun.elapsed() < Duration::from_secs(5), "never an EOF: it is cut, whatever was read");
        // a held-open pipe that already carried a good line: cut, and a cut answer is nocopy
        let (mut holder, reader) = UnixStream::pair().unwrap();
        holder.write_all(b"copy-data: not needed (schema 7 is current)\n").unwrap();
        let (kept, cut) = drain_capped(reader, 1000, None::<crate::logscrub::LogSink<Vec<u8>>>, &ended, Duration::from_millis(100));
        assert!(cut && kept.starts_with(b"copy-data: not needed"));
        assert_eq!(judge_copy(0, &capture_text(&kept, cut)), Copied::Failed);
        drop(holder);
    }

    #[test]
    fn past_the_cap_the_log_gets_one_fixed_marker_never_a_silent_cut() {
        use std::os::unix::net::UnixStream;
        let never = AtomicBool::new(false);
        let (mut writer, reader) = UnixStream::pair().unwrap();
        let sender = std::thread::spawn(move || {
            let line = format!("{}\n", "x".repeat(99));
            for _ in 0..1000 {
                if writer.write_all(line.as_bytes()).is_err() {
                    break;
                }
            }
        });
        let mut logged: Vec<u8> = Vec::new();
        let (kept, cut) = drain_capped(reader, 1000, Some(crate::logscrub::LogSink::new(&mut logged)), &never, Duration::from_millis(100));
        sender.join().unwrap();
        assert!(cut && kept.len() == 1000);
        let text = String::from_utf8_lossy(&logged).into_owned();
        assert_eq!(text.matches("helper output cut: over 64 KiB\n").count(), 1, "exactly one marker: {text:?}");
        assert!(text.len() < 1200, "nothing past the cap was written");
    }

    #[test]
    fn the_log_pipes_are_joined_within_a_bound_and_a_stuck_one_is_left() {
        let quick = std::thread::spawn(|| {});
        let stuck = std::thread::spawn(|| std::thread::sleep(Duration::from_millis(400)));
        let begun = Instant::now();
        join_within(vec![quick, stuck], Duration::from_millis(60));
        assert!(begun.elapsed() < Duration::from_millis(300), "the join waited for the stuck thread");
    }

    #[test]
    fn exit_8_needs_its_line_with_a_real_number_and_says_how_much_space() {
        assert_eq!(judge_copy(8, "copy-data: no room: need 3221225472 bytes\n"), Copied::NoRoom(3_221_225_472));
        for said in [
            "",
            "copy-data: no room: need 0 bytes\n",
            "copy-data: no room: need -5 bytes\n",
            "copy-data: no room: need +5 bytes\n",
            "copy-data: no room: need 12 MB\n",
            "copy-data: no room: need 99999999999999999999999 bytes\n",
            "copy-data: no room: need 12 bytes extra\n",
            "copy-data: no room: need 12 bytes\ncopy-data: no room: need 13 bytes\n",
        ] {
            assert_eq!(judge_copy(8, said), Copied::Failed, "{said:?}");
        }
        assert_eq!(space_text(3_221_225_472), "About 4 GB of free space is needed.");
        assert_eq!(space_text(300_000_001), "About 301 MB of free space is needed.");
        assert_eq!(space_text(1), "About 1 MB of free space is needed.");
    }

    #[test]
    fn a_taken_port_is_skipped_and_never_chosen() {
        let held = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let taken = held.local_addr().unwrap().port();
        assert!(!port_free(taken));
        let next = next_free(taken).expect("some port is free");
        assert_ne!(next, taken);
        // (not asked again here: a test running beside this one may bind that very port meanwhile; the probe inside next_free said it was free)
    }

    #[test]
    fn the_wait_for_a_port_is_bounded_and_needs_no_socket_and_no_time() {
        let (total, step) = (Duration::from_secs(5), Duration::from_millis(250));
        // free at once: one probe, no sleep, and what it got is kept
        let (mut probes, mut slept) = (0u32, Duration::ZERO);
        assert_eq!(wait_for(total, step, || { probes += 1; Some("listener") }, |d| slept += d), Some("listener"));
        assert_eq!((probes, slept), (1, Duration::ZERO));
        // taken for two probes, then free: the third gets it after 2 x 250 ms
        let (mut probes, mut slept) = (0u32, Duration::ZERO);
        assert!(wait_for(total, step, || { probes += 1; (probes >= 3).then_some(probes) }, |d| slept += d).is_some());
        assert_eq!((probes, slept), (3, Duration::from_millis(500)));
        // never free (a foreign program): 21 probes and exactly 5 s of waiting, then None
        let (mut probes, mut slept) = (0u32, Duration::ZERO);
        assert!(wait_for(total, step, || { probes += 1; None::<()> }, |d| slept += d).is_none());
        assert_eq!((probes, slept), (21, Duration::from_secs(5)));
        // free on the very last probe still counts
        let (mut probes, mut slept) = (0u32, Duration::ZERO);
        assert!(wait_for(total, step, || { probes += 1; (probes == 21).then_some(()) }, |d| slept += d).is_some());
        assert_eq!(slept, Duration::from_secs(5));
    }

    /// TASK-4 step A2 item 1: binding fails on a port another socket listens on, and the listener the shell got is the child's descriptor 3 (`spawn`'s
    /// pre_exec, checked here with the same calls on a plain command).
    #[test]
    fn the_shell_binds_the_port_and_hands_the_listener_to_the_child_as_fd_3() {
        use std::os::fd::AsRawFd;
        use std::os::unix::process::CommandExt;
        let held = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = held.local_addr().unwrap().port();
        assert!(bind_listener(port).is_err(), "a port another socket listens on is not ours");
        let fd = held.as_raw_fd();
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "test -e /dev/fd/3"]);
        unsafe {
            command.pre_exec(move || {
                let done = if fd == 3 { libc::fcntl(3, libc::F_SETFD, 0) } else { libc::dup2(fd, 3) };
                if done < 0 {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(())
            });
        }
        assert!(status_of(&mut command).unwrap().success(), "the child has descriptor 3");
        let mut plain = Command::new("/bin/sh");
        plain.args(["-c", "test -e /dev/fd/9"]);
        harden(&mut plain, &[]); // as the app starts it: in a plain child another test's socket can be open at 9 (macOS)
        assert!(!status_of(&mut plain).unwrap().success(), "an unrelated descriptor number is not there");
    }

    /// A child run to its end under the spawn lock, as the product starts every process (a test that spawns outside the lock can itself inherit another thread's pipe ends while it is being made).
    fn status_of(command: &mut Command) -> std::io::Result<std::process::ExitStatus> {
        spawn_child(command)?.wait()
    }

    fn output_of(command: &mut Command) -> std::io::Result<std::process::Output> {
        command.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
        spawn_child(command)?.wait_with_output()
    }

    /// What a child says about its descriptor 4, from a `/bin/sh` that redirects from 4: `open`, `ebadf` (the number is not open, as `F_GETFD` failing with EBADF) or `other`. It prints exactly one word.
    /// The check runs IN the child, after its `exec`, so it sees what the child really inherited.
    const FD4_PROBE: &str = r#"err=$({ true <&4; } 2>&1); case "$err" in "") echo open;; *"Bad file descriptor"*) echo ebadf;; *) echo other;; esac"#;

    fn what_the_child_says_about_fd_4(command: &mut Command) -> String {
        command.args(["-c", FD4_PROBE]).env("LC_ALL", "C");
        let output = output_of(command).unwrap();
        assert!(output.status.success(), "the probe did not run to its end in the child");
        String::from_utf8(output.stdout).unwrap().trim().to_string()
    }

    /// The token probe (a perl script; macOS ships /usr/bin/perl): for every descriptor from 3 to 255 the child inherited, except 100 and 200 (planted WITHOUT close-on-exec by a neighbouring test on purpose), it asks `select`
    /// with a ZERO timeout whether the descriptor is readable and only then does ONE `sysread`, so nothing can block (no `O_NONBLOCK`, which would be shared with other holders of the same pipe); a descriptor whose bytes
    /// contain the token is reported as `TOKEN <fd>`. The last line is `DONE <descriptors tried> <tokens found>`. 0, 1 and 2 are the child's own stdin, stdout and stderr that the test set up, and the handles are kept
    /// open so the probe does not close a descriptor it has looked at.
    const TOKEN_PROBE: &str = r#"use strict; my $token = shift; my ($tried, $found, @keep) = (0, 0);
for my $n (3 .. 255) {
  next if $n == 100 || $n == 200;
  open(my $fh, "<&=", $n) or next;
  push @keep, $fh; $tried++;
  my $bits = ''; vec($bits, $n, 1) = 1;
  my $ready = $bits;
  next unless select($ready, undef, undef, 0) > 0;
  my $got = ''; my $len = sysread($fh, $got, 256);
  if (defined $len && $len > 0 && index($got, $token) >= 0) { print "TOKEN $n\n"; $found++; }
}
print "DONE $tried $found\n";"#;

    /// `DONE <tried> <found>` and nothing else: exactly three words separated by single spaces, the last two unsigned decimal integers (no sign, no extra text). `tried` may be 0: a clean child, with every secret
    /// descriptor close-on-exec and 100/200 left out, legitimately has nothing open in 3..255 (the positive controls, not `tried`, prove the probe works).
    fn strict_done_counts(line: &str) -> Option<[usize; 2]> {
        let words: Vec<&str> = line.split(' ').collect();
        let number = |word: &str| (!word.is_empty() && word.bytes().all(|b| b.is_ascii_digit())).then(|| word.parse::<usize>().ok()).flatten();
        match words.as_slice() {
            ["DONE", tried, found] => Some([number(tried)?, number(found)?]),
            _ => None,
        }
    }

    /// The descriptors on which the child can read the token. Fail closed: the child must exit 0 and end with `DONE <tried> <found>` (strictly, see `strict_done_counts`) where `found` is the number of `TOKEN` lines; a missing or garbled answer panics.
    fn descriptors_that_yield_the_token(command: &mut Command, token: &str) -> Vec<i32> {
        command.arg("-e").arg(TOKEN_PROBE).arg(token);
        let output = output_of(command).unwrap();
        assert!(output.status.success(), "the token probe did not run to its end in the child: {:?}", String::from_utf8_lossy(&output.stderr));
        let text = String::from_utf8(output.stdout).unwrap();
        let mut lines: Vec<&str> = text.lines().collect();
        let done = lines.pop().unwrap_or("");
        let counts = strict_done_counts(done).unwrap_or_else(|| panic!("the token probe gave no usable answer: {text:?}"));
        let found: Vec<i32> = lines.iter().map(|line| line.strip_prefix("TOKEN ").and_then(|n| n.parse().ok()).unwrap_or_else(|| panic!("an unexpected line from the token probe: {line:?}"))).collect();
        assert_eq!(found.len(), counts[1], "the token probe's count and its lines differ: {text:?}");
        found
    }

    /// The leak probe needs /usr/bin/perl. Without it the test FAILS (never skips, never passes): a missing probe must not look like "no leak".
    fn require_perl() {
        use std::os::unix::fs::PermissionsExt;
        let usable = std::fs::metadata("/usr/bin/perl").is_ok_and(|meta| meta.is_file() && meta.permissions().mode() & 0o111 != 0)
            && status_of(Command::new("/usr/bin/perl").args(["-e", "1"])).is_ok_and(|status| status.success());
        assert!(usable, "the leak probe needs /usr/bin/perl, which this Mac does not have");
    }

    /// A fresh random token (16 bytes as 32 hex characters), different on every run.
    fn fresh_nonce() -> String {
        let mut bytes = [0u8; 16];
        getrandom::fill(&mut bytes).unwrap();
        bytes.iter().map(|byte| format!("{byte:02x}")).collect()
    }

    /// A close-on-exec pipe (made under the lock) with `token` already written into it; the write end is returned OPEN, so a read end that leaked would have the bytes waiting.
    fn pipe_holding(token: &str) -> (std::os::fd::OwnedFd, std::os::fd::OwnedFd, File) {
        use std::os::fd::AsRawFd;
        let held = fork_guard();
        let (read, write) = cloexec_pipe(&held).unwrap();
        let copy = high_dup(read.as_raw_fd()).unwrap();
        drop(held);
        let mut writer = File::from(write);
        writer.write_all(token.as_bytes()).unwrap();
        (read, copy, writer)
    }

    /// Gives a command the descriptor `from` as number `to` (the `dup2` in `pre_exec`, as `spawn` does for the engine). `dup2(n, n)` does nothing and leaves close-on-exec on, so the flag is cleared on `to`
    /// explicitly (`fcntl` is async-signal-safe): "give descriptor N to the child" is then right even when `from == to`. The product (the secret copy, at 10 or higher, given at 4) never has `from == to`.
    fn give(command: &mut Command, from: i32, to: i32) {
        use std::os::unix::process::CommandExt;
        unsafe {
            command.pre_exec(move || {
                if libc::dup2(from, to) < 0 || libc::fcntl(to, libc::F_SETFD, 0) < 0 {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(())
            });
        }
    }

    /// CL-321: the secret pipe's read end reaches the child that is given it as descriptor 4, and NO other child. In this order, in one thread: (1) the token is written into the pipe and the write end stays
    /// OPEN (no EOF), so a leaked read end would have the bytes waiting; (2) a child that is NOT given the secret runs the token probe on every descriptor it inherited (except the planted 100 and 200): none may
    /// yield the token, whatever its number (a `high_dup` that lost its close-on-exec would show up at 10 or higher); (3) only then the intended child drains the pipe to EOF and reports the token, which must equal it.
    /// The probe is proven able to find a leak: the same probe finds a token on descriptor 4 and on descriptor 12 of children that ARE given a (second) pipe. No inode (on macOS a pipe's inode seen through
    /// `/dev/fd` in another process is not the one `fstat` gives here), and nothing is asserted about which other descriptors are open in it. The plain child that runs the token probe is NOT `harden()`ed: every child here starts through
    /// `spawn_child`, which takes the spawn lock and nothing else, so only close-on-exec plus the lock decide what the plain child inherits. The wait for the intended child is bounded (10 s, then the child is killed),
    /// so a write end held open by another child fails the run instead of hanging it.
    #[test]
    fn the_secret_pipe_reaches_only_the_child_that_is_given_it() {
        use std::os::fd::AsRawFd;
        require_perl();
        let nonce = fresh_nonce();
        let (read, copy, mut writer) = pipe_holding(&nonce);
        // the probe looks at 3..255 except 100 and 200: the secret's descriptors must sit where it looks, or a regressed copy could hide in a blind spot
        assert!(copy.as_raw_fd() >= 10, "the high copy is below 10");
        for fd in [read.as_raw_fd(), copy.as_raw_fd()] {
            assert!((3..256).contains(&fd) && fd != 100 && fd != 200, "a secret descriptor ({fd}) sits where the token probe does not look");
        }
        // (2) a child that is NOT given the secret: no inherited descriptor yields the token, before anything drains it
        let leaked = descriptors_that_yield_the_token(&mut Command::new("/usr/bin/perl"), &nonce);
        assert!(leaked.is_empty(), "a child that is not given the secret can read it on descriptors {leaked:?}");
        // and no plain child can inherit an end of the pipe, whatever its number: all three have close-on-exec (the write end holds no token, so the probe above cannot see it)
        for (what, fd) in [("read end", read.as_raw_fd()), ("high copy", copy.as_raw_fd()), ("write end", writer.as_raw_fd())] {
            assert_eq!(unsafe { libc::fcntl(fd, libc::F_GETFD) }, libc::FD_CLOEXEC, "the {what} of the secret pipe has no close-on-exec");
        }
        // number 4 itself is asked of a child as the app starts it. In a plain one another test's socket can be open there: macOS sets close-on-exec on a socket only after it is made, and not under the spawn lock
        let mut as_started = Command::new("/bin/sh");
        harden(&mut as_started, &[]);
        assert_eq!(what_the_child_says_about_fd_4(&mut as_started), "ebadf", "a child as the app starts it, not given the secret, has a descriptor 4");
        // the probe can find a token: a child given a second pipe's read end as 4, and as 12, shows it there
        let other = fresh_nonce();
        let (read2, copy2, mut writer2) = pipe_holding(&other);
        let mut at_4 = Command::new("/usr/bin/perl");
        give(&mut at_4, copy2.as_raw_fd(), 4);
        assert_eq!(descriptors_that_yield_the_token(&mut at_4, &other), vec![4], "the probe did not find the token on descriptor 4 of the child that is given it");
        writer2.write_all(other.as_bytes()).unwrap(); // the first control read the token out of the pipe: put it back
        let mut at_12 = Command::new("/usr/bin/perl");
        give(&mut at_12, copy2.as_raw_fd(), 12);
        assert_eq!(descriptors_that_yield_the_token(&mut at_12, &other), vec![12], "the probe did not find the token on a high descriptor");
        writer2.write_all(other.as_bytes()).unwrap();
        // `from == to`: the copy IS the target number (`dup2(n, n)` does nothing; `give` must clear close-on-exec itself)
        let own = copy2.as_raw_fd();
        assert!((3..256).contains(&own) && own != 100 && own != 200, "the second pipe's copy ({own}) sits where the token probe does not look");
        let mut on_itself = Command::new("/usr/bin/perl");
        give(&mut on_itself, own, own);
        assert_eq!(descriptors_that_yield_the_token(&mut on_itself, &other), vec![own], "the probe did not find the token on a descriptor given at its own number");
        // (3) the intended child drains it and reports it
        let mut given = Command::new("/bin/sh");
        given.args(["-c", "cat <&4"]).stdout(Stdio::piped());
        give(&mut given, copy.as_raw_fd(), 4);
        let mut child = spawn_child(&mut given).unwrap();
        writer.flush().unwrap();
        drop(writer); // the only write end: the child's `cat` sees EOF only if no copy of it leaked into the child
        let begun = Instant::now();
        let status = loop {
            if let Some(status) = child.try_wait().unwrap() {
                break status;
            }
            if begun.elapsed() > Duration::from_secs(10) {
                let _ = child.kill();
                panic!("the child never saw EOF: a copy of the write end leaked into it");
            }
            std::thread::sleep(Duration::from_millis(20));
        };
        assert!(status.success());
        let mut reported = String::new();
        child.stdout.take().unwrap().read_to_string(&mut reported).unwrap();
        assert_eq!(reported, nonce, "the child that is given the secret did not read back the token that was written");
        // and the probe's `open` word for fd 4, in a child that is given it (the second pipe)
        let mut probed = Command::new("/bin/sh");
        give(&mut probed, copy2.as_raw_fd(), 4);
        assert_eq!(what_the_child_says_about_fd_4(&mut probed), "open", "the descriptor probe does not see the descriptor 4 of a child that is given one");
        drop((read, copy, read2, copy2, writer2));
    }

    /// The descriptor numbers (3 up to 255) a command's child has open, listed by a shell; `leaked` are descriptors without close-on-exec made in this process.
    fn fds_the_child_has(command: &mut Command) -> Vec<i32> {
        command
            .args(["-c", "n=3; while [ $n -lt 256 ]; do [ -e /dev/fd/$n ] && echo $n; n=$((n+1)); done"])
            .stdout(Stdio::piped());
        let output = output_of(command).unwrap();
        String::from_utf8(output.stdout).unwrap().lines().map(|line| line.parse().unwrap()).collect()
    }

    /// Two descriptors WITHOUT close-on-exec at numbers 100 and above (what a library or an old code path could leave open in the shell).
    fn leak_two() -> (i32, i32) {
        let null = File::open("/dev/null").unwrap();
        use std::os::fd::AsRawFd;
        let one = unsafe { libc::fcntl(null.as_raw_fd(), libc::F_DUPFD, 100) };
        let two = unsafe { libc::fcntl(null.as_raw_fd(), libc::F_DUPFD, 200) };
        assert!(one >= 100 && two >= 200);
        (one, two)
    }

    /// CL-339: the control (a plain command inherits a descriptor that has no close-on-exec), then every kind of child the app starts: with `harden` and
    /// `keep` empty it sees NO descriptor above 2, and the engine's kind sees exactly 3 and 4 (the two `dup2` targets) and nothing else.
    #[test]
    fn a_hardened_child_sees_no_descriptor_above_2_and_the_engine_only_3_and_4() {
        use std::os::unix::process::CommandExt;
        let (one, two) = leak_two();
        let control = fds_the_child_has(&mut Command::new("/bin/sh"));
        assert!(control.contains(&one) && control.contains(&two), "the control child inherits the leaks: {control:?}");
        let mut plain = Command::new("/bin/sh");
        harden(&mut plain, &[]);
        assert_eq!(fds_the_child_has(&mut plain), Vec::<i32>::new(), "a hardened child has nothing above 2");
        let mut engine = Command::new("/bin/sh");
        unsafe {
            engine.pre_exec(move || if libc::dup2(one, 3) < 0 || libc::dup2(two, 4) < 0 { Err(std::io::Error::last_os_error()) } else { Ok(()) });
        }
        harden(&mut engine, &[3, 4]);
        assert_eq!(fds_the_child_has(&mut engine), vec![3, 4], "the engine's child has exactly 3 and 4");
        // a failed exec is still reported as an error (std's own close-on-exec pipe keeps working)
        let mut missing = Command::new("/nonexistent/program-for-cl-339");
        harden(&mut missing, &[]);
        assert!(spawn_child(&mut missing).is_err());
        unsafe {
            libc::close(one);
            libc::close(two);
        }
    }

    #[test]
    fn the_child_environment_has_only_fixed_names() {
        let names: Vec<String> = child_env().into_iter().map(|(name, _)| name).collect();
        assert!(names.contains(&"PATH".to_string()));
        assert!(names.iter().all(|n| ["HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "PATH"].contains(&n.as_str())));
    }

    /// TASK-4 step A3-7: the helper's answer is capped (and says when it was cut) and a pipe kept open by a grandchild cannot hold the caller: the reader is joined within PIPE_GRACE.
    #[test]
    fn a_helper_answer_is_capped_and_its_wait_is_bounded() {
        let mut producer = Command::new("/bin/sh");
        producer.args(["-c", "head -c 200000 /dev/zero | tr '\\0' x"]).stdout(Stdio::piped());
        let mut child = spawn_child(&mut producer).unwrap();
        let stdout = child.stdout.take().unwrap();
        let ended = Arc::new(AtomicBool::new(false));
        let flag = Arc::clone(&ended);
        let reader = std::thread::spawn(move || drain_capped(stdout, HELPER_OUTPUT_CAP as usize, None::<crate::logscrub::LogSink<Vec<u8>>>, &flag, PIPE_GRACE));
        let _ = child.wait();
        ended.store(true, Ordering::SeqCst);
        let begun = Instant::now();
        let (kept, cut) = reader.join().unwrap();
        assert!(begun.elapsed() < Duration::from_millis(2500), "the wait for the answer is bounded");
        assert!(kept.len() as u64 <= HELPER_OUTPUT_CAP, "the answer is capped");
        assert!(cut, "and a cut says so");
    }

    #[test]
    fn serve_says_whether_the_build_has_an_update_key_and_nothing_else_changes() {
        let on = serve_args(8091, 42, "owner", true);
        let off = serve_args(8091, 42, "owner", false);
        assert_eq!(on, ["--port", "8091", "--parent-pid", "42", "--owner-id", "owner", "--updater", "on", "--listen-fd", "3", "--secret-fd", "4"]);
        assert_eq!(off, ["--port", "8091", "--parent-pid", "42", "--owner-id", "owner", "--updater", "off", "--listen-fd", "3", "--secret-fd", "4"]);
    }

    #[cfg(feature = "lab")]
    #[test]
    fn the_lab_stub_program_is_exactly_two_more_arguments() {
        assert_eq!(lab_trust_args("/lab/home/stub"), ["--trust-program", "claude=/lab/home/stub"]);
    }

    #[cfg(feature = "updater")]
    #[test]
    fn copy_data_is_told_its_parent_twice() {
        assert_eq!(copy_args(42), ["--parent-pipe", "--parent-pid", "42"]);
    }

    #[test]
    fn only_the_shape_of_a_setup_code_is_handed_on() {
        let code = format!("chs_{}", "A1_-".repeat(11).chars().take(43).collect::<String>());
        assert!(valid_code(&code));
        assert!(!valid_code("chs_short"));
        assert!(!valid_code(&format!("chs_{}", "a".repeat(44))));
        assert!(!valid_code(&format!("xyz_{}", "a".repeat(43))));
        assert!(!valid_code(&format!("chs_{}&", "a".repeat(42))));
    }

    #[test]
    fn nothing_listens_means_not_healthy() {
        let free = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = free.local_addr().unwrap().port();
        drop(free);
        assert!(!healthy(port));
    }
}
