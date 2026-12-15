//! App mode: the client as the engine of a desktop app.
//!
//! The app (Freefall for Windows) starts the client with `--app` and talks to
//! it over stdin and stdout, one JSON object per line. One long session with
//! the brain instead of one task per run: the person talks (push to talk) or
//! types any number of times, confirms risky steps in a dialog, and stops
//! everything with a button.
//!
//! In (stdin):
//!
//! ```text
//! {"cmd":"text","text":"..."}            a typed request
//! {"cmd":"audio","pcm":"<base64>"}       PCM16 24 kHz mono, push to talk held
//! {"cmd":"audio_end"}                    push to talk released
//! {"cmd":"confirm","id":"...","approved":true}
//! {"cmd":"stop"}                         same as Esc twice
//! {"cmd":"quit"}                         end the session and exit (stdin EOF too)
//! ```
//!
//! Out (stdout): `{"ev": ...}` with `connecting`, `ready`, `say`, `label`,
//! `commands`, `result`, `point`, `task`, `confirm`, `safety`, `stopped`,
//! `error`, `brain_error`.
//!
//! Screen frames go to the brain only while something is happening: from
//! the first push-to-talk chunk or typed request until the task ends, one
//! per second. Idle, nothing is captured.

use std::cell::RefCell;
use std::collections::VecDeque;
use std::rc::Rc;
use std::sync::mpsc::{Receiver, RecvTimeoutError, TryRecvError};
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::backend::Backends;
use crate::privacy::{CaptureScope, TargetBinding};
use crate::protocol::{BrainEvent, Mode};
use crate::session::{Client, ClientConfig, UserMonitor};
use crate::transport::WsTransport;

/// How the app configured this engine (command line of `--app`).
#[derive(Debug, Clone, PartialEq)]
pub struct AppArgs {
    pub brain: String,
    pub mode: Mode,
    /// Private mode: the executable name of the one app to share.
    pub private: Option<String>,
    /// The person accepted the drive-mode consent screen in the app.
    pub drive_consent: bool,
    pub fake: bool,
}

/// One message from the app.
#[derive(Debug, Clone, PartialEq)]
pub enum AppIn {
    Text(String),
    Audio(Vec<u8>),
    AudioEnd,
    Confirm { id: String, approved: bool },
    Stop,
    Quit,
}

pub fn parse_in(line: &str) -> Result<AppIn, String> {
    let v: Value = serde_json::from_str(line).map_err(|e| format!("bad app message: {e}"))?;
    let s = |k: &str| v.get(k).and_then(Value::as_str);
    Ok(match s("cmd").ok_or("app message without cmd")? {
        "text" => {
            let text = s("text").unwrap_or_default().trim();
            if text.is_empty() {
                return Err("empty text".into());
            }
            AppIn::Text(text.to_string())
        }
        "audio" => AppIn::Audio(base64_decode(s("pcm").ok_or("audio without pcm")?)?),
        "audio_end" => AppIn::AudioEnd,
        "confirm" => AppIn::Confirm {
            id: s("id").ok_or("confirm without id")?.to_string(),
            approved: v.get("approved").and_then(Value::as_bool).unwrap_or(false),
        },
        "stop" => AppIn::Stop,
        "quit" => AppIn::Quit,
        other => return Err(format!("unknown app cmd {other}")),
    })
}

/// Standard base64 (padding optional). No dependency for one decoder.
pub fn base64_decode(s: &str) -> Result<Vec<u8>, String> {
    fn val(c: u8) -> Option<u32> {
        Some(match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            _ => return None,
        } as u32)
    }
    let bytes: Vec<u8> = s.bytes().filter(|c| *c != b'=' && !c.is_ascii_whitespace()).collect();
    if bytes.len() % 4 == 1 {
        return Err("bad base64 length".into());
    }
    let mut out = Vec::with_capacity(bytes.len() * 3 / 4);
    for chunk in bytes.chunks(4) {
        let mut n = 0u32;
        for (i, c) in chunk.iter().enumerate() {
            n |= val(*c).ok_or("bad base64")? << (18 - 6 * i);
        }
        out.push((n >> 16) as u8);
        if chunk.len() > 2 {
            out.push((n >> 8) as u8);
        }
        if chunk.len() > 3 {
            out.push(n as u8);
        }
    }
    Ok(out)
}

