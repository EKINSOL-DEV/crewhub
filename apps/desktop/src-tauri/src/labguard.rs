//! The lab's hard refusal, compiled in ONLY with the Cargo feature `lab` (the coordinator, 10 October): a binary built with the feature runs only inside the Mac lab's
//! scratch folder. The lab scripts start it through `run_lab` (a throwaway HOME and secrets folder under the scratch folder); this repeats that rule in the
//! binary itself, so a lab bundle started any other way (Finder, a terminal, a script that forgot `run_lab`) starts NOTHING: no window, no sidecar, no file.
//!
//! The scratch folder is `<the user's home from the password database>/Work/crewhub-mac-lab-scratch/`: the real home is read from `getpwuid`, never from
//! `HOME` (which the lab replaces). `HOME`, `CHL_APP_DATA` and `CREWHUB_SECRETS_DIR` must all be set, absolute, free of `.` and `..` parts, and lie under
//! it; `HOME` may not be the real home; the identifier must be the lab's. Any other start exits 2 before the app is built.
//!
//! The text of a path is not enough (TASK-2 item 3): a link under the scratch folder (`scratch/home -> ~`) would pass a text comparison. So the same rules
//! are checked again on the RESOLVED paths: each path's nearest existing part with its links resolved (`canonicalize`), plus the rest, against the resolved
//! scratch folder and the resolved real home. A part that exists but cannot be resolved (a dangling link) is refused.

use std::path::{Component, Path, PathBuf};

pub const LAB_IDENTIFIER: &str = "be.ekinsol.crewhub.lab";
const SCRATCH: &str = "Work/crewhub-mac-lab-scratch";

/// The home folder of the running user from the password database (not `HOME`).
pub fn real_home() -> Option<String> {
    let mut buffer = vec![0 as libc::c_char; 16384];
    let mut entry: libc::passwd = unsafe { std::mem::zeroed() };
    let mut result: *mut libc::passwd = std::ptr::null_mut();
    let rc = unsafe { libc::getpwuid_r(libc::getuid(), &mut entry, buffer.as_mut_ptr(), buffer.len(), &mut result) };
    if rc != 0 || result.is_null() || entry.pw_dir.is_null() {
        return None;
    }
    let dir = unsafe { std::ffi::CStr::from_ptr(entry.pw_dir) };
    dir.to_str().ok().map(str::to_string)
}

/// The path with its links resolved: its nearest existing part canonicalised, plus the parts below it that do not exist yet. None: a part exists (also as
/// a dangling link) but cannot be resolved.
fn resolved(path: &Path) -> Option<PathBuf> {
    let mut existing = path.to_path_buf();
    let mut rest = Vec::new();
    loop {
        match std::fs::symlink_metadata(&existing) {
            Ok(_) => {
                let mut out = std::fs::canonicalize(&existing).ok()?;
                out.extend(rest.iter().rev());
                return Some(out);
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                rest.push(existing.file_name()?.to_owned());
                existing = existing.parent()?.to_path_buf();
            }
            Err(_) => return None,
        }
    }
}

/// `None` when the start is allowed, else the reason (one line, names and paths only).
pub fn refusal(identifier: &str, real_home: Option<&str>, home: Option<&str>, data: Option<&str>, secrets: Option<&str>) -> Option<String> {
    if identifier != LAB_IDENTIFIER {
        return Some(format!("a lab build must carry the identifier {LAB_IDENTIFIER}, not {identifier}"));
    }
    let Some(real) = real_home.filter(|h| h.starts_with('/') && h.len() > 1) else {
        return Some("the user's home folder could not be read from the password database".to_string());
    };
    let root = Path::new(real).join(SCRATCH);
    let under = |name: &str, value: Option<&str>| -> Option<String> {
        let Some(value) = value.filter(|v| !v.is_empty()) else {
            return Some(format!("{name} is not set"));
        };
        let path = Path::new(value);
        if !path.is_absolute() || path.components().any(|c| matches!(c, Component::ParentDir | Component::CurDir)) {
            return Some(format!("{name} ({value}) is not a plain absolute path"));
        }
        if !path.starts_with(&root) || path == root {
            return Some(format!("{name} ({value}) is not under {}", root.display()));
        }
        // the same on the resolved paths: a link under the scratch folder that leads out of it is refused
        let (Some(real_path), Some(real_root)) = (resolved(path), resolved(&root)) else {
            return Some(format!("{name} ({value}) or the scratch folder cannot be resolved (a dangling link?)"));
        };
        if !real_path.starts_with(&real_root) || real_path == real_root {
            return Some(format!("{name} ({value}) resolves to {}, which is not under {}", real_path.display(), real_root.display()));
        }
        None
    };
    let refused = under("HOME", home).or_else(|| under("CHL_APP_DATA", data)).or_else(|| under("CREWHUB_SECRETS_DIR", secrets));
    if refused.is_some() {
        return refused;
    }
    let (resolved_home, resolved_real) = (home.and_then(|h| resolved(Path::new(h))), resolved(Path::new(real)));
    if resolved_home.is_none() || resolved_home == resolved_real {
        return Some("HOME resolves to the real home".to_string());
    }
    None
}

/// The refusal for the environment as it is right now (the same reading `enforce` and `holds_now` use).
fn refusal_now(identifier: &str) -> Option<String> {
    let get = |name: &str| std::env::var(name).ok();
    refusal(identifier, real_home().as_deref(), get("HOME").as_deref(), get("CHL_APP_DATA").as_deref(), get("CREWHUB_SECRETS_DIR").as_deref())
}

