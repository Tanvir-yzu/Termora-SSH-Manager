//! Termora Shell: a small, safe command shell built into Termora.
//!
//! Usage: `termora-shell` (interactive) or `termora-shell -c "command line"`.
//!
//! Line editing comes from the terminal's line discipline (conhost's cooked input on Windows: arrows,
//! F7 history; the tty's on Unix). History is saved to `$TERMORA_SHELL_HISTORY` if set.
//! It is not a POSIX shell: see `help` and docs/TERMORA_SHELL.md for exactly what it supports.

mod builtins;
mod executor;
mod history;
mod parser;

use std::collections::HashMap;
use std::io::{BufRead, IsTerminal, Write};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};

use executor::Shell;
use history::History;

static INTERRUPTED: AtomicBool = AtomicBool::new(false);

/// Ctrl+C must interrupt the running program, not the shell. (A *handler* is used, not "ignore":
/// an ignore flag would be inherited by the programs the shell starts.)
#[cfg(windows)]
fn install_interrupt_handler() {
    type Handler = unsafe extern "system" fn(u32) -> i32;
    #[link(name = "kernel32")]
    extern "system" {
        fn SetConsoleCtrlHandler(handler: Option<Handler>, add: i32) -> i32;
    }
    unsafe extern "system" fn on_ctrl(kind: u32) -> i32 {
        if kind <= 1 {
            // CTRL_C_EVENT / CTRL_BREAK_EVENT: handled (the shell keeps running)
            INTERRUPTED.store(true, Ordering::SeqCst);
            1
        } else {
            0
        }
    }
    // SAFETY: registers a static function that only touches an atomic.
    unsafe {
        SetConsoleCtrlHandler(Some(on_ctrl), 1);
    }
}

#[cfg(unix)]
fn install_interrupt_handler() {
    extern "C" {
        fn signal(sig: i32, handler: extern "C" fn(i32)) -> usize;
    }
    extern "C" fn on_sigint(_: i32) {
        INTERRUPTED.store(true, Ordering::SeqCst);
    }
    // SAFETY: the handler only stores to an atomic (async-signal-safe). Handlers reset to the
    // default on exec, so started programs still get SIGINT normally.
    unsafe {
        signal(2, on_sigint);
    }
}

fn prompt(sh: &Shell) -> String {
    let cwd = sh.cwd.display().to_string();
    let shown = match sh.home() {
        Some(h) if cwd == h => "~".to_owned(),
        Some(h) if cwd.starts_with(&format!("{h}{}", std::path::MAIN_SEPARATOR)) => format!("~{}", &cwd[h.len()..]),
        _ => cwd,
    };
    let mark = if sh.last_status == 0 { "\x1b[32m❯\x1b[0m" } else { "\x1b[31m❯\x1b[0m" };
    format!("\x1b[36mtermora\x1b[0m \x1b[1;34m{shown}\x1b[0m {mark} ")
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let env: HashMap<String, String> = std::env::vars().collect();
    let cwd = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
    let history_file = std::env::var_os("TERMORA_SHELL_HISTORY").map(PathBuf::from);
    let (stdout, stderr) = (std::io::stdout(), std::io::stderr());

    match args.first().map(String::as_str) {
        Some("-c") => {
            let line = args[1..].join(" ");
            let mut sh = Shell::new(env, cwd, History::new(None));
            let code = sh.run_line(&line, &mut stdout.lock(), &mut stderr.lock());
            std::process::exit(sh.exit_requested.unwrap_or(code));
        }
        Some("--version") => {
            println!("termora-shell {}", env!("CARGO_PKG_VERSION"));
            return;
        }
        Some(other) => {
            eprintln!("usage: termora-shell [-c COMMAND | --version] (unknown argument {other:?})");
            std::process::exit(2);
        }
        None => {}
    }

    install_interrupt_handler();
    let mut sh = Shell::new(env, cwd, History::new(history_file));
    sh.env.insert("SHELL".into(), std::env::current_exe().map(|p| p.display().to_string()).unwrap_or_default());
    let interactive = std::io::stdin().is_terminal();
    if interactive {
        println!("Termora Shell {} — type `help` for commands, `exit` to leave.", env!("CARGO_PKG_VERSION"));
    }
    let stdin = std::io::stdin();
    let mut line = String::new();
    loop {
        if interactive {
            print!("{}", prompt(&sh));
            let _ = stdout.lock().flush();
        }
        line.clear();
        INTERRUPTED.store(false, Ordering::SeqCst);
        match stdin.lock().read_line(&mut line) {
            Ok(0) if INTERRUPTED.swap(false, Ordering::SeqCst) => {
                println!();
                continue;
            }
            Ok(0) => break, // end of input (Ctrl+D / Ctrl+Z Enter)
            Ok(_) => {}
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {
                println!();
                continue;
            }
            Err(e) => {
                eprintln!("termora-shell: {e}");
                break;
            }
        }
        let text = line.trim_end_matches(['\r', '\n']);
        if text.trim().is_empty() {
            continue;
        }
        sh.history.add(text);
        sh.run_line(text, &mut stdout.lock(), &mut stderr.lock());
        if let Some(code) = sh.exit_requested {
            std::process::exit(code);
        }
    }
    std::process::exit(sh.last_status);
}
