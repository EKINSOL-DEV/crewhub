//! The shell keeps the engine's port for as long as it runs it (CL-333, the open end of CL-321).
//!
//! Before, the shell bound `127.0.0.1:<port>`, handed the LISTENING socket to the engine as descriptor 3 and then dropped its own copy. The engine proved itself
//! before the window navigated (CL-321), but if the engine died after that and another local program took the freed port, WebKit's own load could show that
//! program's look-alike page for a moment. Now the shell KEEPS its copy: the socket stays open in this process until the app ends, so while the window can navigate to the port nobody else can bind it. If the engine dies, the port keeps listening with nobody accepting (a load just
//! waits until the problem page replaces it); "Start again" hands the SAME socket to the new engine (no gap at all); "Use another port" starts the engine on the new port and keeps the
//! old one too (every port the app has held stays until quit). The proof still decides that what answers is THE engine; this decides that nothing else CAN answer.
//!
//! The kept copy is a plain std `TcpListener`: close-on-exec (std's default), so no child of the shell (the sidecar gets its own duplicate as descriptor 3, a helper
//! or the job supervisor gets none) holds the port after the shell is gone, and no SO_REUSEPORT (std never sets it), so another program cannot bind beside it.

use std::net::TcpListener;
use std::sync::{Mutex, PoisonError};

/// How many distinct ports the app may hold in one run (CL-402, the coordinator 15 October): each costs a descriptor, a socket and its backlog, and a held port is never released until
/// quit. The first port counts: at five, "Use another port" is refused (the menu item says so) until the app is quit and opened again; what is held stays held.
pub const MAX_HELD: usize = 5;

/// Every port this app has held since it started, with its listening socket, until the app ends. A port is NEVER released while the app runs (the outside review, round 1 of PR 748:
/// "Use another port" used to let the old one go right after `location.replace`, which does not prove the old document and its late requests are gone; a program could
/// bind the freed port and answer one of them). The engine runs on the CURRENT port only (`State.port`); an old port just stays bound, with nobody accepting, until quit.
pub struct Hold {
    kept: Mutex<Vec<(u16, TcpListener)>>,
}

impl Hold {
    pub const fn new() -> Hold {
        Hold { kept: Mutex::new(Vec::new()) }
    }

    /// Keep `listener`'s port. True when it is kept or already was (a port that is already kept stays as it is: the same socket, however many duplicates exist). **False when the
    /// budget refuses it** (CL-402): `MAX_HELD` distinct ports are held and this one is new; the listener is dropped (the caller holds nothing of it), and everything held stays held.
    /// The limit lives HERE, in the one place that inserts, so no road (the menu, the lab's knob, a start that names a new port) can hold a sixth port.
    pub fn keep(&self, listener: TcpListener) -> bool {
        let Ok(port) = listener.local_addr().map(|a| a.port()) else {
            return false; // a socket that cannot say its address is not one the shell can vouch for
        };
        let mut kept = self.kept.lock().unwrap_or_else(PoisonError::into_inner);
        if kept.iter().any(|(held, _)| *held == port) {
            return true;
        }
        if kept.len() >= MAX_HELD {
            return false;
        }
        kept.push((port, listener));
        true
    }

    /// A duplicate of the kept listener for `port` (the next start hands it to the engine as descriptor 3: no moment in which the port is free). The kept socket itself stays.
    pub fn take(&self, port: u16) -> Option<TcpListener> {
        let kept = self.kept.lock().unwrap_or_else(PoisonError::into_inner);
        kept.iter().find(|(held, _)| *held == port).and_then(|(_, listener)| listener.try_clone().ok())
    }

    /// True when `MAX_HELD` distinct ports are held: no further switch is allowed.
    pub fn at_budget(&self) -> bool {
        self.kept.lock().unwrap_or_else(PoisonError::into_inner).len() >= MAX_HELD
    }

    /// True while this app holds `port` (every port it ever held, until quit: `check_engine` also requires that it is the CURRENT port).
    pub fn holds(&self, port: u16) -> bool {
        self.kept.lock().unwrap_or_else(PoisonError::into_inner).iter().any(|(held, _)| *held == port)
    }
}

/// Why "Use another port" did not choose a port.
#[derive(Debug, PartialEq)]
pub enum SwitchRefusal {
    /// `MAX_HELD` ports are held already.
    Budget,
    /// No free port was found.
    NoFreePort,
}

