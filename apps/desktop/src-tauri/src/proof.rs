//! The engine proves it is THE engine this app started (CL-321). The shell makes a secret (32 bytes) and a start id (16 bytes) at every start and gives them to
//! the engine over a pipe, once (`sidecar::spawn`, descriptor 4). Before the window goes to the engine's address (and before every later navigation to it) the
//! shell sends a fresh random challenge to `POST /api/desktop/proof` and checks the answer:
//!
//!   proof = HMAC-SHA256(secret, "crewhub-proof-v1" || port (2 bytes, big endian) || start id (16) || challenge (32))
//!
//! computed by `crewhub_loops/desktop_proof.py` the same way (a known answer pins both). The compare is constant time (`Mac::verify_slice`). The secret, the
//! challenge and the proof are never logged or printed: only a fixed reason word is. A program that took the port cannot answer: it does not know the secret, a
//! recorded answer does not fit a new challenge, and it cannot ask the real engine (which holds the listening socket).

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::time::{Duration, Instant};

use hmac::{Hmac, Mac};
use sha2::Sha256;

pub const SECRET_LEN: usize = 32;
pub const START_ID_LEN: usize = 16;
pub const CHALLENGE_LEN: usize = 32;
const LABEL: &[u8] = b"crewhub-proof-v1";

/// What the shell and the engine share for ONE start. Not `Debug`: it cannot reach a log by accident. Zeroed when dropped.
#[derive(Clone)]
pub struct Secret {
    secret: [u8; SECRET_LEN],
    start_id: [u8; START_ID_LEN],
}

impl Drop for Secret {
    fn drop(&mut self) {
        for byte in self.secret.iter_mut().chain(self.start_id.iter_mut()) {
            unsafe { std::ptr::write_volatile(byte, 0) };
        }
    }
}

impl Secret {
    /// Fresh from the system's random source.
    pub fn generate() -> std::io::Result<Secret> {
        let mut secret = [0u8; SECRET_LEN];
        let mut start_id = [0u8; START_ID_LEN];
        getrandom::fill(&mut secret).map_err(|e| std::io::Error::other(format!("no random bytes: {e}")))?;
        getrandom::fill(&mut start_id).map_err(|e| std::io::Error::other(format!("no random bytes: {e}")))?;
        Ok(Secret { secret, start_id })
    }

    #[cfg(test)]
    pub fn from_parts(secret: [u8; SECRET_LEN], start_id: [u8; START_ID_LEN]) -> Secret {
        Secret { secret, start_id }
    }

    /// The 48 bytes the engine reads from the pipe: the secret, then the start id.
    pub fn wire(&self) -> [u8; SECRET_LEN + START_ID_LEN] {
        let mut out = [0u8; SECRET_LEN + START_ID_LEN];
        out[..SECRET_LEN].copy_from_slice(&self.secret);
        out[SECRET_LEN..].copy_from_slice(&self.start_id);
        out
    }

    fn mac(&self, port: u16, challenge: &[u8; CHALLENGE_LEN]) -> Hmac<Sha256> {
        let mut mac = Hmac::<Sha256>::new_from_slice(&self.secret).expect("HMAC takes a key of any length");
        mac.update(LABEL);
        mac.update(&port.to_be_bytes());
        mac.update(&self.start_id);
        mac.update(challenge);
        mac
    }

    #[cfg(test)]
    pub fn proof(&self, port: u16, challenge: &[u8; CHALLENGE_LEN]) -> [u8; 32] {
        self.mac(port, challenge).finalize().into_bytes().into()
    }

