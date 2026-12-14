//! CL-439: the scrub at the place where the log FILE is written. Every byte that reaches `shell.log` or any of the sidecar's logs is written by THE SHELL, after it passed `LineScrubber` here: the engine and
//! every helper are started with stdout and stderr as PIPES (`sidecar.rs` `log_pipe`, `drain_capped`), never with the log file itself, so nothing can write around the scrub (a handler made before or after it, an
//! inherited descriptor, a traceback printed after the sidecar's own code has finished). The shell's own notes and the panic line pass the same scrub (`scrub_line`).
//!
//! It works on BYTES, never on text: a path that is not UTF-8 is matched and replaced as bytes too, so no suffix of it can leak. What it does: the home folder becomes `~`, any `/Users/<name>` or `/home/<name>`
//! becomes `<user>`, a macOS temp folder `<tmp>`, a line over `LINE_MAX_BYTES` is cut. And it never fails open: a line it could not check (an over-long line that does not fit its buffer, an error, a caught panic)
//! is replaced by ONE fixed text, `REMOVED`: the log stays complete, never raw, and a line is never dropped silently.

use std::io::Write;
use std::panic::{catch_unwind, AssertUnwindSafe};

/// A scrubbed line is cut at this many bytes (about 400 characters), at a UTF-8 boundary.
pub const LINE_MAX_BYTES: usize = 1600;
/// A line longer than this before its newline is not buffered further: it is replaced by `REMOVED` (it cannot be checked as a whole) and the rest of it is discarded.
pub const PENDING_MAX: usize = 8192;
/// The ONE text that stands for a line that could not be checked.
pub const REMOVED: &str = "log line removed: it could not be checked";

/// The home folder as the process sees it (`HOME`), as BYTES, when it is more than `/`.
fn home() -> Option<Vec<u8>> {
    use std::os::unix::ffi::OsStrExt;
    let raw = std::env::var_os("HOME")?;
    let bytes = raw.as_bytes();
    let trimmed = &bytes[..bytes.iter().rposition(|b| *b != b'/').map_or(0, |at| at + 1)];
    (trimmed.len() > 1).then(|| trimmed.to_vec())
}

fn find(hay: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || hay.len() < needle.len() {
        return None;
    }
    hay.windows(needle.len()).position(|window| window == needle)
}

/// The home folder replaced by `~` ONLY on a path boundary: the match must be followed by `/`, a delimiter or the end (`/Users/pat` is not the start of `/Users/patrick`).
fn replace_home(hay: &[u8], home: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(hay.len());
    let mut rest = hay;
    while let Some(at) = find(rest, home) {
        let after = &rest[at + home.len()..];
        if after.first().map_or(true, |b| ends_name(*b)) {
            out.extend_from_slice(&rest[..at]);
            out.push(b'~');
        } else {
            out.extend_from_slice(&rest[..at + home.len()]);
        }
        rest = after;
    }
    out.extend_from_slice(rest);
    out
}

/// The bytes that end a path's account-name segment.
fn ends_name(b: u8) -> bool {
    b == b'/' || b.is_ascii_whitespace() || matches!(b, b'\'' | b'"' | b'\\' | b':' | b'(' | b')' | b'[' | b']' | b'<' | b'>')
}

/// `/Users/<name>` and `/home/<name>` with the name (any bytes) replaced by `<user>`.
fn account_names(text: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    let mut i = 0;
    'outer: while i < text.len() {
        for prefix in [&b"/Users/"[..], &b"/home/"[..]] {
            if text[i..].starts_with(prefix) {
                let name = &text[i + prefix.len()..];
                let end = name.iter().position(|b| ends_name(*b)).unwrap_or(name.len());
                if end > 0 && &name[..end] != b"<user>" {
                    out.extend_from_slice(prefix);
                    out.extend_from_slice(b"<user>");
                    i += prefix.len() + end;
                    continue 'outer;
                }
            }
        }
        out.push(text[i]);
        i += 1;
    }
    out
}

