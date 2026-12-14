//! The data folder is used only when it is the app's OWN (CL-297 S5c).
//!
//! THE RULE OF THE DATA FOLDER. One rule; the same list, in the same words, is at the top of sidecar/entry.py.
//!  1. The path is used AS SUPPLIED: it is never resolved; it must be absolute (a relative one is joined to the working folder, textually) and holds no `..`.
//!     Its bytes are passed on unchanged (no UTF-8 conversion).
//!  2. It is opened ONCE, component by component from `/`, each step relative to the descriptor of the step before, with O_NOFOLLOW: a link anywhere
//!     in the path refuses. A missing part is made 0700. Every folder ABOVE the data folder is ours or root's and not writable by group or others (a sticky
//!     one excepted). Everything the rule does afterwards (listing, the marker) is done relative to THAT descriptor.
//!  3. The data folder itself is ours and its mode is EXACTLY 0700. A wider mode is refused, never tightened.
//!  4. Its own = it holds `.crewhub-loops-app`: opened without following a link, a regular file of ours, mode EXACTLY 0600, at most 256 bytes (at most
//!     257 are read), first line (it ends at the first LF; a CR before the LF makes it invalid) exactly `crewhub-loops-app v1`. The marker is written only
//!     by the app, when it makes the folder or adopts an empty one.
//!  5. No valid marker: the folder is adopted only if it is EMPTY (every name counts, `.DS_Store` too; the app's own `instance.lock` and `instance.sock` of CL-324 do not: the lock comes
//!     FIRST and the marker is written only by the holder of it) and 0700 and ours; the marker is then created with
//!     O_EXCL and, if anything else appeared meanwhile, taken away again and the folder refused.
//!  6. Otherwise the folder is refused. A refusal, and every filesystem failure on the way, names the supplied path, writes/changes/makes NOTHING in
//!     the folder, and is an `Err`.
//!  7. Modes that only READ the folder (`check-schema`) accept an ABSENT or EMPTY folder as "no data" and otherwise need rule 4: they never adopt, never
//!     create, and open no database before that. The CLI and the jobs WRITE (cursors, locks, receipts), so they need `CHL_APP_DATA` to name an existing
//!     folder that is the app's own (rule 4, not even an empty unmarked one), and before either dispatch branch runs every place they write is set by
//!     the sidecar INSIDE that folder (see `bind_write_destinations`).
//!  8. The refusal guards what is found at each start and every link on the path. A race by processes of the same user that swap folders while the app runs
//!     is outside the threat model: whoever can do that can change the data directly.
//!
//! Beyond the claim (S5c, finding "cached ownership"): the shell keeps the claimed folder's DESCRIPTOR and identity (device + inode). Every write of the
//! shell goes through that descriptor (`open_log`, `write_file`), and is made only while the path still leads to the same folder (`still_ours`); a
//! folder swapped for another at the same path is refused, and "Start again" claims again.

use std::ffi::CString;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, IntoRawFd};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path};
use std::time::{SystemTime, UNIX_EPOCH};

pub const MARKER: &str = ".crewhub-loops-app";
/// CL-324: the one-instance lock and socket (instance.rs) sit in the folder BEFORE it is adopted (the lock comes first, the marker after, under it): they are the app's own names and do not count
/// against "empty" (rule 5).
pub const INSTANCE_LOCK: &str = "instance.lock";
/// CL-359: the FIFO that carries "show your window" to the first copy (instance.rs). `INSTANCE_SOCKET` is the name an earlier build's socket had: still ignored, and a leftover of ours is removed by the holder.
pub const INSTANCE_FIFO: &str = "instance.fifo";
pub const INSTANCE_SOCKET: &str = "instance.sock";
pub const MARKER_LINE: &str = "crewhub-loops-app v1";
const LOG_LIMIT: u64 = 5 * 1024 * 1024;

fn euid() -> u32 {
    unsafe { libc::geteuid() }
}

