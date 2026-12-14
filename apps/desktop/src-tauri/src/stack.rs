//! The ONE stack lock (TASK-3 item 1, TASK-4): the only way to start, stop or update the sidecar and the jobs. Kept OUTSIDE the feature `updater`: the app
//! without updates needs it for starting and stopping (a restart from the menu, the wait for the port, the supervisor, provisioning, the setup code). Every
//! function that starts or stops a process takes a `&StackToken` (sidecar.rs), so it cannot be called without holding the lock; the one named exception is
//! the exit road (`RunEvent::Exit`), which stops what runs without waiting for anybody.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard, PoisonError, TryLockError};
use std::time::{Duration, Instant};

/// Who holds the stack: written under the lock, read by the Quit handler (which may not wait).
#[derive(Debug, Clone, PartialEq)]
pub struct Owner {
    pub what: &'static str,
    pub pid: u32,
    pub since: u64,
}

/// The only way to start, stop or update the stack. Every road that starts anything takes it with `try_take` and does NOT start without it; the updater
/// takes it with a bounded wait and holds it for the whole stopped phase. A panic while it is held poisons the mutex; poisoning is read through
/// `into_inner`, so the lock stays usable.
pub struct Stack {
    lock: Mutex<()>,
    owner: Mutex<Option<Owner>>,
    closed: AtomicBool, // the app is exiting (TASK-4 step A2 item 3): nothing is handed out any more, and a holder re-reads it before every spawn
    lifecycle: Mutex<()>, // TASK-4 step A3-1: "closed? + spawn + register" runs whole under it, and close() takes it, so it waits for a spawn half done
}

/// Held while the stack is ours: the functions that start or stop take a `&StackToken`, so "start without the lock" does not compile.
pub struct StackToken<'a> {
    stack: &'a Stack,
    _guard: MutexGuard<'a, ()>,
}

impl StackToken<'_> {
    /// The app is exiting (the tests read it; the start sites use `while_open`, which reads it under the lifecycle mutex).
    #[cfg(test)]
    pub fn closed(&self) -> bool {
        self.stack.is_closed()
    }

    /// Run `f` (a spawn AND its registration) whole while the app is not exiting (`Stack::while_open`).
    pub fn while_open<T>(&self, f: impl FnOnce() -> T) -> Option<T> {
        self.stack.while_open(f)
    }
}

impl Drop for StackToken<'_> {
    fn drop(&mut self) {
        *self.stack.owner.lock().unwrap_or_else(PoisonError::into_inner) = None;
    }
}

impl Default for Stack {
    fn default() -> Self {
        Self::new()
    }
}

impl Stack {
    pub const fn new() -> Stack {
        Stack { lock: Mutex::new(()), owner: Mutex::new(None), closed: AtomicBool::new(false), lifecycle: Mutex::new(()) }
    }

    /// TASK-4 step A3-1: ONE lifecycle mutex. `f` runs while holding it, and only when the app is not exiting (None then): every start site puts its
    /// "spawn + registration" (the helper slot, the child slot, the supervisor slot, the copier slot) into one such section, so `close()`, which takes the
    /// same mutex, either comes BEFORE the section (nothing is spawned) or AFTER it (the child is registered and the exit road ends it). A leaf lock:
    /// nothing waits for the exit thread while holding it.
    pub fn while_open<T>(&self, f: impl FnOnce() -> T) -> Option<T> {
        let _section = self.lifecycle.lock().unwrap_or_else(PoisonError::into_inner);
        if self.is_closed() {
            return None;
        }
        Some(f())
    }

    /// THE APP IS EXITING (TASK-4 step A2 item 3): from now on `try_take` and every `take_*` give nothing, and a holder that re-reads `closed()` before its
    /// spawn starts nothing. Called FIRST on the exit road; it never waits.
    pub fn close(&self) {
        let _section = self.lifecycle.lock().unwrap_or_else(PoisonError::into_inner); // waits for a spawn that is half done (A3-1)
        self.closed.store(true, Ordering::SeqCst);
    }

    pub fn is_closed(&self) -> bool {
        self.closed.load(Ordering::SeqCst)
    }