/// What a fresh session needs from the OS each time (after a stop the
/// session is over for good and a new one starts).
pub struct SessionParts {
    pub backends: Backends,
    pub monitor: UserMonitor,
    /// Private mode: the app instance bound now.
    pub target: Option<TargetBinding>,
}

type Out = Rc<RefCell<Box<dyn FnMut(Value)>>>;
type Pending = Rc<RefCell<VecDeque<AppIn>>>;

const FRAME_EVERY: Duration = Duration::from_millis(1000);
const CONFIRM_MAX: Duration = Duration::from_secs(60);

/// Run until the app says quit or stdin closes. `make` gives the OS parts of
/// each new session. Errors that end the engine are returned; a lost brain
/// is retried (the app may still be starting it).
pub fn run_app(
    client_name: &str,
    args: &AppArgs,
    mut make: impl FnMut() -> Result<SessionParts, String>,
    rx: Receiver<String>,
    out: impl FnMut(Value) + 'static,
) -> Result<(), String> {
    if args.mode == Mode::Drive && !args.drive_consent {
        return Err("drive mode needs the consent the app asks for".into());
    }
    let out: Out = Rc::new(RefCell::new(Box::new(out)));
    let emit = {
        let out = out.clone();
        move |v: Value| (out.borrow_mut())(v)
    };
    let rx = Rc::new(rx);
    let pending: Pending = Rc::new(RefCell::new(VecDeque::new()));
    // Next app message: what the confirm dialog set aside first.
    let next = {
        let rx = rx.clone();
        let pending = pending.clone();
        let emit = emit.clone();
        move || -> Option<AppIn> {
            if let Some(m) = pending.borrow_mut().pop_front() {
                return Some(m);
            }
            loop {
                match rx.try_recv() {
                    Ok(line) => match parse_in(&line) {
                        Ok(m) => return Some(m),
                        Err(e) => emit(json!({"ev": "error", "message": e})),
                    },
                    Err(TryRecvError::Empty) => return None,
                    Err(TryRecvError::Disconnected) => return Some(AppIn::Quit),
                }
            }
        }
    };

    loop {
        // ---- connect a new session (the brain may still be starting) ----
        let parts = make()?;
        let mut cfg = ClientConfig::new(client_name);
        cfg.mode = args.mode;
        cfg.drive_consent = args.drive_consent;
        if let Some(name) = &args.private {
            let binding = parts.target.ok_or_else(|| format!("{name} is not running"))?;
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding,
                name: name.clone(),
            };
        }
        emit(json!({"ev": "connecting", "brain": args.brain}));
        let t = loop {
            match WsTransport::connect(&args.brain, Duration::from_secs(3)) {
                Ok(t) => break t,
                Err(_) => {
                    // Keep reading the app while waiting: quit must still work.
                    if let Some(AppIn::Quit) = next() {
                        return Ok(());
                    }
                    std::thread::sleep(Duration::from_millis(500));
                }
            }
        };
        let mut c = Client::new(cfg, t, parts.backends);
        c.set_user_monitor(parts.monitor);
        c.set_confirmer(confirmer(rx.clone(), pending.clone(), emit.clone()));
        let created = match c.start(Duration::from_secs(10)) {
            Ok(created) => created,
            Err(e) => {
                emit(json!({"ev": "error", "message": e}));
                std::thread::sleep(Duration::from_secs(1));
                continue;
            }
        };
        emit(json!({
            "ev": "ready",
            "session": created.session,
            "brain": created.brain,
            "mode": args.mode.as_str(),
            "private": args.private,
        }));

        match drive_session(&mut c, &next, &emit) {
            Ok(SessionEnd::Quit) => {
                let released = c.release_input();
                if !released.is_empty() {
                    emit(json!({"ev": "released", "keys": released}));
                }
                return Ok(());
            }
            Ok(SessionEnd::Stopped) => {
                emit(json!({"ev": "stopped"}));
            }
            Err(e) => {
                emit(json!({"ev": "error", "message": e}));
                std::thread::sleep(Duration::from_millis(500));
            }
        }
        // `c` drops here: anything still held is let go.
    }
}

enum SessionEnd {
    Quit,
    Stopped,
}