fn cname<N: AsRef<[u8]>>(name: N) -> std::io::Result<CString> {
    CString::new(name.as_ref()).map_err(|_| std::io::Error::new(std::io::ErrorKind::InvalidInput, "a name with a NUL"))
}

fn openat<N: AsRef<[u8]>>(dir: &File, name: N, flags: i32, mode: u32) -> std::io::Result<File> {
    let name = cname(name)?;
    let fd = unsafe { libc::openat(dir.as_raw_fd(), name.as_ptr(), flags | libc::O_CLOEXEC, mode as libc::c_uint) };
    if fd < 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(unsafe { File::from_raw_fd(fd) })
    }
}

fn mkdirat<N: AsRef<[u8]>>(dir: &File, name: N, mode: u32) -> std::io::Result<()> {
    let name = cname(name)?;
    if unsafe { libc::mkdirat(dir.as_raw_fd(), name.as_ptr(), mode as libc::mode_t) } < 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

fn unlinkat<N: AsRef<[u8]>>(dir: &File, name: N) -> std::io::Result<()> {
    let name = cname(name)?;
    if unsafe { libc::unlinkat(dir.as_raw_fd(), name.as_ptr(), 0) } < 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

fn renameat<A: AsRef<[u8]>, B: AsRef<[u8]>>(dir: &File, from: A, to: B) -> std::io::Result<()> {
    let (from, to) = (cname(from)?, cname(to)?);
    if unsafe { libc::renameat(dir.as_raw_fd(), from.as_ptr(), dir.as_raw_fd(), to.as_ptr()) } < 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

/// Every name in the folder (not `.` and `..`; dotfiles count), listed through a FRESH open of it relative to the descriptor: its own file offset
/// (re-reading a duplicate of the same open file does not start again on every filesystem, e.g. btrfs).
fn names(dir: &File) -> std::io::Result<Vec<String>> {
    let fresh = openat(dir, ".", libc::O_RDONLY | libc::O_DIRECTORY, 0)?;
    let fd = fresh.into_raw_fd();
    let handle = unsafe { libc::fdopendir(fd) };
    if handle.is_null() {
        let error = std::io::Error::last_os_error();
        unsafe { libc::close(fd) };
        return Err(error);
    }
    let mut found = Vec::new();
    loop {
        unsafe { clear_errno() };
        let entry = unsafe { libc::readdir(handle) };
        if entry.is_null() {
            let error = std::io::Error::last_os_error();
            unsafe { libc::closedir(handle) };
            // a null with an error is a FAILED listing, never "the end": the caller must refuse, not conclude the folder is empty
            return if error.raw_os_error().unwrap_or(0) != 0 { Err(error) } else { Ok(found) };
        }
        let name = unsafe { std::ffi::CStr::from_ptr((*entry).d_name.as_ptr()) }.to_string_lossy().into_owned();
        if name != "." && name != ".." {
            found.push(name);
        }
    }
}

#[cfg(target_os = "macos")]
unsafe fn clear_errno() {
    *libc::__error() = 0;
}
#[cfg(not(target_os = "macos"))]
unsafe fn clear_errno() {
    *libc::__errno_location() = 0;
}

#[cfg(feature = "updater")]
/// Every name in a folder opened by `Claimed::sub_dir`.
pub fn names_in(dir: &File) -> std::io::Result<Vec<String>> {
    names(dir)
}

#[cfg(feature = "updater")]
/// Remove a REGULAR file of a folder opened by `Claimed::sub_dir`/`existing_dir`, by its exact name, without following a link. Absent is fine; anything
/// that is not a regular file is refused and left alone.
pub fn remove_regular_in(dir: &File, name: &str) -> std::io::Result<bool> {
    let file = match openat(dir, name, libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK, 0) {
        Ok(file) => file,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(error) => return Err(error),
    };
    if !file.metadata()?.is_file() {
        return Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "not a regular file"));
    }
    unlinkat(dir, name)?;
    Ok(true)
}

#[cfg(feature = "updater")]
/// Remove an EMPTY folder of a folder opened by `Claimed::sub_dir`/`existing_dir`, by its exact name (rmdir: a folder that still holds anything stays).
pub fn rmdir_in(dir: &File, name: &str) -> std::io::Result<()> {
    let c = cname(name)?;
    if unsafe { libc::unlinkat(dir.as_raw_fd(), c.as_ptr(), libc::AT_REMOVEDIR) } < 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

#[cfg(feature = "updater")]
/// Rename inside a folder opened by `Claimed::sub_dir`, relative to its descriptor.
pub fn rename_in(dir: &File, from: &str, to: &str) -> std::io::Result<()> {
    renameat(dir, from, to)
}

/// Rule 2. The descriptor of the data folder, or `None` when it does not exist and `create` is false. The components are passed on as BYTES, unchanged.
fn open_chain(path: &Path, create: bool) -> Result<Option<File>, String> {
    use std::os::unix::ffi::OsStrExt;
    let absolute = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir().map_err(|e| format!("cannot read the working folder: {e}"))?.join(path) // rule 1: joined textually
    };
    let mut parts: Vec<Vec<u8>> = Vec::new();
    for component in absolute.components() {
        match component {
            Component::RootDir => {}
            Component::Normal(name) => parts.push(name.as_bytes().to_vec()),
            _ => return Err("the path holds . or ..".to_string()),
        }
    }
    let mut current = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_CLOEXEC)
        .open("/")
        .map_err(|e| format!("cannot open /: {e}"))?;
    let flags = libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW;
    for (index, name) in parts.iter().enumerate() {
        let shown = String::from_utf8_lossy(name).into_owned();
        let next = match openat(&current, name, flags, 0) {
            Ok(file) => file,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                if !create {
                    return Ok(None);
                }
                let made = match mkdirat(&current, name, 0o700) {
                    Ok(()) => true,
                    Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => false,
                    Err(e) => return Err(format!("cannot make {shown}: {e}")),
                };
                let file = openat(&current, name, flags, 0).map_err(|e| format!("cannot open {shown} without following a link: {e}"))?;
                if made {
                    file.set_permissions(fs::Permissions::from_mode(0o700)).map_err(|e| format!("cannot set {shown} to 0700: {e}"))?; // a folder WE made: 0700 whatever the umask said
                }
                file
            }
            Err(error) => return Err(format!("cannot open {shown} without following a link: {error}")),
        };
        current = next;
        if index + 1 < parts.len() {
            // a folder ABOVE the data folder: ours or root's, and not writable by group or others (a sticky one excepted)
            let info = current.metadata().map_err(|e| format!("cannot look at {shown}: {e}"))?;
            let mode = info.permissions().mode();
            if (info.uid() != 0 && info.uid() != euid()) || (mode & 0o022 != 0 && mode & 0o1000 == 0) {
                return Err(format!("the folder {shown} above it is somebody else's or writable by others"));
            }
        }
    }
    Ok(Some(current))
}

