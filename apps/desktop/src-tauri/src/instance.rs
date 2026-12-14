//! **NOT compiled on Linux (no Rust toolchain on the box that wrote this): a Mac task compiles it and runs `cargo test` first.**
//!
//! CL-324 / CL-359: ONE running app per data folder, decided by a LOCK. A FIFO only carries "show your window" to the first copy. Everything lives INSIDE the claimed data folder, never in the system's
//! shared temp folder. std and libc only.
//!
//! The Tauri single-instance plugin (2.5.2) puts its socket in the system's shared temp folder on macOS (`<identifier>_si.sock`) and has no setting for another place. A socket is also the wrong thing to decide
//! "who runs" by, and it has a path limit (103 bytes on macOS: a long account name made the app refuse to start). So:
//!   1. `<data>/instance.lock` (0600, opened relative to the claimed folder's descriptor with O_NOFOLLOW) gets an exclusive `flock(LOCK_EX | LOCK_NB)` at the very start, BEFORE the folder's marker is written (lock first,
//!      marker after, under it: `datadir::claim_in`; there is no separate road for a second launch). Whoever holds it IS the instance; the kernel drops it when the process dies, so there is no stale case. It is taken
//!      BEFORE the window is made: a second launch makes no window and no WebKit. FAIL CLOSED: when the lock cannot be had at all (the lock file is a link or not ours, flock fails) `acquire` says why and the app does NOT
//!      start. There is no path-length case any more.
//!   2. The holder alone makes `<data>/instance.fifo` (0600), a FIFO, and reads it: a line `show` calls the window's `show_window`; every other byte is ignored. Every step is relative to the folder's descriptor and
//!      refuses a link (`O_NOFOLLOW`, `fstatat` without following), so the name is never followed anywhere; the FIFO is made with `mkfifoat` RELATIVE to the folder's descriptor (Linux: libc; macOS: looked up at runtime with `dlsym`, it exists from macOS 13; absent = no FIFO, one note, the app runs without "show"); no path is used for it anywhere.
//!      The holder also keeps one write end of its own, so its reader never sees end-of-file. Anything wrong with the FIFO (a name taken by something that is not ours, a failure) is SAID and the app runs without "show":
//!      it is never a refusal to start.
//!   3. A second launch (lock busy) opens the FIFO for writing (`O_WRONLY | O_NONBLOCK | O_NOFOLLOW`: no reader = ENXIO at once, it never waits), checks it is a FIFO of ours, writes `show\n` once (under PIPE_BUF: atomic)
//!      and ENDS, whatever happened: the lock says one instance runs, so there is never a second window.
//!   4. At exit the holder removes the FIFO only if it is still the one it made (same device and inode), then lets the lock go.
//!   5. THE LIMIT OF ANY UNLINK: there is no race-free unlink on POSIX (check the entry, then remove it by name). Here only the SAME uid can swap an entry inside the 0700 claimed folder, and that uid already owns every file in it
//!      (the database, the keys): the check is kept to catch a stale or foreign leftover, not to stop its own user.
//!   6. UPGRADE: an `instance.sock` that an earlier build (the socket version) left is removed by the holder when it is a socket of ours (looked at without following a link); anything else of that name is left alone and said.
//! **A FIFO has no peer credentials: who may write "show" is decided by the folder alone** (claimed 0700 and ours by `datadir::open_folder`); a writer can do nothing but ask the window to show itself.