    /// True when `answer` is the proof for this port and challenge (constant time).
    pub fn verifies(&self, port: u16, challenge: &[u8; CHALLENGE_LEN], answer: &[u8]) -> bool {
        self.mac(port, challenge).verify_slice(answer).is_ok()
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn unhex(text: &str) -> Option<Vec<u8>> {
    if text.len() % 2 != 0 || !text.is_ascii() {
        return None;
    }
    (0..text.len()).step_by(2).map(|i| u8::from_str_radix(&text[i..i + 2], 16).ok()).collect()
}

/// The answer's `proof` field out of an HTTP answer, only for a 200.
fn proof_of_answer(answer: &str) -> Option<Vec<u8>> {
    if !(answer.starts_with("HTTP/1.0 200") || answer.starts_with("HTTP/1.1 200")) {
        return None;
    }
    let body = answer.split_once("\r\n\r\n")?.1;
    let value: serde_json::Value = serde_json::from_str(body.trim()).ok()?;
    unhex(value.get("proof")?.as_str()?)
}

/// The whole exchange (connect, write, read) has ONE absolute deadline, and the answer (about 100 bytes) one small cap: a program that trickles a byte a second,
/// or never ends, costs at most this long (the outside review, PR 681).
pub const DEADLINE: Duration = Duration::from_secs(3);
const ANSWER_CAP: usize = 4096;

/// Read the answer until EOF, the cap or `deadline`. A read error that is not EOF is "no answer" (it is never swallowed into an empty string).
fn read_answer(stream: &mut TcpStream, deadline: Instant) -> Result<String, &'static str> {
    let mut answer = Vec::new();
    let mut chunk = [0u8; 512];
    loop {
        let left = deadline.checked_duration_since(Instant::now()).filter(|d| !d.is_zero()).ok_or("no answer")?;
        stream.set_read_timeout(Some(left)).map_err(|_| "no answer")?;
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                answer.extend_from_slice(&chunk[..n]);
                if answer.len() > ANSWER_CAP {
                    return Err("no proof");
                }
            }
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => {}
            Err(_) => return Err("no answer"),
        }
    }
    String::from_utf8(answer).map_err(|_| "no proof")
}

/// Ask the program on `127.0.0.1:port` to prove itself with a FRESH challenge. Ok when the proof is right; else a fixed reason word (never a value):
/// `no answer` (nothing listens, no HTTP answer within `DEADLINE`), `no proof` (an answer without a proof: a program that is not ours, or an engine without
/// the route), `proof mismatch` (a proof that does not fit this challenge: a replay or a guess).
pub fn verify_engine(port: u16, secret: &Secret) -> Result<(), &'static str> {
    verify_engine_within(port, secret, DEADLINE)
}

