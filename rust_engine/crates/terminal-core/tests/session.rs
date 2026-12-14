//! Real-PTY tests: these spawn the platform shell (cmd.exe / /bin/sh) through ConPTY / openpty.

use std::time::{Duration, Instant};

use terminal_core::{PtyConfig, ReadOutcome, Session};

fn env() -> Vec<(String, String)> {
    std::env::vars().collect()
}

#[cfg(windows)]
fn shell_c(cmd: &str) -> Vec<String> {
    vec!["cmd.exe".into(), "/d".into(), "/c".into(), cmd.into()]
}
#[cfg(not(windows))]
fn shell_c(cmd: &str) -> Vec<String> {
    vec!["/bin/sh".into(), "-c".into(), cmd.into()]
}
#[cfg(windows)]
fn interactive() -> Vec<String> {
    vec!["cmd.exe".into(), "/d".into(), "/q".into()]
}
#[cfg(not(windows))]
fn interactive() -> Vec<String> {
    vec!["/bin/sh".into()]
}
/// Enter in a real terminal is CR; conhost reads a following LF as a second key (Ctrl+J).
#[cfg(windows)]
const NL: &str = "\r";
#[cfg(not(windows))]
const NL: &str = "\n";

fn config(argv: Vec<String>) -> PtyConfig {
    PtyConfig {
        argv,
        env: env(),
        cwd: None,
        cols: 120,
        rows: 30,
    }
}

/// Strip escape sequences so assertions see the plain text the program printed.
fn plain(s: &str) -> String {
    let mut out = String::new();
    let mut chars = s.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\x1b' {
            match chars.next() {
                Some('[') => {
                    for c in chars.by_ref() {
                        if ('@'..='~').contains(&c) {
                            break;
                        }
                    }
                }
                Some(']') => {
                    while let Some(c) = chars.next() {
                        if c == '\x07' || (c == '\x1b' && chars.peek() == Some(&'\\')) {
                            break;
                        }
                    }
                }
                _ => {}
            }
        } else if c != '\r' {
            out.push(c);
        }
    }
    out
}

/// Read until `pred(all_output)` is true, EOF, or the deadline.
fn read_until(s: &Session, secs: u64, pred: impl Fn(&str) -> bool) -> (String, bool) {
    let deadline = Instant::now() + Duration::from_secs(secs);
    let mut all = String::new();
    while Instant::now() < deadline {
        match s.read_text(1 << 20, Duration::from_millis(100)) {
            ReadOutcome::Data(d) => {
                all.push_str(&d);
                if pred(&plain(&all)) {
                    return (all, false);
                }
            }
            ReadOutcome::Timeout => {}
            ReadOutcome::Eof => return (all, true),
        }
    }
    (all, false)
}

#[test]
fn runs_command_and_reports_exit_code() {
    let s = Session::spawn(&config(shell_c("echo termora-ok"))).unwrap();
    assert!(s.pid().is_some());
    let (out, eof) = read_until(&s, 20, |_| false);
    assert!(eof, "reader must reach EOF after the child exits");
    assert!(plain(&out).contains("termora-ok"), "output: {out:?}");
    let info = s.wait(Duration::from_secs(10)).expect("exit status");
    assert_eq!(info.code, Some(0));
    assert!(!s.is_alive());
    assert!(s.close(Duration::from_secs(5)));
}

/// ConPTY start-up queries are answered by the session: a short command must not stall for
/// conhost's ~3 s timeout, and the query must not leak into the output.
#[test]
fn short_command_exits_promptly() {
    let t = Instant::now();
    let s = Session::spawn(&config(shell_c("echo quick"))).unwrap();
    let (out, eof) = read_until(&s, 20, |_| false);
    assert!(eof);
    assert!(s.wait(Duration::from_secs(5)).is_some());
    assert!(t.elapsed() < Duration::from_millis(2000), "took {:?}", t.elapsed());
    assert!(!out.contains("\x1b[6n"), "start-up query leaked: {out:?}");
}

/// Regression: answering ConPTY's start-up cursor query leaked `ESC[1;1R` (the F3 key) into the
/// program's input, so PowerShell lost the first typed character ("rite-Output").
#[cfg(windows)]
#[test]
fn powershell_receives_first_keystroke() {
    let root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
    let ps = format!(r"{root}\System32\WindowsPowerShell\v1.0\powershell.exe");
    let s = Session::spawn(&config(vec![ps, "-NoLogo".into(), "-NoProfile".into()])).unwrap();
    let (_, eof) = read_until(&s, 30, |o| o.contains("PS "));
    assert!(!eof, "powershell exited");
    s.write(b"Write-Output (\"FIRST\" + (40+2))\r").unwrap();
    let (out, _) = read_until(&s, 30, |o| o.contains("FIRST42") || o.contains("CommandNotFound"));
    assert!(plain(&out).contains("FIRST42"), "first keystroke lost: {out:?}");
    s.close(Duration::from_secs(5));
}