use std::ffi::CString;
use std::fs::File;
use std::io::{ErrorKind, Read, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::sync::{Mutex, PoisonError};
use std::time::Duration;

use crate::datadir;

/// What the lock waits for, in all: an update's or a restart's new process may start a moment before the old one let go of it.
const LOCK_TRIES: u32 = 6;
const LOCK_STEP: Duration = Duration::from_millis(250);
const LOCK_NAME: &str = datadir::INSTANCE_LOCK;
const FIFO_NAME: &str = datadir::INSTANCE_FIFO;
/// The name an earlier build's socket had (CL-324): a leftover of ours is removed, anything else is left alone.
const LEGACY_SOCKET_NAME: &str = datadir::INSTANCE_SOCKET;
const SHOW: &[u8] = b"show";
/// A request line is at most this many bytes; a longer line is ignored whole.
const MAX_LINE: usize = 16;
/// At most one `show_window` per this long: requests in between are read and dropped (a flood of `show` lines cannot make the window flash).
const SHOW_EVERY: Duration = Duration::from_millis(500);
/// The two lines the reader reports (the shell writes them to shell.log through `note`), so the lab can read that the first copy reacted.
pub const NOTE_SHOWN: &str = "single instance: a second launch asked: the window is shown";
pub const NOTE_DROPPED: &str = "single instance: a show request within 500 ms: dropped";
/// CL-375: a flood of requests from the same user writes a BOUNDED number of lines. The first dropped request of an interval writes NOTE_DROPPED (the exact text above); the others of the same interval are only
/// COUNTED, and the next request after DROP_NOTE_EVERY writes ONE summary line with the count (a new text, `summary_note`) before its own line.
const DROP_NOTE_EVERY: Duration = Duration::from_secs(10);

/// What the holder made besides the lock: the reader to serve (None: no "show", see `notes`) and the things it said about the FIFO and the old socket.
pub struct Fifo {
    pub reader: Option<File>,
    pub notes: Vec<String>,
}

pub enum Instance {
    /// This process holds the lock: it is THE instance. The FIFO (only to be asked to show the window) is made after it: a problem there is in `Fifo::notes` and does not stop the app.
    First(Fifo),
    /// Another process holds the lock: this one asks the first to show its window and ends.
    Second,
}

struct Held {
    _lock: File,
    folder: File,             // a duplicate of the claimed folder's descriptor: the FIFO is removed relative to it
    fifo: Option<(u64, u64)>, // device and inode of the FIFO this process made
    _writer: Option<File>,    // this process's own write end, so its reader never sees end-of-file
}

/// The lock (and so the FIFO) of THIS process, for as long as it is the instance.
static HELD: Mutex<Option<Held>> = Mutex::new(None);

fn euid() -> u32 {
    unsafe { libc::geteuid() }
}

fn cname(name: &str) -> std::io::Result<CString> {
    CString::new(name).map_err(|_| std::io::Error::new(ErrorKind::InvalidInput, "a name with a NUL byte"))
}

fn openat_in(dir: &File, name: &str, flags: i32, mode: u32) -> std::io::Result<File> {
    let name = cname(name)?;
    let fd = unsafe { libc::openat(dir.as_raw_fd(), name.as_ptr(), flags | libc::O_CLOEXEC, mode as libc::c_uint) };
    if fd < 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(unsafe { File::from_raw_fd(fd) })
    }
}

