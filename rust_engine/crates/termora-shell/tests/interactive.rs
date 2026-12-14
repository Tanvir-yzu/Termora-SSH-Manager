//! The real termora-shell binary in a real PTY (the same session code Termora uses).

use std::time::{Duration, Instant};

use terminal_core::{PtyConfig, ReadOutcome, Session};

const BIN: &str = env!("CARGO_BIN_EXE_termora-shell");

fn spawn(args: &[&str]) -> Session {
    let mut argv = vec![BIN.to_string()];
    argv.extend(args.iter().map(|s| s.to_string()));
    let mut env: Vec<(String, String)> = std::env::vars().collect();
    env.retain(|(k, _)| k != "TERMORA_SHELL_HISTORY");
    Session::spawn(&PtyConfig { argv, env, cwd: Some(std::env::temp_dir().display().to_string()), cols: 100, rows: 30 })
        .unwrap()
}

fn read_until(s: &Session, secs: u64, want: &str) -> (String, bool) {
    let deadline = Instant::now() + Duration::from_secs(secs);
    let mut all = String::new();
    while Instant::now() < deadline {
        match s.read_text(1 << 16, Duration::from_millis(50)) {
            ReadOutcome::Data(d) => {
                all.push_str(&d);
                if all.contains(want) {
                    return (all, true);
                }
            }
            ReadOutcome::Timeout => {}
            ReadOutcome::Eof => break,
        }
    }
    (all, false)
}

#[test]
fn interactive_session() {
    let s = spawn(&[]);
    let (banner, ok) = read_until(&s, 20, "termora");
    assert!(ok && banner.contains("Termora Shell"), "{banner:?}");
    s.write(b"export TSH_X=42 && echo value-$TSH_X\r").unwrap();
    let (out, ok) = read_until(&s, 20, "value-42");
    assert!(ok, "{out:?}");
    s.write(b"nonexistent-cmd-xyz\r").unwrap();
    assert!(read_until(&s, 20, "command not found").1);
    s.write(b"exit 3\r").unwrap();
    let info = s.wait(Duration::from_secs(20)).expect("shell exits");
    assert_eq!(info.code, Some(3));
}

#[test]
#[ignore = "open issue: 0x03 written to a ConPTY does not stop ping in automated runs on either engine \
            (see tests/terminal_engine/test_ctrl_c.py); run manually with --ignored"]
fn ctrl_c_interrupts_the_program_not_the_shell() {
    let s = spawn(&[]);
    assert!(read_until(&s, 20, "termora").1);
    #[cfg(windows)]
    s.write(b"ping -n 30 127.0.0.1\r").unwrap();
    #[cfg(not(windows))]
    s.write(b"sleep 30\r").unwrap();
    std::thread::sleep(Duration::from_millis(1500));
    let t = Instant::now();
    s.write(b"\x03").unwrap();
    std::thread::sleep(Duration::from_millis(500));
    s.write(b"echo still-alive\r").unwrap();
    let (out, ok) = read_until(&s, 20, "still-alive\r\n");
    assert!(ok, "shell did not survive Ctrl+C: {out:?}");
    assert!(t.elapsed() < Duration::from_secs(15), "the program was not interrupted");
    assert!(s.is_alive());
    s.write(b"exit\r").unwrap();
    assert!(s.wait(Duration::from_secs(20)).is_some());
}

#[test]
fn dash_c_mode() {
    let s = spawn(&["-c", "echo one ; false-cmd-xyz && echo never ; echo two"]);
    let (out, _) = read_until(&s, 20, "two");
    assert!(out.contains("one") && out.contains("two") && !out.contains("never"), "{out:?}");
    assert_eq!(s.wait(Duration::from_secs(20)).and_then(|i| i.code), Some(0));
}