#[derive(PartialEq, Debug)]
enum Marker {
    Ok,
    None,
    Bad,
}

/// The marker text is valid when its FIRST line is exactly the marker line.
pub fn marker_text_ok(text: &str) -> bool {
    text.split('\n').next() == Some(MARKER_LINE) // the first line ends at the first LF: a CR before it makes it invalid (same as the sidecar)
}

/// Rule 4.
fn marker_state(dir: &File) -> Marker {
    let mut file = match openat(dir, MARKER, libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK, 0) {
        Ok(file) => file,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Marker::None,
        Err(_) => return Marker::Bad,
    };
    let Ok(info) = file.metadata() else {
        return Marker::Bad;
    };
    if !info.is_file() || info.uid() != euid() || info.permissions().mode() & 0o7777 != 0o600 {
        return Marker::Bad;
    }
    let mut data = Vec::new();
    if (&mut file).take(257).read_to_end(&mut data).is_err() || data.len() > 256 {
        return Marker::Bad;
    }
    if marker_text_ok(&String::from_utf8_lossy(&data)) {
        Marker::Ok
    } else {
        Marker::Bad
    }
}

/// Rule 3.
fn check_folder(dir: &File) -> Result<(), String> {
    let info = dir.metadata().map_err(|e| format!("cannot look at it: {e}"))?;
    if info.uid() != euid() {
        return Err("not a folder of yours".to_string());
    }
    let mode = info.permissions().mode() & 0o7777;
    if mode != 0o700 {
        return Err(format!("its mode is {mode:04o}, not 0700"));
    }
    Ok(())
}