/// Called first thing in `main` of a lab build: refuse and exit 2, or return.
pub fn enforce(identifier: &str) {
    if let Some(why) = refusal_now(identifier) {
        eprintln!("shell: LAB REFUSES TO START: {why}");
        std::process::exit(2);
    }
}

/// True while the lab's boundary holds RIGHT NOW: the knob that moves the port (labknobs) re-checks it where it acts, so it never acts outside the lab's scratch folder even if the
/// variable that asks for it is set (the coordinator, 15 October).
pub fn holds_now(identifier: &str) -> bool {
    refusal_now(identifier).is_none()
}

#[cfg(test)]
mod tests {
    use super::*;

    const REAL: Option<&str> = Some("/Users/someone");
    const HOME: Option<&str> = Some("/Users/someone/Work/crewhub-mac-lab-scratch/s10b/home");
    const DATA: Option<&str> = Some("/Users/someone/Work/crewhub-mac-lab-scratch/s10b/data");
    const SECRETS: Option<&str> = Some("/Users/someone/Work/crewhub-mac-lab-scratch/s10b/home/.config/crewhub-loops/secrets");

    #[test]
    fn a_start_inside_the_scratch_folder_with_the_lab_identifier_is_allowed() {
        assert_eq!(refusal(LAB_IDENTIFIER, REAL, HOME, DATA, SECRETS), None);
    }

    #[test]
    fn every_start_outside_the_scratch_folder_is_refused() {
        let refused = |id: &str, real: Option<&str>, home: Option<&str>, data: Option<&str>, secrets: Option<&str>| refusal(id, real, home, data, secrets).is_some();
        assert!(refused("be.ekinsol.crewhub", REAL, HOME, DATA, SECRETS)); // the real identifier
        assert!(refused(LAB_IDENTIFIER, None, HOME, DATA, SECRETS)); // no real home known
        assert!(refused(LAB_IDENTIFIER, REAL, REAL, DATA, SECRETS)); // HOME is the real home
        assert!(refused(LAB_IDENTIFIER, REAL, None, DATA, SECRETS));
        assert!(refused(LAB_IDENTIFIER, REAL, HOME, None, SECRETS)); // no data folder named: the app would take the system's
        assert!(refused(LAB_IDENTIFIER, REAL, HOME, Some("/Users/someone/Library/Application Support/be.ekinsol.crewhub.lab"), SECRETS));
        assert!(refused(LAB_IDENTIFIER, REAL, HOME, DATA, None));
        assert!(refused(LAB_IDENTIFIER, REAL, HOME, DATA, Some("/Users/someone/.config/crewhub-loops/secrets")));
        assert!(refused(LAB_IDENTIFIER, REAL, Some("/Users/someone/Work/crewhub-mac-lab-scratch/../.."), DATA, SECRETS)); // `..` climbs out
        assert!(refused(LAB_IDENTIFIER, REAL, Some("/Users/someone/Work/crewhub-mac-lab-scratch"), DATA, SECRETS)); // the scratch folder itself
        assert!(refused(LAB_IDENTIFIER, REAL, Some("/Users/someone/Work/crewhub-mac-lab-scratch-other/home"), DATA, SECRETS)); // a look-alike name
        assert!(refused(LAB_IDENTIFIER, REAL, Some("Work/crewhub-mac-lab-scratch/home"), DATA, SECRETS)); // relative
        assert!(refused(LAB_IDENTIFIER, REAL, Some("/nonexistent-lab-home"), Some("/nonexistent-lab-home/data"), SECRETS));
    }

    /// A link under the scratch folder that leads out of it (to another folder, to the real home, or nowhere) is refused; a real folder passes.
    #[test]
    fn a_link_under_the_scratch_folder_that_leads_out_of_it_is_refused() {
        use std::os::unix::fs::symlink;
        let nanos = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos();
        let base = std::fs::canonicalize(std::env::temp_dir()).unwrap().join(format!("labguard-test-{}-{nanos}", std::process::id()));
        let real = base.join("realhome");
        let scratch = real.join(SCRATCH);
        let decoy = base.join("decoy");
        std::fs::create_dir_all(scratch.join("home")).unwrap();
        std::fs::create_dir_all(&decoy).unwrap();
        symlink(&decoy, scratch.join("linkhome")).unwrap();
        symlink(&real, scratch.join("realhomelink")).unwrap();
        symlink(base.join("missing"), scratch.join("dangling")).unwrap();
        let text = |p: PathBuf| p.to_str().unwrap().to_string();
        let check = |home: &str| {
            let (h, d, s) = (text(scratch.join(home)), text(scratch.join(home).join("data")), text(scratch.join(home).join("secrets")));
            refusal(LAB_IDENTIFIER, Some(&text(real.clone())), Some(&h), Some(&d), Some(&s))
        };
        assert_eq!(check("home"), None, "a real folder under the scratch folder");
        assert!(check("linkhome").is_some_and(|why| why.contains("resolves to")), "a link to a folder outside");
        assert!(check("realhomelink").is_some(), "a link to the real home");
        assert!(check("dangling").is_some(), "a dangling link");
        // a link further down: the data folder under a real home is a link outside
        symlink(&decoy, scratch.join("home").join("data")).unwrap();
        assert!(check("home").is_some_and(|why| why.contains("CHL_APP_DATA")));
        assert_eq!(std::fs::read_dir(&decoy).unwrap().count(), 0, "nothing was written in the decoy");
        std::fs::remove_dir_all(&base).unwrap();
    }
}