    /// Take it now, or None (somebody holds it).
    pub fn try_take(&self, what: &'static str) -> Option<StackToken<'_>> {
        if self.is_closed() {
            return None;
        }
        let guard = match self.lock.try_lock() {
            Ok(guard) => guard,
            Err(TryLockError::Poisoned(poisoned)) => poisoned.into_inner(),
            Err(TryLockError::WouldBlock) => return None,
        };
        // A3-2: closed may have been set while this took the mutex: then nothing is handed out (the guard is dropped)
        if self.is_closed() {
            return None;
        }
        let since = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
        *self.owner.lock().unwrap_or_else(PoisonError::into_inner) = Some(Owner { what, pid: std::process::id(), since });
        Some(StackToken { stack: self, _guard: guard })
    }

    #[cfg(any(feature = "updater", feature = "lab", test))]
    /// Wait for it, at most `wait` (a start in flight finishes and publishes what it started; the caller then stops that too).
    pub fn take_within(&self, what: &'static str, wait: Duration, step: Duration) -> Option<StackToken<'_>> {
        let started = Instant::now();
        loop {
            if let Some(token) = self.try_take(what) {
                return Some(token);
            }
            if self.is_closed() || started.elapsed() >= wait {
                return None;
            }
            std::thread::sleep(step);
        }
    }

    /// For the parts of ONE started stack that must not exclude each other (the supervisor's spawn, provisioning's helpers): wait at most `wait` while
    /// another part holds it briefly, but give up AT ONCE while `refuse` holds it (the update): it is never waited out.
    pub fn take_unless(&self, what: &'static str, refuse: &str, wait: Duration, step: Duration) -> Option<StackToken<'_>> {
        let started = Instant::now();
        loop {
            if let Some(token) = self.try_take(what) {
                return Some(token);
            }
            if self.is_closed() || self.holder() == Some(refuse) || started.elapsed() >= wait {
                return None;
            }
            std::thread::sleep(step);
        }
    }

    /// Who holds it now (None: nobody).
    pub fn holder(&self) -> Option<&'static str> {
        self.owner.lock().unwrap_or_else(PoisonError::into_inner).as_ref().map(|o| o.what)
    }
}

impl Stack {
    /// A part of ONE started stack that keeps trying (TASK-4 section 6 point 2): it waits `wait` per round for another part, and starts a new round when the
    /// round ran out while the generation it belongs to is still `current()` and the update does not hold the lock (`on_wait` says so, one line). It gives
    /// up (None) when the update holds the lock or its generation is over; a token taken for a generation that is over meanwhile is dropped at once.
    pub fn take_for(
        &self,
        what: &'static str,
        refuse: &str,
        wait: Duration,
        step: Duration,
        current: &dyn Fn() -> bool,
        on_wait: &mut dyn FnMut(),
    ) -> Option<StackToken<'_>> {
        loop {
            if !current() {
                return None;
            }
            match self.take_unless(what, refuse, wait, step) {
                Some(token) if current() => return Some(token),
                Some(_old) => return None, // the generation ended while it waited: nothing may start for it
                None if self.is_closed() || self.holder() == Some(refuse) => return None,
                None => on_wait(),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The deterministic two-thread model (TASK-3 item 1): a start in flight holds the lock while the updater waits; when it has published what it started,
    /// the updater gets the lock and stops it, so no sidecar survives; a start that comes while the updater holds the lock is refused and publishes nothing.
    #[test]
    fn a_start_in_flight_is_stopped_by_the_update_and_a_late_start_publishes_nothing() {
        use std::sync::mpsc::channel;
        use std::sync::Arc;
        static STACK: Stack = Stack::new();
        let published: Arc<Mutex<Vec<&'static str>>> = Arc::new(Mutex::new(Vec::new()));
        let (held_tx, held_rx) = channel();
        let (go_tx, go_rx) = channel::<()>();
        let starter = {
            let published = published.clone();
            std::thread::spawn(move || {
                let token = STACK.try_take("start").expect("nobody holds it yet");
                held_tx.send(()).unwrap();
                go_rx.recv().unwrap(); // the start is "in flight" until the test says go
                published.lock().unwrap().push("sidecar");
                drop(token);
            })
        };
        held_rx.recv().unwrap();
        let updater = {
            let published = published.clone();
            std::thread::spawn(move || {
                let token = STACK.take_within("update", Duration::from_secs(5), Duration::from_millis(2)).expect("the update gets the lock");
                assert_eq!(STACK.holder(), Some("update"));
                let stopped: Vec<&str> = std::mem::take(&mut *published.lock().unwrap()); // stop what was published
                let late = std::thread::spawn(|| STACK.try_take("late start").is_none()).join().unwrap();
                drop(token);
                (stopped, late)
            })
        };
        std::thread::sleep(Duration::from_millis(10));
        assert_eq!(STACK.holder(), Some("start"), "the updater waits while the start is in flight");
        go_tx.send(()).unwrap();
        starter.join().unwrap();
        let (stopped, late_refused) = updater.join().unwrap();
        assert_eq!(stopped, ["sidecar"], "the update stopped what the start in flight published");
        assert!(late_refused, "a start while the update holds the lock is refused");
        assert!(published.lock().unwrap().is_empty(), "no sidecar survives");
        assert_eq!(STACK.holder(), None);
        // a bounded wait on a held lock gives up
        let held = STACK.try_take("held").unwrap();
        assert!(std::thread::spawn(|| STACK.take_within("update", Duration::from_millis(10), Duration::from_millis(2)).is_none()).join().unwrap());
        drop(held);
    }
    /// The supervisor and provisioning belong to one started stack: they wait for each other briefly, but never for the update (found by m9d: with plain
    /// try_take the one that lost the race gave up, and the jobs did not start).
    #[test]
    fn parts_of_one_stack_wait_for_each_other_but_never_for_the_update() {
        static STACK: Stack = Stack::new();
        let step = Duration::from_millis(1);
        let jobs = STACK.try_take("jobs").unwrap();
        let waiter = std::thread::spawn(|| STACK.take_unless("provision", "update", Duration::from_secs(2), Duration::from_millis(1)).map(|_| ()).is_some());
        std::thread::sleep(Duration::from_millis(5));
        drop(jobs);
        assert!(waiter.join().unwrap(), "provision got the lock once the jobs let go of it");
        let update = STACK.try_take("update").unwrap();
        let started = Instant::now();
        assert!(std::thread::spawn(move || STACK.take_unless("jobs", "update", Duration::from_secs(2), step).is_none()).join().unwrap());
        assert!(started.elapsed() < Duration::from_millis(40), "the update is never waited out");
        drop(update);
    }
    /// CL-322: a "Start again" keeps waiting round after round while a helper holds the lock longer than one round (it is not refused for that), and gives up only when its own request
    /// is replaced (its generation is over) or the update holds the lock.
    #[test]
    fn a_restart_keeps_waiting_past_one_round_and_gives_up_only_when_replaced_or_for_the_update() {
        static STACK: Stack = Stack::new();
        let step = Duration::from_millis(1);
        // the helper takes and releases the lock INSIDE its own thread (a token holds a MutexGuard and cannot be moved to another thread)
        let (held_tx, held_rx) = std::sync::mpsc::channel::<()>();
        let releaser = std::thread::spawn(move || {
            let helper = STACK.try_take("provision").unwrap();
            held_tx.send(()).unwrap();
            std::thread::sleep(Duration::from_millis(80));
            drop(helper);
        });
        held_rx.recv().unwrap();
        let mut rounds = 0;
        let mut said = || rounds += 1;
        let got = STACK.take_for("restart", "update", Duration::from_millis(10), step, &|| true, &mut said).is_some();
        releaser.join().unwrap();
        assert!(got, "the restart got the lock once the helper let go, after several rounds");
        assert!(rounds >= 2, "it waited more than one round ({rounds})");
        // replaced while it waits: it gives up (the newer request owns the stack)
        let helper = STACK.try_take("provision").unwrap();
        let replaced = std::sync::atomic::AtomicBool::new(false);
        let mut flip = || replaced.store(true, std::sync::atomic::Ordering::SeqCst);
        let gave_up = STACK.take_for("restart", "update", Duration::from_millis(5), step, &|| !replaced.load(std::sync::atomic::Ordering::SeqCst), &mut flip).is_none();
        assert!(gave_up, "a replaced restart gives up");
        drop(helper);
        // the update holds it: given up at once
        let update = STACK.try_take("update").unwrap();
        let started = Instant::now();
        assert!(STACK.take_for("restart", "update", Duration::from_secs(2), step, &|| true, &mut || {}).is_none());
        assert!(started.elapsed() < Duration::from_millis(100), "the update is never waited out");
        drop(update);
    }

    /// CL-357: the watcher of a start does not give up while the update holds the lock (its refuse word is empty): the stack an update recovery boots again has a new, current watcher that
    /// must wait for the update's token to be let go. It still gives up when its generation is over.
    #[test]
    fn a_watcher_waits_out_the_update_but_not_an_old_generation() {
        static STACK: Stack = Stack::new();
        let (held_tx, held_rx) = std::sync::mpsc::channel::<()>();
        let update = std::thread::spawn(move || {
            let token = STACK.try_take("update").unwrap();
            held_tx.send(()).unwrap();
            std::thread::sleep(Duration::from_millis(60));
            drop(token);
        });
        held_rx.recv().unwrap();
        let mut rounds = 0;
        let mut said = || rounds += 1;
        let got = STACK.take_for("the window", "", Duration::from_millis(10), Duration::from_millis(1), &|| true, &mut said).is_some();
        update.join().unwrap();
        assert!(got, "the watcher got the lock once the update let go");
        assert!(rounds >= 1, "it waited ({rounds} rounds)");
        // an old generation gives up even though nobody holds anything against it
        assert!(STACK.take_for("the window", "", Duration::from_millis(10), Duration::from_millis(1), &|| false, &mut || {}).is_none());
    }

    /// The exiting state (TASK-4 step A2 item 3): once closed nothing is handed out, a holder sees it, and the bounded waits give up at once.
    #[test]
    fn a_closed_stack_hands_out_nothing_and_its_holder_sees_it() {
        static STACK: Stack = Stack::new();
        let held = STACK.try_take("start").unwrap();
        assert!(!held.closed());
        STACK.close();
        assert!(held.closed(), "the holder re-reads it before its spawn");
        drop(held);
        assert!(STACK.try_take("restart").is_none());
        let started = Instant::now();
        assert!(STACK.take_unless("jobs", "update", Duration::from_millis(20), Duration::from_millis(1)).is_none());
        assert!(started.elapsed() < Duration::from_millis(40));
    }

    /// TASK-4 step A3-1 and A3-2: close() waits for a section that is running and no section runs after close() returned; a try_take that got the
    /// mutex while close() ran gives nothing.
    #[test]
    fn close_waits_for_a_running_section_and_none_runs_after_it() {
        use std::sync::atomic::{AtomicBool, Ordering};
        use std::sync::Arc;
        static STACK: Stack = Stack::new();
        let (inside_tx, inside_rx) = std::sync::mpsc::channel();
        let finished = Arc::new(AtomicBool::new(false));
        let section = {
            let finished = finished.clone();
            std::thread::spawn(move || {
                STACK.while_open(|| {
                    inside_tx.send(()).unwrap();
                    std::thread::sleep(Duration::from_millis(20));
                    finished.store(true, Ordering::SeqCst); // the "spawn + registration"
                })
            })
        };
        inside_rx.recv().unwrap();
        STACK.close(); // must wait for the section
        assert!(finished.load(Ordering::SeqCst), "close() returned while a section was half done");
        assert!(section.join().unwrap().is_some());
        assert!(STACK.while_open(|| ()).is_none(), "no section runs after close()");
        // A3-2: a token taken before close is still a token, but a try_take that races close() gets nothing once closed is set
        static RACE: Stack = Stack::new();
        let held = RACE.try_take("start").unwrap();
        let racer = std::thread::spawn(|| {
            let started = Instant::now();
            loop {
                if let Some(token) = RACE.try_take("late") {
                    return Some(token.closed());
                }
                if RACE.is_closed() && started.elapsed() > Duration::from_millis(5) {
                    return None;
                }
                std::thread::sleep(Duration::from_millis(1));
            }
        });
        RACE.close();
        drop(held);
        assert_eq!(racer.join().unwrap(), None, "a try_take after close() gives nothing");
    }

    /// Two generations (TASK-4 section 6 point 2): a part of the OLD one that gets the token after a restart drops it at once and starts nothing; a part of
    /// the current one that runs out of its round while another part holds the lock tries again instead of giving up for good.
    #[test]
    fn a_part_of_an_old_generation_starts_nothing_and_a_current_part_keeps_trying() {
        use std::sync::atomic::{AtomicU64, Ordering};
        static STACK: Stack = Stack::new();
        static GENERATION: AtomicU64 = AtomicU64::new(1);
        let step = Duration::from_millis(1);
        let restart = STACK.try_take("restart").unwrap();
        let old = std::thread::spawn(move || {
            let mine = 1;
            STACK.take_for("jobs", "update", Duration::from_secs(2), step, &|| GENERATION.load(Ordering::SeqCst) == mine, &mut || {}).is_some()
        });
        std::thread::sleep(Duration::from_millis(5));
        GENERATION.store(2, Ordering::SeqCst); // the restart bumps the generation, then lets go of the lock
        drop(restart);
        assert!(!old.join().unwrap(), "the old generation's supervisor must not start");
        assert_eq!(STACK.holder(), None, "and it let go of the lock");
        // the current generation: one round runs out while provisioning holds the lock; the next round gets it
        let provision = STACK.try_take("provision").unwrap();
        let waiter = std::thread::spawn(move || {
            let mut rounds = 0;
            let got = STACK.take_for("jobs", "update", Duration::from_millis(5), step, &|| GENERATION.load(Ordering::SeqCst) == 2, &mut || rounds += 1).is_some();
            (got, rounds)
        });
        std::thread::sleep(Duration::from_millis(20));
        drop(provision);
        let (got, rounds) = waiter.join().unwrap();
        assert!(got && rounds >= 1, "a round ran out ({rounds}) and the jobs still got the lock");
    }
}