/// A folder the shell has claimed: the open descriptor and the identity it had.
pub struct Claimed {
    dir: File,
    dev: u64,
    ino: u64,
}

/// What is in a folder besides the one-instance lock, FIFO and (old) socket (the app's own names, rule 5).
fn without_instance_files(mut found: Vec<String>) -> Vec<String> {
    found.retain(|name| name != INSTANCE_LOCK && name != INSTANCE_FIFO && name != INSTANCE_SOCKET);
    found
}

/// Rules 2 and 3: the folder, opened link-free (made 0700 when missing), ours and exactly 0700. Nothing is read or written in it.
pub fn open_folder(path: &Path) -> Result<File, String> {
    let dir = open_chain(path, true)?.ok_or_else(|| "the folder could not be opened".to_string())?;
    check_folder(&dir)?;
    Ok(dir)
}

/// CL-324: the one-instance lock file, relative to the opened folder, without following a link (created 0600 when absent).
pub fn lock_file_in(dir: &File) -> std::io::Result<File> {
    openat(dir, INSTANCE_LOCK, libc::O_RDWR | libc::O_CREAT | libc::O_NOFOLLOW, 0o600)
}

/// Rules 2 to 6: make the folder the app's own, or say why not (`Err`: nothing was written).
pub fn claim(path: &Path) -> Result<Claimed, String> {
    claim_in(open_folder(path)?)
}

/// Rules 4 to 6 on a folder `open_folder` opened. CL-324: the single-instance road calls this only while it HOLDS the instance lock (lock first, marker after).
pub fn claim_in(dir: File) -> Result<Claimed, String> {
    if marker_state(&dir) != Marker::Ok {
        // rule 5: no valid marker (none, or one that is not valid): only an EMPTY folder is adopted
        let present = without_instance_files(names(&dir).map_err(|e| format!("cannot list it: {e}"))?); // a failed listing is a refusal, never "empty"
        if !present.is_empty() {
            return Err("this folder belongs to something else (no valid marker, not empty)".to_string());
        }
        adopt(&dir)?;
    }
    let info = dir.metadata().map_err(|e| format!("cannot look at it: {e}"))?;
    Ok(Claimed { dir, dev: info.dev(), ino: info.ino() })
}

/// Write the marker into an empty folder and prove rule 4 for it. If ANYTHING fails after the marker exists, the marker THIS attempt made (same inode) is
/// taken away again, so a refused adoption leaves nothing behind.
fn adopt(dir: &File) -> Result<(), String> {
    let seconds = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let mut marker = openat(dir, MARKER, libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL | libc::O_NOFOLLOW, 0o600).map_err(|e| format!("the marker could not be written: {e}"))?;
    let created = marker.metadata().map(|m| m.ino()).unwrap_or(0);
    let undo = |why: String| -> String {
        if let Ok(now) = openat(dir, MARKER, libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK, 0) {
            if now.metadata().map(|m| m.ino() == created).unwrap_or(false) {
                let _ = unlinkat(dir, MARKER);
            }
        }
        why
    };
    marker.set_permissions(fs::Permissions::from_mode(0o600)).map_err(|e| undo(format!("the marker could not be set to 0600: {e}")))?; // whatever the umask said
    marker
        .write_all(format!("{MARKER_LINE}\ncreated={seconds}\n").as_bytes())
        .and_then(|_| marker.sync_all())
        .map_err(|e| undo(format!("the marker could not be written: {e}")))?;
    let after = without_instance_files(names(dir).map_err(|e| undo(format!("cannot list it: {e}")))?);
    if after != [MARKER.to_string()] {
        return Err(undo("it changed while it was claimed".to_string()));
    }
    if marker_state(dir) != Marker::Ok {
        return Err(undo("the new marker is not valid".to_string()));
    }
    Ok(())
}