#[test]
fn nonzero_exit_code() {
    let s = Session::spawn(&config(shell_c("exit 7"))).unwrap();
    let info = s.wait(Duration::from_secs(20)).expect("exit status");
    assert_eq!(info.code, Some(7));
}

#[test]
fn unicode_output() {
    let s = Session::spawn(&config(shell_c("echo héllo 世界"))).unwrap();
    let (out, _) = read_until(&s, 20, |o| o.contains("世界"));
    assert!(plain(&out).contains("héllo 世界"), "output: {out:?}");
}

#[test]
fn interactive_input_output() {
    let s = Session::spawn(&config(interactive())).unwrap();
    s.write(format!("echo marker-{}{NL}", 4242).as_bytes()).unwrap();
    let (out, _) = read_until(&s, 20, |o| o.contains("marker-4242\n") || o.matches("marker-4242").count() >= 2);
    assert!(plain(&out).contains("marker-4242"), "output: {out:?}");
    s.write(format!("exit 3{NL}").as_bytes()).unwrap();
    let info = s.wait(Duration::from_secs(20)).expect("shell must exit");
    assert_eq!(info.code, Some(3));
    assert!(s.write(b"x").is_err(), "writing to an exited session is an error");
}

#[test]
fn large_output_is_complete() {
    let dir = std::env::temp_dir().join(format!("termora-core-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let file = dir.join("big.txt");
    let lines = 20_000;
    let body: String = (0..lines).map(|i| format!("row {i:06} abcdefghijklmnopqrstuvwxyz\n")).collect();
    std::fs::write(&file, &body).unwrap();
    #[cfg(windows)]
    let cmd = format!("type {} & echo END-OF-DATA", file.display()); // no quotes: cmd /c ignores \" escapes
    #[cfg(not(windows))]
    let cmd = format!("cat '{}'; echo END-OF-DATA", file.display());
    // Small buffer: exercises back-pressure (the reader must block, not drop data).
    let s = Session::spawn_with_capacity(&config(shell_c(&cmd)), 64 * 1024).unwrap();
    let (out, _) = read_until(&s, 60, |o| o.contains("END-OF-DATA"));
    let text = plain(&out);
    assert!(text.contains("END-OF-DATA"), "did not finish, got {} bytes", out.len());
    for i in [0, 1, lines / 2, lines - 1] {
        assert!(text.contains(&format!("row {i:06} abc")), "missing row {i}");
    }
    assert!(out.len() > 2000, "expected substantial output, got {} bytes", out.len());
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn resize_changes_pty_size() {
    let s = Session::spawn(&config(interactive())).unwrap();
    assert_eq!(s.size(), Some((120, 30)));
    s.resize(90, 20).unwrap();
    assert_eq!(s.size(), Some((90, 20)));
    s.resize(1, 1).unwrap(); // clamped, never zero
    assert_eq!(s.size(), Some((10, 2)));
    assert!(s.close(Duration::from_secs(5)));
}

#[test]
fn kill_and_close_release_everything() {
    #[cfg(windows)]
    let argv = shell_c("ping -n 60 127.0.0.1 >nul");
    #[cfg(not(windows))]
    let argv = shell_c("sleep 60");
    let s = Session::spawn(&config(argv)).unwrap();
    std::thread::sleep(Duration::from_millis(300));
    assert!(s.is_alive());
    s.kill().unwrap();
    assert!(s.wait(Duration::from_secs(10)).is_some(), "kill must end the child");
    let t = Instant::now();
    assert!(s.close(Duration::from_secs(5)), "all threads must stop");
    assert!(t.elapsed() < Duration::from_secs(6));
    assert!(s.close(Duration::from_secs(1)), "close is idempotent");
}

#[test]
fn close_while_running() {
    let s = Session::spawn(&config(interactive())).unwrap();
    let t = Instant::now();
    assert!(s.close(Duration::from_secs(5)));
    assert!(t.elapsed() < Duration::from_secs(6));
    assert!(!s.is_alive());
    assert!(matches!(s.read(10, Duration::ZERO), ReadOutcome::Eof));
}

#[test]
fn many_concurrent_sessions() {
    let sessions: Vec<Session> = (0..10)
        .map(|i| Session::spawn(&config(shell_c(&format!("echo session-{i}")))).unwrap())
        .collect();
    for (i, s) in sessions.iter().enumerate() {
        let want = format!("session-{i}");
        let (out, _) = read_until(s, 30, |o| o.contains(&want));
        assert!(plain(&out).contains(&want));
    }
    for s in &sessions {
        assert!(s.close(Duration::from_secs(5)));
    }
}

#[test]
fn rejects_bad_arguments() {
    assert!(Session::spawn(&config(vec![])).is_err());
    assert!(Session::spawn(&config(vec!["a\0b".into()])).is_err());
    assert!(Session::spawn(&config(vec!["definitely-not-a-real-program-xyz".into()])).is_err());
}