/// `/var/folders/<a>/<b>/T` (also `C` or `0`, also under `/private`) as `<tmp>`.
fn temp_folders(text: &[u8]) -> Vec<u8> {
    const MARK: &[u8] = b"/var/folders/";
    let mut out = Vec::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = find(rest, MARK) {
        let start = if rest[..at].ends_with(b"/private") { at - b"/private".len() } else { at };
        let after = &rest[at + MARK.len()..];
        let mut parts = after.splitn(3, |b| *b == b'/');
        let (first, second, tail) = (parts.next().unwrap_or(&[]), parts.next().unwrap_or(&[]), parts.next().unwrap_or(&[]));
        let kind_ok = matches!(tail.first(), Some(b'T' | b'C' | b'0')) && tail.get(1).map_or(true, |c| *c == b'/' || ends_name(*c));
        if !first.is_empty() && !second.is_empty() && kind_ok {
            out.extend_from_slice(&rest[..start]);
            out.extend_from_slice(b"<tmp>");
            rest = &tail[1..];
        } else {
            out.extend_from_slice(&rest[..at + MARK.len()]);
            rest = after;
        }
    }
    out.extend_from_slice(rest);
    out
}

/// Cut a line at `LINE_MAX_BYTES`, backing off to a UTF-8 boundary (a continuation byte is `10xxxxxx`), and say so.
fn cut(mut line: Vec<u8>) -> Vec<u8> {
    if line.len() <= LINE_MAX_BYTES {
        return line;
    }
    let mut end = LINE_MAX_BYTES;
    while end > 0 && (line[end] & 0xC0) == 0x80 {
        end -= 1;
    }
    line.truncate(end);
    line.extend_from_slice(b"...");
    line
}

/// The scrub itself, on bytes: the home folder, the account names, the temp folders, each line's length (lines are `\n`-separated). It cannot fail; `scrub_checked` is what the writers call.
pub fn scrub_bytes(text: &[u8], home: Option<&[u8]>) -> Vec<u8> {
    let mut whole = text.to_vec();
    if let Some(home) = home.filter(|h| h.len() > 1) {
        whole = replace_home(&whole, home);
    }
    let whole = account_names(&temp_folders(&whole));
    let lines: Vec<Vec<u8>> = whole.split(|b| *b == b'\n').map(|line| cut(line.to_vec())).collect();
    lines.join(&b'\n')
}

/// Run a check that may fail or panic; anything but a clean answer is the ONE fixed `REMOVED` text (never the original, never nothing).
pub fn checked<F: FnOnce() -> Option<Vec<u8>>>(check: F) -> Vec<u8> {
    match catch_unwind(AssertUnwindSafe(check)) {
        Ok(Some(done)) => done,
        _ => REMOVED.as_bytes().to_vec(),
    }
}

/// What the writers call for one line (or block): `scrub_bytes` under `checked`.
pub fn scrub_checked(text: &[u8], home: Option<&[u8]>) -> Vec<u8> {
    checked(|| Some(scrub_bytes(text, home)))
}

/// One line of the shell's own note or panic message scrubbed with this process's home folder (valid UTF-8 in, valid UTF-8 or the lossy form out).
pub fn scrub_line(text: &str) -> String {
    String::from_utf8_lossy(&scrub_checked(text.as_bytes(), home().as_deref())).into_owned()
}

/// A class name longer than this is not read as one.
const MAX_CLASS_BYTES: usize = 200;
const TRACEBACK: &[u8] = b"Traceback (most recent call last):";
const LEVELS: [&[u8]; 5] = [b"DEBUG", b"INFO", b"WARNING", b"ERROR", b"CRITICAL"];
/// The starts of the program's own log records (the same list as the Python writer's `_RECORD_START`).
const RECORD_PREFIXES: [&[u8]; 13] = [
    b"postman-watch:",
    b"crewhub host watch:",
    b"team-probe:",
    b"crewhub:",
    b"sidecar:",
    b"serve:",
    b"schema:",
    b"copy-data:",
    b"provision:",
    b"install-command:",
    b"setup:",
    b"supervisor:",
    b"[PYI-", // the PyInstaller bootloader's own line after an uncaught exception
];