fn unlinkat_in(dir: &File, name: &str) -> std::io::Result<()> {
    let name = cname(name)?;
    if unsafe { libc::unlinkat(dir.as_raw_fd(), name.as_ptr(), 0) } < 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

/// What a name in the folder is, looked at WITHOUT following a link: (file type bits, owner, device, inode). `None`: there is nothing of that name.
struct Entry {
    kind: u32,
    uid: u32,
    dev: u64,
    ino: u64,
}

fn lstat_in(dir: &File, name: &str) -> std::io::Result<Option<Entry>> {
    let name = cname(name)?;
    let mut info: libc::stat = unsafe { std::mem::zeroed() };
    let rc = unsafe { libc::fstatat(dir.as_raw_fd(), name.as_ptr(), &mut info, libc::AT_SYMLINK_NOFOLLOW) };
    if rc < 0 {
        let error = std::io::Error::last_os_error();
        return if error.kind() == ErrorKind::NotFound { Ok(None) } else { Err(error) };
    }
    Ok(Some(Entry { kind: info.st_mode as u32 & libc::S_IFMT as u32, uid: info.st_uid as u32, dev: info.st_dev as u64, ino: info.st_ino as u64 }))
}

fn fstat_file(file: &File) -> std::io::Result<Entry> {
    let mut info: libc::stat = unsafe { std::mem::zeroed() };
    if unsafe { libc::fstat(file.as_raw_fd(), &mut info) } < 0 {
        return Err(std::io::Error::last_os_error());
    }
    Ok(Entry { kind: info.st_mode as u32 & libc::S_IFMT as u32, uid: info.st_uid as u32, dev: info.st_dev as u64, ino: info.st_ino as u64 })
}

fn is_fifo_of_ours(entry: &Entry) -> bool {
    entry.kind == libc::S_IFIFO as u32 && entry.uid == euid()
}

fn is_socket_of_ours(entry: &Entry) -> bool {
    entry.kind == libc::S_IFSOCK as u32 && entry.uid == euid()
}

/// Take the lock, relative to the claimed folder's descriptor `dir`. `Ok(None)`: it is held by another process. An `Err` is ONE sentence for the page (what is wrong and what to do): the app does not start
/// without a lock it could take.
fn take_lock(dir: &File) -> Result<Option<File>, String> {
    take_lock_with(dir, LOCK_TRIES, LOCK_STEP)
}

/// `take_lock` with its waiting made explicit (the tests wait for nothing).
fn take_lock_with(dir: &File, tries: u32, step: Duration) -> Result<Option<File>, String> {
    let file = datadir::lock_file_in(dir).map_err(|e| format!("the lock file {LOCK_NAME} in the data folder could not be opened ({e}): remove it if it is a link or not yours, then choose Crewhub > Start again"))?;
    let info = fstat_file(&file).map_err(|e| format!("the lock file {LOCK_NAME} could not be looked at ({e}): choose Crewhub > Start again"))?;
    if info.kind != libc::S_IFREG as u32 || info.uid != euid() {
        return Err(format!("the lock file {LOCK_NAME} in the data folder is not a file of yours: remove it, then choose Crewhub > Start again"));
    }
    for attempt in 0..tries {
        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc == 0 {
            return Ok(Some(file));
        }
        let error = std::io::Error::last_os_error();
        if error.kind() != ErrorKind::WouldBlock {
            return Err(format!("the data folder cannot be locked ({error}): it may be on a disk that does not support locks; move it to a local disk, then choose Crewhub > Start again"));
        }
        if attempt + 1 < tries {
            std::thread::sleep(step);
        }
    }
    Ok(None)
}

/// The holder removes what an earlier run left under `name`, ONLY if it is of the wanted kind and ours (looked at without following a link). `Ok(true)`: removed or nothing there. `Ok(false)`: something else is
/// there and was left alone (said in `notes`).
fn remove_leftover(dir: &File, name: &str, want: fn(&Entry) -> bool, notes: &mut Vec<String>) -> bool {
    match lstat_in(dir, name) {
        Ok(None) => true,
        Ok(Some(entry)) if want(&entry) => match unlinkat_in(dir, name) {
            Ok(()) => true,
            Err(error) => {
                notes.push(format!("single instance: the leftover {name} could not be removed ({error})"));
                false
            }
        },
        Ok(Some(_)) => {
            notes.push(format!("single instance: {name} in the data folder is not ours (a link, another kind of file or another user's): left alone"));
            false
        }
        Err(error) => {
            notes.push(format!("single instance: {name} could not be looked at ({error})"));
            false
        }
    }
}

/// Make the FIFO RELATIVE to the claimed folder's descriptor. NEVER by path: a path is resolved again from the root, and a parent swapped meanwhile would put the FIFO outside the folder.
#[cfg(target_os = "linux")]
fn make_fifo(dir: &File, name: &str) -> std::io::Result<()> {
    let name = cname(name)?;
    if unsafe { libc::mkfifoat(dir.as_raw_fd(), name.as_ptr(), 0o600) } < 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

/// macOS: `mkfifoat` exists from macOS 13, and the app has no `minimumSystemVersion` (Tauri's default is 10.13), so it is NOT linked statically (dyld would fail at launch on an older Mac): it is looked up at RUNTIME
/// with `dlsym`. If it is not there, `make_fifo` says so and the holder runs without "show" (a note, never a refusal).
#[cfg(target_os = "macos")]
fn make_fifo(dir: &File, name: &str) -> std::io::Result<()> {
    type MkfifoAt = unsafe extern "C" fn(libc::c_int, *const libc::c_char, libc::mode_t) -> libc::c_int;
    let symbol = unsafe { libc::dlsym(libc::RTLD_DEFAULT, b"mkfifoat\0".as_ptr() as *const libc::c_char) };
    if symbol.is_null() {
        return Err(std::io::Error::new(ErrorKind::Unsupported, "mkfifoat is not in this macOS (it exists from macOS 13)"));
    }
    let mkfifoat: MkfifoAt = unsafe { std::mem::transmute::<*mut libc::c_void, MkfifoAt>(symbol) };
    let name = cname(name)?;
    if unsafe { mkfifoat(dir.as_raw_fd(), name.as_ptr(), 0o600) } < 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

#[cfg(not(any(target_os = "linux", target_os = "macos")))]
fn make_fifo(_dir: &File, _name: &str) -> std::io::Result<()> {
    Err(std::io::Error::new(ErrorKind::Unsupported, "no FIFO on this platform"))
}

fn clear_nonblock(file: &File) -> std::io::Result<()> {
    let flags = unsafe { libc::fcntl(file.as_raw_fd(), libc::F_GETFL) };
    if flags < 0 || unsafe { libc::fcntl(file.as_raw_fd(), libc::F_SETFL, flags & !libc::O_NONBLOCK) } < 0 {
        return Err(std::io::Error::last_os_error());
    }
    Ok(())
}

/// The holder makes the FIFO and its reader: removes a leftover FIFO and a leftover old socket of ours, makes `instance.fifo` 0600, opens it for reading (`O_NONBLOCK|O_NOFOLLOW`, then judged on the opened
/// descriptor: a FIFO of ours), opens its own write end, remembers the device and inode. Nothing here refuses the start: every problem is a note and `reader: None`.
fn bind_fifo(dir: &File) -> (Fifo, Option<(u64, u64)>, Option<File>) {
    let mut notes = Vec::new();
    remove_leftover(dir, LEGACY_SOCKET_NAME, is_socket_of_ours, &mut notes); // upgrade from the socket build; a foreign entry of that name is only said
    let none = |notes: Vec<String>| (Fifo { reader: None, notes }, None, None);
    if !remove_leftover(dir, FIFO_NAME, is_fifo_of_ours, &mut notes) {
        return none(notes);
    }
    if let Err(error) = make_fifo(dir, FIFO_NAME) {
        notes.push(format!("single instance: {FIFO_NAME} could not be made ({error}): a second launch cannot ask this one to show its window"));
        return none(notes);
    }
    let reader = match openat_in(dir, FIFO_NAME, libc::O_RDONLY | libc::O_NONBLOCK | libc::O_NOFOLLOW, 0) {
        Ok(file) => file,
        Err(error) => {
            notes.push(format!("single instance: {FIFO_NAME} could not be opened ({error}): a second launch cannot ask this one to show its window"));
            return none(notes);
        }
    };
    let made = match fstat_file(&reader) {
        Ok(entry) if is_fifo_of_ours(&entry) => entry,
        _ => {
            notes.push(format!("single instance: {FIFO_NAME} is not a FIFO of ours: not used"));
            return none(notes);
        }
    };
    unsafe { libc::fchmod(reader.as_raw_fd(), 0o600) }; // mkfifo applies the umask: the mode is made exact on the opened descriptor
    let writer = match openat_in(dir, FIFO_NAME, libc::O_WRONLY | libc::O_NONBLOCK | libc::O_NOFOLLOW, 0) {
        Ok(file) => file,
        Err(error) => {
            notes.push(format!("single instance: {FIFO_NAME} could not be opened for writing by its holder ({error}): not used"));
            return none(notes);
        }
    };
    if clear_nonblock(&reader).is_err() {
        notes.push(format!("single instance: {FIFO_NAME} could not be made blocking: not used"));
        return none(notes);
    }
    (Fifo { reader: Some(reader), notes }, Some((made.dev, made.ino)), Some(writer))
}

/// Take the lock and, as the holder, make the FIFO. `dir` is the claimed folder's descriptor. `Ok(Second)`: the lock is held by another process. An `Err` is ONE sentence for the page: the app does not start without
/// a lock it could take.
pub fn acquire(dir: &File) -> Result<Instance, String> {
    let Some(lock) = take_lock(dir)? else {
        return Ok(Instance::Second);
    };
    // THE instance from here on: the lock is kept for the life of the process, whatever happens to the FIFO
    let (fifo, identity, writer) = bind_fifo(dir);
    let folder = dir.try_clone().map_err(|e| format!("the data folder could not be kept open ({e}): choose Crewhub > Start again"))?;
    *HELD.lock().unwrap_or_else(PoisonError::into_inner) = Some(Held { _lock: lock, folder, fifo: identity, _writer: writer });
    Ok(Instance::First(fifo))
}

/// Does THIS process hold the instance lock? (`boot_locked` asks before every claim: also on Start again.)
pub fn held() -> bool {
    HELD.lock().unwrap_or_else(PoisonError::into_inner).is_some()
}

/// The second launch: ask the first to show its window. Only a FIFO of ours (no link) is written to, with `O_NONBLOCK`: with nobody reading, `open` fails at once with ENXIO and nothing waits. The caller ends
/// whatever this answers (a sentence for the log on failure).
pub fn ask_to_show(dir: &File) -> Result<(), String> {
    let mut fifo = match openat_in(dir, FIFO_NAME, libc::O_WRONLY | libc::O_NONBLOCK | libc::O_NOFOLLOW, 0) {
        Ok(file) => file,
        Err(error) if error.raw_os_error() == Some(libc::ENXIO) => return Err(format!("{FIFO_NAME} has no reader (ENXIO): the first copy does not listen")),
        Err(error) if error.kind() == ErrorKind::NotFound => return Err(format!("{FIFO_NAME} is not there: the first copy does not listen")),
        Err(error) => return Err(format!("{FIFO_NAME} could not be opened ({error})")),
    };
    match fstat_file(&fifo) {
        Ok(entry) if is_fifo_of_ours(&entry) => {}
        _ => return Err(format!("{FIFO_NAME} is not a FIFO of ours: nothing was sent")),
    }
    fifo.write_all(b"show\n").map_err(|e| format!("{FIFO_NAME} could not be written to ({e})"))
}

/// The text of the summary line: how many requests were dropped (and counted, not written) since the last dropped-note.
pub fn summary_note(count: u32) -> String {
    format!("single instance: {count} more show requests were dropped and counted since the last note")
}

/// What to do with each `show` request, decided from the time it arrived (`now` is passed in, so the tests drive the clock and wait for nothing): at most one window show per SHOW_EVERY; the dropped ones write at
/// most one NOTE_DROPPED per DROP_NOTE_EVERY and are otherwise counted into one summary line.
struct Coalescer {
    last_shown: Option<std::time::Instant>,
    last_drop_note: Option<std::time::Instant>,
    unreported: u32,
}

impl Coalescer {
    fn new() -> Self {
        Coalescer { last_shown: None, last_drop_note: None, unreported: 0 }
    }

    /// (show the window?, the notes to write, in order).
    fn request(&mut self, now: std::time::Instant) -> (bool, Vec<String>) {
        let mut notes = Vec::new();
        let note_due = self.last_drop_note.map_or(true, |at| now.saturating_duration_since(at) >= DROP_NOTE_EVERY);
        if self.last_shown.map_or(true, |at| now.saturating_duration_since(at) >= SHOW_EVERY) {
            self.last_shown = Some(now);
            if self.unreported > 0 && note_due {
                notes.push(summary_note(self.unreported));
                self.unreported = 0;
                self.last_drop_note = Some(now);
            }
            notes.push(NOTE_SHOWN.to_string());
            return (true, notes);
        }
        if note_due {
            if self.unreported > 0 {
                notes.push(summary_note(self.unreported));
                self.unreported = 0;
            }
            notes.push(NOTE_DROPPED.to_string());
            self.last_drop_note = Some(now);
        } else {
            self.unreported = self.unreported.saturating_add(1);
        }
        (false, notes)
    }
}

/// Answer "show" for as long as the app runs (`on_note` reports what was done with each request: NOTE_SHOWN or NOTE_DROPPED); anything else is ignored. `reader` is blocking, and the holder keeps its own write end open, so a read never returns end-of-file; if it ever does, or fails, the loop
/// waits a moment rather than spin. A line is at most MAX_LINE bytes: a longer one is dropped whole.
pub fn serve(mut reader: File, on_show: impl Fn(), on_note: impl Fn(&str)) {
    let mut line: Vec<u8> = Vec::with_capacity(MAX_LINE);
    let mut too_long = false;
    let mut coalescer = Coalescer::new();
    let mut chunk = [0u8; 64];
    loop {
        match reader.read(&mut chunk) {
            Ok(0) => std::thread::sleep(Duration::from_millis(100)),
            Ok(count) => {
                for &byte in &chunk[..count] {
                    if byte == b'\n' {
                        if !too_long && line == SHOW {
                            let (show, notes) = coalescer.request(std::time::Instant::now());
                            if show {
                                on_show();
                            }
                            for text in &notes {
                                on_note(text);
                            }
                        }
                        line.clear();
                        too_long = false;
                    } else if line.len() < MAX_LINE {
                        line.push(byte);
                    } else {
                        too_long = true;
                    }
                }
            }
            Err(error) if error.kind() == ErrorKind::Interrupted => {}
            Err(_) => std::thread::sleep(Duration::from_millis(100)),
        }
    }
}

/// The app ends (`RunEvent::Exit`, also the one `AppHandle::restart` and the update's restart go through): the FIFO THIS process made (the same device and inode) is removed and the lock is let go BEFORE the new
/// process starts, so it does not find a lock that is still held and take itself for a second instance.
pub fn release() {
    let held = HELD.lock().unwrap_or_else(PoisonError::into_inner).take();
    let Some(held) = held else {
        return;
    };
    if let Some((dev, ino)) = held.fifo {
        if let Ok(Some(entry)) = lstat_in(&held.folder, FIFO_NAME) {
            if entry.dev == dev && entry.ino == ino {
                let _ = unlinkat_in(&held.folder, FIFO_NAME);
            }
        }
    }
    drop(held); // closes the lock file and the writer: the lock is let go
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{symlink, FileTypeExt, PermissionsExt};
    use std::os::unix::net::UnixListener;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU32, Ordering};
    use std::sync::mpsc::{channel, Receiver};

    static COUNTER: AtomicU32 = AtomicU32::new(0);
    /// The longest a case WAITS, and only when it fails (a pass returns at once through `recv_timeout`). No case waits for "nothing": ordering does the work (a sentinel `show` after the lines that must write
    /// nothing), and the timing (the 500 ms coalescing, the 10 s notes, the lock's tries) is tested with a passed-in clock or proved on the Mac by m18.
    const SOMETHING: Duration = Duration::from_secs(5);

    /// A private (0700, ours) temporary data folder whose path is `padding` bytes longer than the base; returns (path, its opened descriptor).
    fn folder(padding: usize) -> (PathBuf, File) {
        let unique = format!("crewhub-instance-test-{}-{}", std::process::id(), COUNTER.fetch_add(1, Ordering::SeqCst));
        // the temp folder with its links resolved ONCE, here (on macOS `temp_dir()` is under `/var`, a link to `/private/var`, and the folder rules refuse a link on the path)
        let base = std::fs::canonicalize(std::env::temp_dir()).expect("the temp folder exists");
        let mut path = base.join(unique);
        if padding > 0 {
            path = path.join("x".repeat(padding));
        }
        let dir = datadir::open_folder(&path).expect("the test folder can be made");
        (path, dir)
    }

    /// (the receiver of `show_window` calls, the receiver of the notes the reader writes)
    fn start_reader(fifo: Fifo) -> (Receiver<()>, Receiver<String>) {
        let (tx, rx) = channel();
        let (note_tx, note_rx) = channel();
        let reader = fifo.reader.expect("a reader");
        std::thread::spawn(move || {
            serve(
                reader,
                move || {
                    let _ = tx.send(());
                },
                move |text| {
                    let _ = note_tx.send(text.to_string());
                },
            )
        });
        (rx, note_rx)
    }

    #[test]
    fn a_data_path_over_103_bytes_is_held_and_its_fifo_is_made() {
        let (path, dir) = folder(120);
        assert!(path.join(FIFO_NAME).as_os_str().len() > 103, "the test path must be longer than a socket path can be");
        assert!(take_lock_with(&dir, 1, Duration::ZERO).unwrap().is_some(), "the lock is taken");
        let (fifo, identity, _writer) = bind_fifo(&dir);
        assert!(fifo.reader.is_some() && identity.is_some() && fifo.notes.is_empty(), "{:?}", fifo.notes);
        let info = std::fs::symlink_metadata(path.join(FIFO_NAME)).unwrap();
        assert!(info.file_type().is_fifo() && info.permissions().mode() & 0o777 == 0o600);
        assert!(!path.join(LEGACY_SOCKET_NAME).exists(), "no instance.sock is ever made");
    }

    #[test]
    fn a_second_launchs_show_is_read() {
        let (_path, dir) = folder(0);
        let _lock = take_lock_with(&dir, 1, Duration::ZERO).unwrap().unwrap();
        let (fifo, _, _writer) = bind_fifo(&dir);
        let (shown, notes) = start_reader(fifo);
        ask_to_show(&dir).expect("the first copy reads");
        shown.recv_timeout(SOMETHING).expect("the reader saw `show`");
        assert_eq!(notes.recv_timeout(SOMETHING).unwrap(), NOTE_SHOWN, "shell.log says the window was shown");
    }

    #[test]
    fn other_lines_are_ignored_and_the_first_show_after_them_is_the_first_note() {
        let (_path, dir) = folder(0);
        let _lock = take_lock_with(&dir, 1, Duration::ZERO).unwrap().unwrap();
        let (fifo, _, _writer) = bind_fifo(&dir);
        let (shown, notes) = start_reader(fifo);
        let mut raw = openat_in(&dir, FIFO_NAME, libc::O_WRONLY | libc::O_NONBLOCK | libc::O_NOFOLLOW, 0).unwrap();
        // the lines that must do nothing come first; the real `show` after them is the sentinel: the reader handles lines in order, so when ITS note arrives the junk has been read, and wrote nothing before it
        raw.write_all(b"shows\nshow me\n\nxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\nshow\n").unwrap();
        assert_eq!(notes.recv_timeout(SOMETHING).unwrap(), NOTE_SHOWN, "the first note is the sentinel's: nothing but the exact line `show` counts");
        assert!(shown.try_recv().is_ok(), "the window was shown once ...");
        assert!(shown.try_recv().is_err(), "... and only once");
    }

    /// Instants are built from one base plus offsets: the clock is passed in, nothing waits.
    #[test]
    fn at_most_one_show_per_500_ms_and_a_flood_writes_a_bounded_number_of_notes() {
        let base = std::time::Instant::now();
        let at = |ms: u64| base + Duration::from_millis(ms);
        let mut c = Coalescer::new();
        assert_eq!(c.request(at(0)), (true, vec![NOTE_SHOWN.to_string()]));
        assert_eq!(c.request(at(10)), (false, vec![NOTE_DROPPED.to_string()]), "the first dropped request writes the exact text m18 reads");
        for ms in 11..2000 {
            assert_eq!(c.request(at(ms)).0, ms % 500 == 0 && ms >= 500, "a show every 500 ms at most, the rest dropped: {ms}");
        }
        // a 9-second flood of one request per millisecond: how many lines are written in all?
        let mut flood = Coalescer::new();
        let mut lines = 0usize;
        for ms in 0..9_000 {
            lines += flood.request(at(ms)).1.len();
        }
        assert!(lines <= 9_000 / 500 + 2, "9 s of a flood wrote {lines} lines: the shows (at most one per 500 ms) plus ONE dropped note");
        let (shown, notes) = flood.request(at(10_100)); // more than 10 s after the one dropped note (at 1 ms)
        assert!(shown, "the window shows again after a pause");
        assert_eq!(notes.len(), 2, "{notes:?}");
        assert!(notes[0].starts_with("single instance: ") && notes[0].contains(" more show requests were dropped and counted"), "{notes:?}");
        assert_eq!(notes[1], NOTE_SHOWN);
        assert_eq!(summary_note(7), "single instance: 7 more show requests were dropped and counted since the last note");
    }

    #[test]
    fn a_write_with_no_reader_is_enxio_and_ends() {
        let (_path, dir) = folder(0);
        make_fifo(&dir, FIFO_NAME).unwrap(); // a FIFO nobody reads
        let said = ask_to_show(&dir).unwrap_err();
        assert!(said.contains("ENXIO"), "{said}");
        let (_other, empty) = folder(0);
        assert!(ask_to_show(&empty).unwrap_err().contains("not there"), "no FIFO at all");
    }

    #[test]
    fn a_leftover_fifo_and_a_leftover_socket_of_ours_are_removed() {
        let (path, dir) = folder(0);
        make_fifo(&dir, FIFO_NAME).unwrap();
        let _old = UnixListener::bind(path.join(LEGACY_SOCKET_NAME)).unwrap();
        assert!(std::fs::symlink_metadata(path.join(LEGACY_SOCKET_NAME)).unwrap().file_type().is_socket());
        let (fifo, identity, _writer) = bind_fifo(&dir);
        assert!(fifo.reader.is_some() && identity.is_some() && fifo.notes.is_empty(), "{:?}", fifo.notes);
        assert!(!path.join(LEGACY_SOCKET_NAME).exists(), "the old socket of ours is gone");
        assert!(std::fs::symlink_metadata(path.join(FIFO_NAME)).unwrap().file_type().is_fifo());
    }

    #[test]
    fn a_link_under_either_name_is_left_alone_and_said() {
        let (path, dir) = folder(0);
        let precious = path.join("precious.txt");
        std::fs::write(&precious, "keep").unwrap();
        symlink(&precious, path.join(FIFO_NAME)).unwrap();
        symlink(&precious, path.join(LEGACY_SOCKET_NAME)).unwrap();
        let (fifo, identity, _writer) = bind_fifo(&dir);
        assert!(fifo.reader.is_none() && identity.is_none(), "no FIFO is used behind a link");
        assert!(fifo.notes.iter().any(|n| n.contains(FIFO_NAME)) && fifo.notes.iter().any(|n| n.contains(LEGACY_SOCKET_NAME)), "{:?}", fifo.notes);
        assert_eq!(std::fs::read_to_string(&precious).unwrap(), "keep");
        assert!(std::fs::symlink_metadata(path.join(FIFO_NAME)).unwrap().file_type().is_symlink());
        assert!(std::fs::symlink_metadata(path.join(LEGACY_SOCKET_NAME)).unwrap().file_type().is_symlink());
        assert!(ask_to_show(&dir).is_err(), "a second launch does not write through a link");
    }

    #[test]
    fn the_lock_is_held_by_one_and_a_link_or_foreign_lock_file_is_refused() {
        let (path, dir) = folder(0);
        let first = take_lock_with(&dir, 1, Duration::ZERO).unwrap();
        assert!(first.is_some());
        let other = datadir::open_folder(&path).unwrap();
        assert!(take_lock_with(&other, 1, Duration::ZERO).unwrap().is_none(), "a second holder is Second");
        drop(first);
        let (path3, dir3) = folder(0);
        let target = path3.join("not-a-lock");
        std::fs::write(&target, "x").unwrap();
        symlink(&target, path3.join(LOCK_NAME)).unwrap();
        assert!(take_lock_with(&dir3, 1, Duration::ZERO).unwrap_err().contains("remove it"), "a link as the lock file is refused");
    }
}