fn drive_session(
    c: &mut Client<WsTransport>,
    next: &impl Fn() -> Option<AppIn>,
    emit: &impl Fn(Value),
) -> Result<SessionEnd, String> {
    let mut busy = false; // a task is running or the person is talking
    let mut last_frame: Option<Instant> = None;
    let mut results_sent = 0;
    let frame = |c: &mut Client<WsTransport>, last: &mut Option<Instant>| -> Result<(), String> {
        c.capture_once()?;
        *last = Some(Instant::now());
        Ok(())
    };
    loop {
        while let Some(m) = next() {
            match m {
                AppIn::Text(text) => {
                    frame(c, &mut last_frame)?; // the request goes with a fresh screen
                    c.send_text(&text)?;
                    busy = true;
                }
                AppIn::Audio(pcm) => {
                    if !busy {
                        frame(c, &mut last_frame)?;
                        busy = true;
                    }
                    c.send_audio(&pcm)?;
                }
                AppIn::AudioEnd => c.end_audio()?,
                AppIn::Confirm { .. } => {} // late answer to a dialog that timed out
                AppIn::Stop => c.stop_now()?,
                AppIn::Quit => return Ok(SessionEnd::Quit),
            }
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(SessionEnd::Stopped);
        }
        let event = c.pump(Duration::from_millis(40))?;
        for p in c.points.drain(..) {
            emit(json!({"ev": "point", "x": p[0], "y": p[1]}));
        }
        if let Some(event) = event {
            match &event {
                BrainEvent::Say(s) => emit(json!({"ev": "say", "text": s.text})),
                BrainEvent::Label(l) => emit(json!({"ev": "label", "text": l.label, "detail": l.detail})),
                BrainEvent::Commands(cmds) => {
                    let lines: Vec<&str> = cmds.cmds.iter().map(|c| c.line.as_str()).collect();
                    emit(json!({"ev": "commands", "lines": lines}));
                }
                BrainEvent::TaskUpdated(t) => {
                    emit(json!({"ev": "task", "state": t.state, "title": t.title}));
                    busy = !matches!(t.state.as_str(), "done" | "stopped" | "failed" | "dismissed");
                }
                BrainEvent::Error(e) => emit(json!({"ev": "brain_error", "code": e.code, "message": e.message})),
                BrainEvent::Other(kind) if kind.starts_with("computer.safety") => {
                    emit(json!({"ev": "safety", "phase": kind.rsplit('.').next()}));
                }
                _ => {}
            }
        }
        for r in &c.results[results_sent..] {
            emit(json!({
                "ev": "result",
                "cmd_id": r.cmd_id,
                "ok": r.ok,
                "error": r.error,
                "observed": r.observed,
            }));
        }
        results_sent = c.results.len();
        if c.stopped() {
            return Ok(SessionEnd::Stopped);
        }
        if busy && last_frame.is_none_or(|t| t.elapsed() >= FRAME_EVERY) {
            frame(c, &mut last_frame)?;
        }
    }
}

/// The dialog: tell the app, wait for its answer up to the brain's
/// countdown (at most a minute), deny on timeout or Stop. Other messages
/// that arrive meanwhile are kept for the session loop.
fn confirmer(rx: Rc<Receiver<String>>, pending: Pending, emit: impl Fn(Value) + 'static) -> crate::session::Confirmer {
    Box::new(move |r| {
        let wait = Duration::from_secs_f64(r.countdown_s.clamp(5.0, CONFIRM_MAX.as_secs_f64()));
        emit(json!({
            "ev": "confirm",
            "id": r.confirm_id,
            "summary": r.summary,
            "countdown_s": wait.as_secs_f64(),
        }));
        let deadline = Instant::now() + wait;
        let answer = loop {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                break None;
            }
            match rx.recv_timeout(left) {
                Ok(line) => match parse_in(&line) {
                    Ok(AppIn::Confirm { id, approved }) if id == r.confirm_id => break Some(approved),
                    Ok(AppIn::Stop) => {
                        pending.borrow_mut().push_back(AppIn::Stop);
                        break Some(false);
                    }
                    Ok(AppIn::Quit) => {
                        pending.borrow_mut().push_back(AppIn::Quit);
                        break Some(false);
                    }
                    Ok(other) => pending.borrow_mut().push_back(other),
                    Err(_) => {}
                },
                Err(RecvTimeoutError::Timeout) => break None,
                Err(RecvTimeoutError::Disconnected) => {
                    pending.borrow_mut().push_back(AppIn::Quit);
                    break Some(false);
                }
            }
        };
        let approved = answer.unwrap_or(false);
        emit(json!({
            "ev": "confirm_done",
            "id": r.confirm_id,
            "approved": approved,
            "timed_out": answer.is_none(),
        }));
        approved
    })
}