fn is_word(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

/// The length of a log level word at the start of the line that ends at a word boundary (`ERROR:`, `INFO `), else None.
fn level_len(line: &[u8]) -> Option<usize> {
    LEVELS.iter().find(|level| line.starts_with(level) && line.get(level.len()).map_or(true, |b| !is_word(*b))).map(|level| level.len())
}

/// Does this line start a new log record or a new traceback (so a foreign message ends before it)?
fn is_record_start(line: &[u8]) -> bool {
    if line.starts_with(TRACEBACK) || line.starts_with(b"During handling of") || line.starts_with(b"The above exception") {
        return true;
    }
    let digits = line.iter().take_while(|b| b.is_ascii_digit()).count();
    if digits >= 9 && line.get(digits).map_or(false, |b| b.is_ascii_whitespace()) {
        return true; // the shell's own "<unix seconds> text" line
    }
    level_len(line).is_some() || RECORD_PREFIXES.iter().any(|prefix| line.starts_with(prefix))
}

/// A traceback header, also behind a level prefix: `Traceback ...`, `ERROR:    Traceback ...` (uvicorn), `ERROR:uvicorn.error:Traceback ...` (logging's default).
fn is_traceback_start(line: &[u8]) -> bool {
    if line.starts_with(TRACEBACK) {
        return true;
    }
    let Some(n) = level_len(line) else { return false };
    if line.get(n) != Some(&b':') {
        return false;
    }
    let rest = &line[n + 1..];
    let blanks = rest.iter().take_while(|b| b.is_ascii_whitespace()).count();
    if rest[blanks..].starts_with(TRACEBACK) {
        return true;
    }
    let name = rest.iter().take_while(|b| is_word(**b) || **b == b'.').count();
    name > 0 && rest.get(name) == Some(&b':') && rest[name + 1..].starts_with(TRACEBACK)
}

/// An exception line `Class` or `pkg.Class: message`: (the length of the class name, whether a message follows).
fn exception_header(line: &[u8]) -> Option<(usize, bool)> {
    if !line.first().map_or(false, |b| b.is_ascii_alphabetic() || *b == b'_') {
        return None;
    }
    let end = line.iter().take_while(|b| is_word(**b) || **b == b'.').count();
    if end == line.len() {
        Some((end, false))
    } else if line[end..].starts_with(b": ") {
        Some((end, true))
    } else {
        None
    }
}

/// CL-450: the traceback-block rule of the Python writer (`logscrub.py` `_ExceptionText`), as a second net at the place the file is written: after a `Traceback (most recent call last):` line the exception
/// line keeps only its class name, for EVERY class, and the lines of a multi-line message are dropped until the next log record or traceback starts. Lenient, like the Python text stream: a header that
/// was already a bare class (the engine writes class-only tracebacks) swallows nothing, so a bare record after it is kept. A message line that itself looks like a record (`ERROR: ...`) ends the drop: text
/// cannot be recognised completely, which is why the engine's Python makes the `traceback` module class-only at the source and this is only the net.
#[derive(Default)]
struct ExceptionText {
    in_traceback: bool,
    in_message: bool,
}

impl ExceptionText {
    /// A line was cut or could not be checked: the traceback state ends there, so the records after it stay whole.
    fn end(&mut self) {
        self.in_traceback = false;
        self.in_message = false;
    }

    /// The line to write (no newline), or None when it belongs to a message.
    fn apply(&mut self, line: &[u8]) -> Option<Vec<u8>> {
        if self.in_message {
            if !is_record_start(line) {
                return None;
            }
            self.in_message = false;
        }
        if is_traceback_start(line) {
            self.in_traceback = true;
        } else if self.in_traceback && !line.starts_with(b" ") && !line.starts_with(b"\t") {
            self.in_traceback = false;
            if let Some((end, had_message)) = exception_header(line) {
                self.in_message = had_message;
                return Some(line[..end].to_vec());
            }
        }
        Some(line.to_vec())
    }
}

/// A stream of bytes from a pipe, scrubbed a whole line at a time: complete lines come out scrubbed, a partial line waits for its newline (or `finish`), a line that does not fit `PENDING_MAX` becomes ONE
/// `REMOVED` line and the rest of it is discarded up to its newline. Chunk boundaries never matter.
pub struct LineScrubber {
    pending: Vec<u8>,
    discarding: bool,
    home: Option<Vec<u8>>,
    rule: ExceptionText,
}

impl LineScrubber {
    pub fn new() -> Self {
        Self::with_home(home())
    }

    pub fn with_home(home: Option<Vec<u8>>) -> Self {
        LineScrubber { pending: Vec::new(), discarding: false, home, rule: ExceptionText::default() }
    }

    fn emit(&mut self, line: &[u8], out: &mut Vec<u8>) {
        let scrubbed = scrub_checked(line, self.home.as_deref());
        if scrubbed == REMOVED.as_bytes() {
            self.rule.end(); // a line that could not be checked ends the traceback: the fixed text stands for it
        }
        if let Some(kept) = self.rule.apply(&scrubbed) {
            out.extend_from_slice(&kept);
            out.push(b'\n');
        }
    }

    /// Feed one chunk; the scrubbed complete lines are appended to `out`.
    pub fn feed(&mut self, chunk: &[u8], out: &mut Vec<u8>) {
        for &b in chunk {
            if self.discarding {
                if b == b'\n' {
                    self.discarding = false;
                }
                continue;
            }
            if b == b'\n' {
                let line = std::mem::take(&mut self.pending);
                self.emit(&line, out);
            } else if self.pending.len() >= PENDING_MAX {
                // the line does not fit: ONE fixed line stands for it, or its class when it is a traceback's exception line; either way the traceback state ends here
                let class = if self.rule.in_traceback && !self.pending.starts_with(b" ") && !self.pending.starts_with(b"\t") {
                    exception_header(&self.pending).filter(|(end, _)| *end <= MAX_CLASS_BYTES).map(|(end, _)| self.pending[..end].to_vec())
                } else {
                    None
                };
                out.extend_from_slice(class.as_deref().unwrap_or(REMOVED.as_bytes()));
                out.push(b'\n');
                self.rule.end();
                self.pending.clear();
                self.discarding = true;
            } else {
                self.pending.push(b);
            }
        }
    }

    /// The pipe closed: a last line without its newline is scrubbed and written too.
    pub fn finish(&mut self, out: &mut Vec<u8>) {
        if !self.pending.is_empty() && !self.discarding {
            let line = std::mem::take(&mut self.pending);
            self.emit(&line, out);
        }
        self.pending.clear();
        self.discarding = false;
    }
}

/// Where a pipe's bytes end up: a scrubber in front of a writer (the log file). EVERY byte written to the file goes through it.
pub struct LogSink<W: Write> {
    writer: W,
    scrubber: LineScrubber,
}

impl<W: Write> LogSink<W> {
    pub fn new(writer: W) -> Self {
        LogSink { writer, scrubber: LineScrubber::new() }
    }

    pub fn write_chunk(&mut self, chunk: &[u8]) {
        let mut out = Vec::new();
        self.scrubber.feed(chunk, &mut out);
        let _ = self.writer.write_all(&out);
    }

    /// ONE fixed line (a marker the shell itself writes): a partial line before it is scrubbed and ended first, so the marker is always a line of its own.
    pub fn write_fixed(&mut self, text: &str) {
        let mut out = Vec::new();
        self.scrubber.finish(&mut out);
        out.extend_from_slice(text.as_bytes());
        out.push(b'\n');
        let _ = self.writer.write_all(&out);
    }

    pub fn finish(&mut self) {
        let mut out = Vec::new();
        self.scrubber.finish(&mut out);
        let _ = self.writer.write_all(&out);
        let _ = self.writer.flush();
    }
}

/// The marker line for lines that could not be queued while the disk was slow.
pub fn dropped_line(count: u64) -> Vec<u8> {
    format!("{count} log lines dropped: the disk was slow\n").into_bytes()
}

/// Back-pressure between a pipe reader and the disk writer (CL-439, outside review round 2): the reader NEVER blocks on the disk, because the child behind the pipe would block with it. Each scrubbed chunk is OFFERED to a
/// bounded queue; when the queue is full the chunk is dropped and its lines COUNTED, the reader goes on draining the pipe, and ONE `dropped_line` is queued as soon as there is room again, BEFORE the chunk that
/// found the room. Lines already in the queue are never touched.
#[derive(Default)]
pub struct Backpressure {
    dropped: u64,
}

impl Backpressure {
    /// `queue(chunk)` returns whether the chunk was queued.
    pub fn offer<F: FnMut(Vec<u8>) -> bool>(&mut self, chunk: Vec<u8>, mut queue: F) {
        let lines = (chunk.iter().filter(|b| **b == b'\n').count() as u64).max(1);
        if self.dropped > 0 {
            if queue(dropped_line(self.dropped)) {
                self.dropped = 0;
            } else {
                self.dropped += lines;
                return;
            }
        }
        if !queue(chunk) {
            self.dropped += lines;
        }
    }

    /// At the end of a pipe: queue what is still owed (the marker), `queue` returning whether it was queued.
    pub fn settle<F: FnMut(Vec<u8>) -> bool>(&mut self, mut queue: F) -> bool {
        if self.dropped == 0 || queue(dropped_line(self.dropped)) {
            self.dropped = 0;
            return true;
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(text: &[u8], home: Option<&[u8]>) -> Vec<u8> {
        scrub_bytes(text, home)
    }

    fn h(home: &'static [u8]) -> Option<&'static [u8]> {
        Some(home)
    }

    #[test]
    fn the_home_folder_is_a_tilde_and_other_account_names_are_user() {
        assert_eq!(s(b"cannot open /Users/pat/Library/Application Support/x", h(b"/Users/pat")), b"cannot open ~/Library/Application Support/x");
        assert_eq!(s(b"see /Users/someone/Documents/a.txt and /home/other/b", h(b"/Users/pat")), b"see /Users/<user>/Documents/a.txt and /home/<user>/b");
        assert_eq!(s(b"(/Users/pat)", h(b"/Users/pat")), b"(~)");
        assert_eq!(s(b"at /Users/x:12 and \"/Users/y\"", None), b"at /Users/<user>:12 and \"/Users/<user>\"");
        assert_eq!(s(b"a /Users/ b", None), b"a /Users/ b");
        assert_eq!(s(b"home is /", h(b"/")), b"home is /");
    }

    #[test]
    fn a_path_that_is_not_utf8_is_scrubbed_in_bytes_and_no_suffix_leaks() {
        // the account name holds a 0xFF byte: as text it would not match; as bytes it does
        assert_eq!(s(b"/Users/p\xffat/x \xff.txt", h(b"/Users/p\xffat")), b"~/x \xff.txt");
        assert_eq!(s(b"/Users/p\xffat/x \xff.txt", None), b"/Users/<user>/x \xff.txt");
        assert_eq!(s(b"open /Users/\xff\xfe\xfd/Documents/secret", None), b"open /Users/<user>/Documents/secret");
        // a home path with a non-UTF-8 byte in the MIDDLE of a longer path: the whole prefix goes
        assert_eq!(s(b"x /Users/a\x80b/Library/y", h(b"/Users/a\x80b")), b"x ~/Library/y");
    }

    #[test]
    fn the_home_folder_is_matched_on_a_path_boundary_only() {
        assert_eq!(s(b"/Users/patrick/x and /Users/pat/y", h(b"/Users/pat")), b"/Users/<user>/x and ~/y");
        assert_eq!(s(b"home=/Users/pat", h(b"/Users/pat")), b"home=~");
        assert_eq!(s(b"/Users/pat2/x", h(b"/Users/pat")), b"/Users/<user>/x");
        assert_eq!(s(b"in /Users/pat:12 and (/Users/pat)", h(b"/Users/pat")), b"in ~:12 and (~)");
    }

    #[test]
    fn a_full_queue_counts_what_it_drops_keeps_draining_and_says_so_once_when_there_is_room() {
        let mut back = Backpressure::default();
        let mut queued: Vec<Vec<u8>> = Vec::new();
        let mut room = false;
        for chunk in [&b"a\nb\n"[..], b"c\n", b"d\ne\nf\n"] {
            back.offer(chunk.to_vec(), |c| {
                if room {
                    queued.push(c);
                }
                room
            });
        }
        assert!(queued.is_empty(), "nothing fits while the queue is full");
        room = true;
        back.offer(b"g\n".to_vec(), |c| {
            queued.push(c);
            room
        });
        // ONE marker for the six lines that could not be queued, BEFORE the chunk that found room
        assert_eq!(queued, vec![b"6 log lines dropped: the disk was slow\n".to_vec(), b"g\n".to_vec()]);
        back.offer(b"h\n".to_vec(), |c| {
            queued.push(c);
            room
        });
        assert_eq!(queued.len(), 3, "no second marker");
        // at the end of the pipe a still-owed marker is settled once there is room
        let mut late = Backpressure::default();
        late.offer(b"x\n".to_vec(), |_| false);
        let mut seen = Vec::new();
        assert!(!late.settle(|_| false));
        assert!(late.settle(|c| {
            seen.push(c);
            true
        }));
        assert_eq!(seen, vec![b"1 log lines dropped: the disk was slow\n".to_vec()]);
    }

    #[test]
    fn a_fixed_marker_is_a_line_of_its_own_after_a_partial_line_is_scrubbed() {
        let mut file: Vec<u8> = Vec::new();
        {
            let mut sink = LogSink { writer: &mut file, scrubber: LineScrubber::with_home(Some(b"/Users/pat".to_vec())) };
            sink.write_chunk(b"first\nhalf /Users/pat/a");
            sink.write_fixed("helper output cut: over 64 KiB");
            sink.write_chunk(b"after\n");
            sink.finish();
        }
        assert_eq!(file, b"first\nhalf ~/a\nhelper output cut: over 64 KiB\nafter\n");
    }

    #[test]
    fn a_macos_temp_folder_is_named_and_an_ordinary_var_path_is_left_alone() {
        assert_eq!(s(b"/private/var/folders/ab/cdef/T/_MEI123/x", None), b"<tmp>/_MEI123/x");
        assert_eq!(s(b"in /var/folders/ab/cdef/C/y and /var/folders/ab/c", None), b"in <tmp>/y and /var/folders/ab/c");
        assert_eq!(s(b"/var/log/system.log", None), b"/var/log/system.log");
    }

    #[test]
    fn a_long_line_is_cut_at_a_utf8_boundary_and_lines_are_cut_one_by_one() {
        let long = "é".repeat(LINE_MAX_BYTES);
        let cut = s(long.as_bytes(), None);
        assert!(cut.ends_with(b"..."));
        assert!(std::str::from_utf8(&cut[..cut.len() - 3]).is_ok(), "a character was split");
        assert!(cut.len() <= LINE_MAX_BYTES + 3);
        assert_eq!(s(&vec![b'y'; LINE_MAX_BYTES], None).len(), LINE_MAX_BYTES);
        assert_eq!(s(b"ab\ncd", None), b"ab\ncd");
    }

    #[test]
    fn a_line_that_could_not_be_checked_is_the_one_fixed_text_never_the_original() {
        assert_eq!(checked(|| None), REMOVED.as_bytes());
        assert_eq!(checked(|| -> Option<Vec<u8>> { panic!("a scrub that panicked") }), REMOVED.as_bytes());
        assert_eq!(checked(|| Some(b"fine".to_vec())), b"fine");
        // the line that does not fit the buffer: ONE removed line, the rest discarded to its newline, the next line is normal
        let mut scrubber = LineScrubber::with_home(None);
        let mut out = Vec::new();
        scrubber.feed(&vec![b'z'; PENDING_MAX + 500], &mut out);
        scrubber.feed(b" still the same line\nnext /Users/pat/x\n", &mut out);
        assert_eq!(out, format!("{REMOVED}\nnext /Users/<user>/x\n").as_bytes());
    }

    #[test]
    fn chunks_may_split_a_line_anywhere_and_a_last_line_without_a_newline_is_written() {
        let mut scrubber = LineScrubber::with_home(Some(b"/Users/pat".to_vec()));
        let mut out = Vec::new();
        for chunk in [&b"half /Us"[..], b"ers/pat/a\nsecond /Users/", b"pat/b", b"\nlast /Users/pat/c"] {
            scrubber.feed(chunk, &mut out);
        }
        assert_eq!(out, b"half ~/a\nsecond ~/b\n");
        scrubber.finish(&mut out);
        assert_eq!(out, b"half ~/a\nsecond ~/b\nlast ~/c\n");
    }

    #[test]
    fn the_sink_writes_only_scrubbed_lines_to_its_writer() {
        let mut file: Vec<u8> = Vec::new();
        {
            let mut sink = LogSink { writer: &mut file, scrubber: LineScrubber::with_home(Some(b"/Users/pat".to_vec())) };
            sink.write_chunk(b"Traceback: File \"/Users/pat/app/x.py\", line 3\n");
            sink.write_chunk(b"ValueError at /Users/pat/secret.txt");
            sink.finish();
        }
        assert_eq!(file, b"Traceback: File \"~/app/x.py\", line 3\nValueError at ~/secret.txt\n");
        assert!(!file.windows(3).any(|w| w == b"pat"));
    }

    #[test]
    fn scrub_line_keeps_a_panic_message_on_several_lines_and_never_returns_the_original_on_a_failure() {
        assert_eq!(scrub_line("PANIC panicked at x.rs:1:2:\nbad /Users/someone/f"), "PANIC panicked at x.rs:1:2:\nbad /Users/<user>/f");
    }

    fn through(chunks: &[&[u8]]) -> Vec<u8> {
        let mut scrubber = LineScrubber::with_home(Some(b"/Users/pat".to_vec()));
        let mut out = Vec::new();
        for chunk in chunks {
            scrubber.feed(chunk, &mut out);
        }
        scrubber.finish(&mut out);
        out
    }

    #[test]
    fn after_a_traceback_the_exception_line_keeps_its_class_and_the_message_goes() {
        let shown = through(&[b"Traceback (most recent call last):\n  File \"/Users/pat/x.py\", line 3, in f\nValueError: login typed Correct-Horse\nINFO: the next record\n"]);
        assert_eq!(shown, b"Traceback (most recent call last):\n  File \"~/x.py\", line 3, in f\nValueError\nINFO: the next record\n");
    }

    #[test]
    fn a_multi_line_message_is_dropped_up_to_the_next_record() {
        let shown = through(&[b"Traceback (most recent call last):\n  File \"x\", line 1\npkg.mod.Boom: first line\nlogin-like-synthetic-value\n\nmore of the message\ncrewhub host watch: the next record\n"]);
        assert_eq!(shown, b"Traceback (most recent call last):\n  File \"x\", line 1\npkg.mod.Boom\ncrewhub host watch: the next record\n");
    }

    #[test]
    fn a_traceback_behind_a_level_prefix_is_recognised_in_both_default_shapes() {
        let uvicorn = through(&[b"ERROR:    Traceback (most recent call last):\n  File \"x\", line 1\nValueError: private\nprivate tail\nERROR:    Application startup failed. Exiting.\n"]);
        assert_eq!(uvicorn, b"ERROR:    Traceback (most recent call last):\n  File \"x\", line 1\nValueError\nERROR:    Application startup failed. Exiting.\n");
        let logging = through(&[b"ERROR:uvicorn.error:Traceback (most recent call last):\n  File \"x\", line 1\nValueError: private\nprivate tail\nERROR:uvicorn.error:next\n"]);
        assert_eq!(logging, b"ERROR:uvicorn.error:Traceback (most recent call last):\n  File \"x\", line 1\nValueError\nERROR:uvicorn.error:next\n");
    }

    #[test]
    fn a_class_only_header_swallows_nothing_so_a_bare_record_after_it_is_kept() {
        let shown = through(&[b"Traceback (most recent call last):\n  File \"x\", line 1\nbuiltins.ValueError\na bare record\n"]);
        assert_eq!(shown, b"Traceback (most recent call last):\n  File \"x\", line 1\nbuiltins.ValueError\na bare record\n");
    }

    #[test]
    fn the_rule_works_across_chunks_and_a_chain_and_leaves_a_header_shaped_line_outside_a_traceback_alone() {
        let split = through(&[b"Traceback (most re", b"cent call last):\n  File \"x\", line 1\nValueErr", b"or: secret\nmore secret\nINFO: ok\n"]);
        assert_eq!(split, b"Traceback (most recent call last):\n  File \"x\", line 1\nValueError\nINFO: ok\n");
        let chain = through(&[b"Traceback (most recent call last):\n  File \"x\", line 1\nKeyError: a\n\nThe above exception was the direct cause of the following exception:\n\nTraceback (most recent call last):\n  File \"y\", line 2\nRuntimeError: b\n"]);
        assert_eq!(chain, b"Traceback (most recent call last):\n  File \"x\", line 1\nKeyError\nThe above exception was the direct cause of the following exception:\n\nTraceback (most recent call last):\n  File \"y\", line 2\nRuntimeError\n");
        assert_eq!(through(&[b"ValueError: not in a traceback\nplain line\n"]), b"ValueError: not in a traceback\nplain line\n");
    }

    #[test]
    fn a_cut_or_unchecked_line_ends_the_traceback_so_later_records_stay_whole() {
        // an over-long exception line: its class stands for it, and the records after it are kept
        let mut long = b"ValueError: ".to_vec();
        long.extend(std::iter::repeat(b'x').take(PENDING_MAX + 500));
        long.push(b'\n');
        let shown = through(&[b"Traceback (most recent call last):\n  File \"x\", line 1\n", &long, b"INFO: recovered\nan ordinary record\n"]);
        assert_eq!(shown, b"Traceback (most recent call last):\n  File \"x\", line 1\nValueError\nINFO: recovered\nan ordinary record\n");
        // an over-long line that is not an exception line (no class can be read): the fixed marker, and the same afterwards
        let junk = vec![b'!'; PENDING_MAX + 10];
        let marked = through(&[b"Traceback (most recent call last):\n  File \"x\", line 1\n", &junk, b"\nINFO: recovered\nan ordinary record\n"]);
        assert_eq!(marked, format!("Traceback (most recent call last):\n  File \"x\", line 1\n{REMOVED}\nINFO: recovered\nan ordinary record\n").as_bytes());
        // an over-long line with no traceback open is the fixed marker as before
        let plain = through(&[&junk, b"\nnext\n"]);
        assert_eq!(plain, format!("{REMOVED}\nnext\n").as_bytes());
    }

    #[test]
    fn the_pyinstaller_bootloader_line_after_a_traceback_is_a_record_and_is_kept_whole() {
        let shown = through(&[b"Traceback (most recent call last):\n  File \"entry.py\", line 36, in <module>\nModuleNotFoundError: No module named '_sqlite3'\n[PYI-123:ERROR] Failed to execute script 'entry' due to unhandled exception!\n"]);
        assert_eq!(shown, b"Traceback (most recent call last):\n  File \"entry.py\", line 36, in <module>\nModuleNotFoundError\n[PYI-123:ERROR] Failed to execute script 'entry' due to unhandled exception!\n");
    }
}