pub fn verify_engine_within(port: u16, secret: &Secret, total: Duration) -> Result<(), &'static str> {
    let deadline = Instant::now() + total;
    let mut challenge = [0u8; CHALLENGE_LEN];
    getrandom::fill(&mut challenge).map_err(|_| "no random bytes")?;
    let address: SocketAddr = ([127, 0, 0, 1], port).into();
    let mut stream = TcpStream::connect_timeout(&address, total.min(Duration::from_millis(500))).map_err(|_| "no answer")?;
    let left = |d: Instant| d.checked_duration_since(Instant::now()).filter(|x| !x.is_zero()).ok_or("no answer");
    stream.set_write_timeout(Some(left(deadline)?)).map_err(|_| "no answer")?;
    let body = format!("{{\"challenge\":\"{}\"}}", hex(&challenge));
    let request = format!(
        "POST /api/desktop/proof HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{body}",
        body.len()
    );
    stream.write_all(request.as_bytes()).map_err(|_| "no answer")?;
    let answer = read_answer(&mut stream, deadline)?;
    if answer.is_empty() {
        return Err("no answer");
    }
    let proof = proof_of_answer(&answer).ok_or("no proof")?;
    if secret.verifies(port, &challenge, &proof) {
        Ok(())
    } else {
        Err("proof mismatch")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    fn secret() -> Secret {
        Secret::from_parts(std::array::from_fn(|i| i as u8), std::array::from_fn(|i| 100 + i as u8))
    }

    /// The same vector as the Python side computes with hmac/hashlib: secret 0..31, start id 100..115, port 18091, challenge 0..31.
    #[test]
    fn the_proof_matches_the_python_known_answer() {
        let challenge: [u8; 32] = std::array::from_fn(|i| i as u8);
        assert_eq!(hex(&secret().proof(18091, &challenge)), "93719ad3254d0721a952fa1996fb17bbf5f240e63fca0a079fe4d3e896fdbeb3");
    }

    #[test]
    fn a_proof_binds_the_port_the_challenge_and_the_start() {
        let challenge = [7u8; 32];
        let right = secret().proof(18091, &challenge);
        assert!(secret().verifies(18091, &challenge, &right));
        assert!(!secret().verifies(18092, &challenge, &right), "another port");
        assert!(!secret().verifies(18091, &[8u8; 32], &right), "another challenge: a replay");
        assert!(!secret().verifies(18091, &challenge, &right[..31]), "a short answer");
        assert!(!Secret::from_parts([9; 32], [100; 16]).verifies(18091, &challenge, &right), "another secret");
    }

    #[test]
    fn generated_secrets_differ_and_the_wire_form_is_secret_then_start_id() {
        let (a, b) = (Secret::generate().unwrap(), Secret::generate().unwrap());
        assert_ne!(a.wire(), b.wire());
        let wire = secret().wire();
        assert_eq!(&wire[..32], &(0..32).collect::<Vec<u8>>()[..]);
        assert_eq!(&wire[32..], &(100..116).collect::<Vec<u8>>()[..]);
    }

    fn serve_once(answer: impl Fn(&str) -> String + Send + 'static) -> u16 {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buffer = [0u8; 4096];
                let n = stream.read(&mut buffer).unwrap_or(0);
                let request = String::from_utf8_lossy(&buffer[..n]).to_string();
                let _ = stream.write_all(answer(&request).as_bytes());
            }
        });
        port
    }

    fn reply(body: &str) -> String {
        format!("HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{body}")
    }

    fn challenge_of(request: &str) -> [u8; 32] {
        let hexed = request.split("\"challenge\":\"").nth(1).unwrap().split('"').next().unwrap();
        unhex(hexed).unwrap().try_into().unwrap()
    }

    #[test]
    fn an_engine_that_knows_the_secret_passes_and_the_others_do_not() {
        let secret = secret();
        // the real engine: answers the proof for ITS port and the challenge it was sent
        let engine = {
            let secret = secret.clone();
            let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
            let port = listener.local_addr().unwrap().port();
            std::thread::spawn(move || {
                let (mut stream, _) = listener.accept().unwrap();
                let mut buffer = [0u8; 4096];
                let n = stream.read(&mut buffer).unwrap();
                let challenge = challenge_of(&String::from_utf8_lossy(&buffer[..n]));
                let _ = stream.write_all(reply(&format!("{{\"proof\":\"{}\"}}", hex(&secret.proof(port, &challenge)))).as_bytes());
            });
            port
        };
        assert_eq!(verify_engine(engine, &secret), Ok(()));
        // a fake that answers health-like text but has no proof route
        assert_eq!(verify_engine(serve_once(|_| reply("{\"ok\":true}")), &secret), Err("no proof"));
        assert_eq!(verify_engine(serve_once(|_| "HTTP/1.0 404 Not Found\r\n\r\n{}".to_string()), &secret), Err("no proof"));
        // a replay: a proof that was right for another challenge
        let old = hex(&secret.proof(18091, &[1u8; 32]));
        assert_eq!(verify_engine(serve_once(move |_| reply(&format!("{{\"proof\":\"{old}\"}}"))), &secret), Err("proof mismatch"));
        // garbage and nothing
        assert_eq!(verify_engine(serve_once(|_| reply("{\"proof\":\"zz\"}")), &secret), Err("no proof"));
        let dead = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = dead.local_addr().unwrap().port();
        drop(dead);
        assert_eq!(verify_engine(port, &secret), Err("no answer"));
    }

    /// the outside review, PR 681: a program that trickles one byte at a time (or says nothing) holds the check for the deadline, not for as long as it likes; an oversized
    /// answer is "no proof".
    #[test]
    fn a_trickling_or_silent_program_costs_at_most_the_deadline() {
        let secret = secret();
        let trickle = {
            let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
            let port = listener.local_addr().unwrap().port();
            std::thread::spawn(move || {
                if let Ok((mut stream, _)) = listener.accept() {
                    for _ in 0..40 {
                        if stream.write_all(b"x").is_err() {
                            break;
                        }
                        std::thread::sleep(Duration::from_millis(100));
                    }
                }
            });
            port
        };
        let begun = Instant::now();
        assert_eq!(verify_engine_within(trickle, &secret, Duration::from_millis(600)), Err("no answer"));
        assert!(begun.elapsed() < Duration::from_millis(1500), "the exchange ended by its deadline");
        let silent = {
            let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
            let port = listener.local_addr().unwrap().port();
            std::thread::spawn(move || {
                if let Ok((stream, _)) = listener.accept() {
                    std::thread::sleep(Duration::from_secs(2));
                    drop(stream);
                }
            });
            port
        };
        let begun = Instant::now();
        assert_eq!(verify_engine_within(silent, &secret, Duration::from_millis(400)), Err("no answer"));
        assert!(begun.elapsed() < Duration::from_millis(1200));
        let big = format!("HTTP/1.0 200 OK\r\n\r\n{}", "a".repeat(10_000));
        assert_eq!(verify_engine(serve_once(move |_| big.clone()), &secret), Err("no proof"));
    }
}