/// The next port for "Use another port", decided WITHOUT touching anything (no setting is written, no engine stopped): the budget is asked first, then `next_free` (only if the budget
/// allows). The caller holds the stack lock while it asks and while it acts on the answer, so two switches cannot both pass. A refusal changes nothing: the current port and every held port stay.
pub fn plan_switch(hold: &Hold, current: u16, next_free: impl FnOnce(u16) -> Option<u16>) -> Result<u16, SwitchRefusal> {
    if hold.at_budget() {
        return Err(SwitchRefusal::Budget);
    }
    next_free(current).ok_or(SwitchRefusal::NoFreePort)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpStream;
    use std::time::{Duration, Instant};

    fn bound() -> (TcpListener, u16) {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        (listener, port)
    }

    #[test]
    fn a_kept_port_cannot_be_taken_by_another_program_even_when_the_engines_copy_is_gone() {
        let hold = Hold::new();
        let (listener, port) = bound();
        let engines_copy = listener.try_clone().unwrap(); // what the sidecar holds as descriptor 3
        hold.keep(listener);
        assert!(hold.holds(port));
        drop(engines_copy); // the engine died
        assert!(TcpListener::bind(("127.0.0.1", port)).is_err(), "nobody else can bind the port while the shell keeps it");
    }

    #[test]
    fn a_restart_gets_a_duplicate_of_the_same_socket_and_the_port_is_never_free() {
        let hold = Hold::new();
        let (listener, port) = bound();
        hold.keep(listener);
        let again = hold.take(port).expect("the same port is handed back");
        assert_eq!(again.local_addr().unwrap().port(), port);
        drop(again); // the engine of that start ended
        assert!(hold.holds(port) && TcpListener::bind(("127.0.0.1", port)).is_err(), "the kept socket still holds the port");
    }

    /// the outside review, PR 748 round 1 (P1): "Use another port" must not release the old port. After the switch the old port is still held: a foreign bind of it gets EADDRINUSE, and a
    /// connection to it lands on OUR socket (the late request of the old document is never answered by another program).
    #[test]
    fn after_use_another_port_the_old_port_is_still_held_and_a_connection_to_it_reaches_our_socket() {
        let hold = Hold::new();
        let (old, old_port) = bound();
        hold.keep(old); // the engine ran here
        let (new, new_port) = bound();
        assert!(hold.take(new_port).is_none(), "the new port is not kept yet");
        hold.keep(new); // "Use another port": the next start keeps the new one
        assert!(hold.holds(old_port) && hold.holds(new_port), "both are held until quit");
        assert!(TcpListener::bind(("127.0.0.1", old_port)).is_err(), "a foreign bind of the old port gets EADDRINUSE");
        // a late request of the old document: it connects to the old port ...
        let client = TcpStream::connect(("127.0.0.1", old_port)).expect("the old port still accepts the connection into its backlog");
        let client_addr = client.local_addr().unwrap();
        // ... and it is OUR socket that has it (nobody else listens there)
        let ours = hold.take(old_port).expect("the old port is still ours");
        ours.set_nonblocking(true).unwrap();
        let began = Instant::now();
        let accepted = loop {
            match ours.accept() {
                Ok((stream, peer)) => break (stream, peer),
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock && began.elapsed() < Duration::from_secs(2) => std::thread::sleep(Duration::from_millis(10)),
                Err(error) => panic!("the held socket did not get the connection: {error}"),
            }
        };
        assert_eq!(accepted.1, client_addr, "the connection that went to the old port is on our held socket");
    }

    /// CL-402 (outside review r1): the sixth distinct port is refused BY `keep` itself (the one place that inserts), and the five held ports stay held.
    #[test]
    fn a_sixth_keep_is_refused_and_the_five_held_ports_stay_held() {
        let hold = Hold::new();
        let mut ports = Vec::new();
        for _ in 0..MAX_HELD {
            let (listener, port) = bound();
            assert!(hold.keep(listener), "a port is kept while the budget is not used");
            ports.push(port);
        }
        assert_eq!(MAX_HELD, 5);
        assert!(hold.at_budget());
        let (sixth, sixth_port) = bound();
        assert!(!hold.keep(sixth), "the sixth distinct port is refused by keep itself");
        assert!(!hold.holds(sixth_port), "a refused port is not held (its listener was dropped)");
        let same = hold.take(ports[0]).expect("a kept port can still be handed to a restart");
        assert!(hold.keep(same), "a restart on an already-held port is not a new port");
        for port in &ports {
            assert!(hold.holds(*port), "every held port stays held");
            assert!(TcpListener::bind(("127.0.0.1", *port)).is_err(), "and nobody else can bind it");
        }
    }

    /// CL-402 (outside review r1): the switch's decision, without a window: at the budget it refuses BEFORE it looks for a port (nothing is asked, nothing changes: the current port and the held
    /// ports stay), under it the next free port is the answer.
    #[test]
    fn a_switch_at_the_budget_is_refused_before_it_asks_for_a_port_and_changes_nothing() {
        let hold = Hold::new();
        let (current, current_port) = bound();
        assert!(hold.keep(current));
        assert_eq!(plan_switch(&hold, current_port, |p| Some(p + 1)), Ok(current_port + 1));
        assert_eq!(plan_switch(&hold, current_port, |_| None), Err(SwitchRefusal::NoFreePort));
        for _ in 1..MAX_HELD {
            let (listener, _) = bound();
            assert!(hold.keep(listener));
        }
        let asked = std::cell::Cell::new(0);
        let refused = plan_switch(&hold, current_port, |_| {
            asked.set(asked.get() + 1);
            Some(1)
        });
        assert_eq!(refused, Err(SwitchRefusal::Budget));
        assert_eq!(asked.get(), 0, "no port was looked for");
        assert!(hold.holds(current_port) && hold.at_budget(), "the current port is still held and the budget is still used");
    }

    #[test]
    fn a_port_that_was_never_kept_is_not_held() {
        let hold = Hold::new();
        assert!(!hold.holds(1) && hold.take(1).is_none());
        let (listener, port) = bound();
        drop(listener);
        assert!(!hold.holds(port));
    }
}