impl Claimed {
    /// The path still leads, link-free, to the very folder that was claimed (same device and inode), and it is still 0700, ours, and holds a valid marker NOW.
    pub fn still_ours(&self, path: &Path) -> bool {
        match open_chain(path, false) {
            Ok(Some(dir)) => match dir.metadata() {
                Ok(info) => info.dev() == self.dev && info.ino() == self.ino && check_folder(&dir).is_ok() && marker_state(&dir) == Marker::Ok,
                Err(_) => false,
            },
            _ => false,
        }
    }

    /// `logs/<name>` for appending, relative to the claimed descriptor: the `logs` folder is made 0700 (and tightened: it is inside our own folder), the
    /// file is opened without following a link, must be a regular file of ours, is set to 0600 on the open descriptor, and is rotated at 5 MB.
    pub fn open_log(&self, name: &str) -> std::io::Result<File> {
        match mkdirat(&self.dir, "logs", 0o700) {
            Ok(()) => {}
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e),
        }
        let logs = openat(&self.dir, "logs", libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW, 0)?;
        let info = logs.metadata()?;
        if info.uid() != euid() {
            return Err(std::io::Error::new(std::io::ErrorKind::PermissionDenied, "the logs folder is not ours"));
        }
        if info.permissions().mode() & 0o777 != 0o700 {
            logs.set_permissions(fs::Permissions::from_mode(0o700))?;
        }
        if let Ok(file) = openat(&logs, name, libc::O_RDONLY | libc::O_NOFOLLOW, 0) {
            if file.metadata().map(|m| m.len() > LOG_LIMIT).unwrap_or(false) {
                let _ = renameat(&logs, name, &format!("{name}.1"));
            }
        }
        let file = openat(&logs, name, libc::O_WRONLY | libc::O_APPEND | libc::O_CREAT | libc::O_NOFOLLOW, 0o600)?;
        let info = file.metadata()?;
        if !info.is_file() || info.uid() != euid() {
            return Err(std::io::Error::new(std::io::ErrorKind::PermissionDenied, "the log is not a file of ours"));
        }
        if info.permissions().mode() & 0o777 != 0o600 {
            file.set_permissions(fs::Permissions::from_mode(0o600))?;
        }
        Ok(file)
    }

    /// The last `bytes` of `logs/<name>`, lossy; empty when it cannot be read.
    pub fn log_tail(&self, name: &str, bytes: u64) -> String {
        use std::io::{Seek, SeekFrom};
        let Ok(logs) = openat(&self.dir, "logs", libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW, 0) else {
            return String::new();
        };
        let Ok(mut file) = openat(&logs, name, libc::O_RDONLY | libc::O_NOFOLLOW, 0) else {
            return String::new();
        };
        let length = file.metadata().map(|m| m.len()).unwrap_or(0);
        let _ = file.seek(SeekFrom::Start(length.saturating_sub(bytes)));
        let mut buffer = Vec::new();
        let _ = file.take(bytes).read_to_end(&mut buffer);
        String::from_utf8_lossy(&buffer).into_owned()
    }

    /// A small file in the claimed folder, written whole (0600) under a FRESH temporary name (created with O_EXCL, so it can never be a name somebody
    /// planted or a hard link to another file) and put in place with one rename, all relative to the claimed descriptor.
    pub fn write_file(&self, name: &str, bytes: &[u8]) -> std::io::Result<()> {
        let mut random = [0u8; 8];
        File::open("/dev/urandom")?.read_exact(&mut random)?;
        let suffix: String = random.iter().map(|b| format!("{b:02x}")).collect();
        let temporary = format!(".{name}.{suffix}.tmp");
        let mut file = openat(&self.dir, &temporary, libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL | libc::O_NOFOLLOW, 0o600)?;
        let written = file.write_all(bytes).and_then(|_| file.sync_all());
        let result = written.and_then(|_| renameat(&self.dir, temporary.as_str(), name));
        if result.is_err() {
            let _ = unlinkat(&self.dir, &temporary);
        }
        result
    }

    #[cfg(feature = "updater")]
    /// A small file of the claimed folder, read the way the marker is: opened without following a link, judged on the descriptor (a regular file of ours,
    /// mode 0600, one link), at most `max` bytes. Ok(None): there is no such file. Err: there is one, but it is not of that kind (never read half-way).
    pub fn read_file(&self, name: &str, max: u64) -> std::io::Result<Option<Vec<u8>>> {
        let file = match openat(&self.dir, name, libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK, 0) {
            Ok(file) => file,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error),
        };
        let info = file.metadata()?;
        if !info.is_file() || info.uid() != euid() || info.permissions().mode() & 0o7777 != 0o600 || info.nlink() != 1 || info.len() > max {
            return Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "not a small regular 0600 file of ours with one link"));
        }
        let mut data = Vec::new();
        (&file).take(max + 1).read_to_end(&mut data)?;
        if data.len() as u64 > max {
            return Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "it grew while it was read"));
        }
        Ok(Some(data))
    }

    #[cfg(feature = "updater")]
    /// A folder under the claimed one (`backup/previous-app`, TASK-2 item 7), relative to the descriptor: each part made 0700 when absent, opened without
    /// following a link, and required to be a folder of ours with mode EXACTLY 0700 (never tightened: copy-data refuses a backup folder that is not 0700 too).
    pub fn sub_dir(&self, parts: &[&str]) -> std::io::Result<File> {
        let mut current = openat(&self.dir, ".", libc::O_RDONLY | libc::O_DIRECTORY, 0)?;
        for part in parts {
            let made = match mkdirat(&current, part, 0o700) {
                Ok(()) => true,
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => false,
                Err(e) => return Err(e),
            };
            let next = openat(&current, part, libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW, 0)?;
            if made {
                next.set_permissions(fs::Permissions::from_mode(0o700))?;
            }
            check_folder(&next).map_err(|why| std::io::Error::new(std::io::ErrorKind::PermissionDenied, format!("{part}: {why}")))?;
            current = next;
        }
        Ok(current)
    }

    #[cfg(feature = "updater")]
    /// A folder under the claimed one that ALREADY exists, opened without following a link and without making anything: Ok(None) when a part is absent;
    /// a part that is not a folder of ours is an error.
    pub fn existing_dir(&self, parts: &[&str]) -> std::io::Result<Option<File>> {
        let mut current = openat(&self.dir, ".", libc::O_RDONLY | libc::O_DIRECTORY, 0)?;
        for part in parts {
            current = match openat(&current, part, libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW, 0) {
                Ok(next) => next,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
                Err(error) => return Err(error),
            };
            if current.metadata()?.uid() != euid() {
                return Err(std::io::Error::new(std::io::ErrorKind::PermissionDenied, format!("{part} is not a folder of ours")));
            }
        }
        Ok(Some(current))
    }

    #[cfg(feature = "updater")]
    /// Remove a file of the claimed folder by its name, relative to the descriptor. A name that is not there is not an error.
    pub fn remove_file(&self, name: &str) -> std::io::Result<()> {
        match unlinkat(&self.dir, name) {
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
            other => other,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The temp folder with its links resolved ONCE, here, in the test: on macOS `temp_dir()` is under `/var`, a link to `/private/var`, and the rule
    /// (correctly) refuses a link anywhere in a path.
    fn scratch(name: &str) -> std::path::PathBuf {
        let base = fs::canonicalize(std::env::temp_dir()).expect("the temp folder exists");
        let dir = base.join(format!("crewhub-datadir-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        dir
    }

    fn listing(dir: &Path) -> Vec<(String, u64, u32)> {
        let mut found: Vec<_> = fs::read_dir(dir)
            .unwrap()
            .map(|e| {
                let e = e.unwrap();
                let m = e.metadata().unwrap();
                (e.file_name().to_string_lossy().into_owned(), m.len(), m.permissions().mode() & 0o7777)
            })
            .collect();
        found.sort();
        found
    }

    #[test]
    fn only_the_exact_marker_line_counts() {
        assert!(marker_text_ok("crewhub-loops-app v1\ncreated=1\n"));
        assert!(!marker_text_ok("crewhub-loops-app v2\n"));
        assert!(!marker_text_ok("x\ncrewhub-loops-app v1\n"));
        assert!(!marker_text_ok("crewhub-loops-app v1\r\n"));
        assert!(!marker_text_ok(""));
    }

    #[test]
    fn the_rule_in_one_test() {
        // a new folder: made 0700 with the marker; its own again afterwards
        let own = scratch("own");
        claim(&own).unwrap();
        assert_eq!(fs::metadata(own.join(MARKER)).unwrap().permissions().mode() & 0o7777, 0o600);
        assert!(claim(&own).is_ok());
        // an older app's folder: refused, byte for byte as before
        let older = scratch("older");
        fs::create_dir_all(&older).unwrap();
        fs::set_permissions(&older, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(older.join("crewhub.db"), b"data").unwrap();
        let before = listing(&older);
        assert!(claim(&older).is_err());
        assert_eq!(listing(&older), before);
        // a marked folder with mode 0755 is refused and NOT tightened
        fs::set_permissions(&own, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(claim(&own).is_err());
        assert_eq!(fs::metadata(&own).unwrap().permissions().mode() & 0o777, 0o755);
        fs::set_permissions(&own, fs::Permissions::from_mode(0o700)).unwrap();
        // a marker with mode 0644 is not a marker
        fs::set_permissions(own.join(MARKER), fs::Permissions::from_mode(0o644)).unwrap();
        assert!(claim(&own).is_err());
        // a link as the data folder is refused (never followed)
        let target = scratch("target");
        claim(&target).unwrap();
        let link = scratch("link");
        std::os::unix::fs::symlink(&target, &link).unwrap();
        assert!(claim(&link).is_err());
        // empty and 0700: adopted; a dotfile counts as contents
        let empty = scratch("empty");
        fs::create_dir_all(&empty).unwrap();
        fs::set_permissions(&empty, fs::Permissions::from_mode(0o700)).unwrap();
        claim(&empty).unwrap();
        let dsstore = scratch("dsstore");
        fs::create_dir_all(&dsstore).unwrap();
        fs::set_permissions(&dsstore, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(dsstore.join(".DS_Store"), b"").unwrap();
        assert!(claim(&dsstore).is_err());
        // the identity: a folder swapped for another at the same path is no longer ours
        let claimed = claim(&empty).unwrap();
        assert!(claimed.still_ours(&empty));
        let moved = scratch("moved");
        fs::rename(&empty, &moved).unwrap();
        fs::create_dir_all(&empty).unwrap();
        assert!(!claimed.still_ours(&empty));
        for dir in [own, older, target, link, empty, dsstore, moved] {
            let _ = fs::remove_dir_all(&dir);
            let _ = fs::remove_file(&dir);
        }
    }
}