/// `--app` arguments: `--app [--brain URL] [--mode M] [--private NAME] [--drive-consent] [--fake]`.
pub fn parse_app_args(args: &[String]) -> Result<AppArgs, String> {
    let mut a = AppArgs {
        brain: crate::protocol::DEFAULT_BRAIN_URL.into(),
        mode: Mode::DryRun,
        private: None,
        drive_consent: false,
        fake: false,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--app" => {}
            "--brain" => a.brain = value()?,
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background, guide or drive")?,
            "--private" => a.private = Some(value()?).filter(|p| !p.trim().is_empty()),
            "--drive-consent" => a.drive_consent = true,
            "--fake" => a.fake = true,
            other => return Err(format!("unknown app argument {other}")),
        }
    }
    if a.mode == Mode::Drive && !a.drive_consent {
        return Err("drive mode needs --drive-consent, given by the app's consent screen".into());
    }
    Ok(a)
}

/// Read stdin lines on a thread into a channel (EOF closes it: quit).
pub fn stdin_channel() -> Receiver<String> {
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        use std::io::BufRead;
        for line in std::io::stdin().lock().lines() {
            let Ok(line) = line else { break };
            if line.trim().is_empty() {
                continue;
            }
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    rx
}

/// Print one event as a JSON line and flush (the app reads it at once).
pub fn print_event(v: Value) {
    use std::io::Write;
    let mut o = std::io::stdout().lock();
    let _ = writeln!(o, "{v}");
    let _ = o.flush();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_matches_the_standard() {
        assert_eq!(base64_decode("aGVsbG8=").unwrap(), b"hello");
        assert_eq!(base64_decode("aGVsbG8").unwrap(), b"hello");
        assert_eq!(base64_decode("AAEC/w==").unwrap(), vec![0, 1, 2, 255]);
        assert_eq!(base64_decode("").unwrap(), Vec::<u8>::new());
        assert!(base64_decode("a").is_err());
        assert!(base64_decode("a$==").is_err());
    }

    #[test]
    fn app_messages_parse() {
        assert_eq!(
            parse_in(r#"{"cmd":"text","text":" hi "}"#).unwrap(),
            AppIn::Text("hi".into())
        );
        assert!(parse_in(r#"{"cmd":"text","text":"  "}"#).is_err());
        assert_eq!(
            parse_in(r#"{"cmd":"audio","pcm":"AAE="}"#).unwrap(),
            AppIn::Audio(vec![0, 1])
        );
        assert_eq!(
            parse_in(r#"{"cmd":"confirm","id":"c1","approved":true}"#).unwrap(),
            AppIn::Confirm {
                id: "c1".into(),
                approved: true
            }
        );
        // A missing answer is a no.
        assert_eq!(
            parse_in(r#"{"cmd":"confirm","id":"c1"}"#).unwrap(),
            AppIn::Confirm {
                id: "c1".into(),
                approved: false
            }
        );
        assert_eq!(parse_in(r#"{"cmd":"stop"}"#).unwrap(), AppIn::Stop);
        assert!(parse_in(r#"{"cmd":"rm -rf"}"#).is_err());
        assert!(parse_in("not json").is_err());
    }

    #[test]
    fn drive_needs_consent() {
        let s = |v: &[&str]| v.iter().map(|x| x.to_string()).collect::<Vec<_>>();
        assert!(parse_app_args(&s(&["--app", "--mode", "drive"])).is_err());
        let a = parse_app_args(&s(&["--app", "--mode", "drive", "--drive-consent"])).unwrap();
        assert!(a.drive_consent && a.mode == Mode::Drive);
        let a = parse_app_args(&s(&["--app"])).unwrap();
        assert_eq!((a.mode, a.private), (Mode::DryRun, None));
        assert_eq!(parse_app_args(&s(&["--app", "--private", " "])).unwrap().private, None);
    }
}
