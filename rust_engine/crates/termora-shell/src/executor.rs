//! Shell state and command execution.
//!
//! External programs are started directly with `std::process::Command` (argv, never a command
//! string), so nothing typed is ever re-interpreted by another shell. They inherit the terminal and
//! the shell's environment and working directory.

use std::collections::HashMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command as Process;

use crate::builtins;
use crate::history::History;
use crate::parser::{self, Joiner, Vars};

pub struct Shell {
    pub env: HashMap<String, String>,
    pub cwd: PathBuf,
    pub prev_cwd: Option<PathBuf>,
    pub last_status: i32,
    pub history: History,
    pub exit_requested: Option<i32>,
}

impl Shell {
    pub fn new(env: HashMap<String, String>, cwd: PathBuf, history: History) -> Self {
        Self { env, cwd: builtins::clean_path(cwd), prev_cwd: None, last_status: 0, history, exit_requested: None }
    }

    pub fn home(&self) -> Option<String> {
        let keys: &[&str] = if cfg!(windows) { &["USERPROFILE", "HOME"] } else { &["HOME"] };
        keys.iter().find_map(|k| parser::lookup(&self.env, k).cloned())
    }

    /// Parse and run one line. Returns the status of the last command that ran.
    pub fn run_line(&mut self, line: &str, out: &mut dyn Write, err: &mut dyn Write) -> i32 {
        let segments = {
            let home = self.home();
            let vars = Vars { env: &self.env, last_status: self.last_status, home: home.as_deref() };
            parser::split(line, &vars)
        };
        let segments = match segments {
            Ok(s) => s,
            Err(e) => return self.syntax_error(&e, err),
        };
        let mut skip = false;
        for (text, then) in segments {
            if !skip {
                // Expand now, so variables set by earlier commands on the line are visible.
                let home = self.home();
                let vars = Vars { env: &self.env, last_status: self.last_status, home: home.as_deref() };
                match parser::parse(&text, &vars) {
                    Ok(cmds) => {
                        for cmd in cmds {
                            self.last_status = self.run_command(&cmd.argv, out, err);
                        }
                    }
                    Err(e) => return self.syntax_error(&e, err),
                }
                if self.exit_requested.is_some() {
                    break;
                }
            }
            skip = then == Joiner::IfOk && self.last_status != 0;
        }
        let _ = out.flush();
        self.last_status
    }

    fn syntax_error(&mut self, e: &parser::ParseError, err: &mut dyn Write) -> i32 {
        let _ = writeln!(err, "\x1b[31mtermora-shell: {e}\x1b[0m");
        self.last_status = 2;
        2
    }

    fn run_command(&mut self, argv: &[String], out: &mut dyn Write, err: &mut dyn Write) -> i32 {
        let name = argv[0].as_str();
        if builtins::is_builtin(name) {
            return builtins::run(self, argv, out, err);
        }
        let _ = out.flush();
        let Some(program) = find_executable(name, &self.env, &self.cwd) else {
            let _ = writeln!(err, "\x1b[31m{name}: command not found\x1b[0m (type `help` for built-in commands)");
            return 127;
        };
        let status = Process::new(&program)
            .args(&argv[1..])
            .current_dir(&self.cwd)
            .env_clear()
            .envs(&self.env)
            .status();
        match status {
            Ok(s) => s.code().unwrap_or(128 + signal_of(&s)),
            Err(e) => {
                let _ = writeln!(err, "\x1b[31m{name}: {e}\x1b[0m");
                126
            }
        }
    }
}

#[cfg(unix)]
fn signal_of(s: &std::process::ExitStatus) -> i32 {
    use std::os::unix::process::ExitStatusExt;
    s.signal().unwrap_or(0)
}
#[cfg(not(unix))]
fn signal_of(_s: &std::process::ExitStatus) -> i32 {
    0
}

fn is_file(p: &Path) -> bool {
    p.is_file()
}

/// Resolve a command name like the OS would: paths are taken as given (relative to `cwd`); bare
/// names are looked up on `PATH` (with `PATHEXT` on Windows). The current directory is *not*
/// searched for bare names.
pub fn find_executable(name: &str, env: &HashMap<String, String>, cwd: &Path) -> Option<PathBuf> {
    if name.is_empty() {
        return None;
    }
    let exts: Vec<String> = if cfg!(windows) {
        let pathext = parser::lookup(env, "PATHEXT").cloned().unwrap_or_else(|| ".COM;.EXE;.BAT;.CMD".into());
        let mut v = vec![String::new()];
        v.extend(pathext.split(';').filter(|e| !e.is_empty()).map(|e| e.to_lowercase()));
        v
    } else {
        vec![String::new()]
    };
    // Windows: a name is only run as typed if it already ends in a PATHEXT extension ("where.exe");
    // otherwise the extensions are tried in order ("where" -> "where.exe").
    let runnable_as_is = |p: &Path| {
        !cfg!(windows)
            || p.extension()
                .map(|e| format!(".{}", e.to_string_lossy().to_lowercase()))
                .is_some_and(|e| exts.contains(&e))
    };
    let with_ext = |base: &Path| -> Option<PathBuf> {
        exts.iter().find_map(|e| {
            let candidate = PathBuf::from(format!("{}{e}", base.display()));
            let ok = if e.is_empty() { runnable_as_is(&candidate) } else { true };
            (ok && is_file(&candidate)).then_some(candidate)
        })
    };
    if name.contains('/') || name.contains('\\') {
        let p = Path::new(name);
        let p = if p.is_absolute() { p.to_path_buf() } else { cwd.join(p) };
        return with_ext(&p).or_else(|| is_file(&p).then_some(p));
    }
    let path = parser::lookup(env, "PATH")?;
    std::env::split_paths(path).find_map(|dir| with_ext(&dir.join(name)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shell(dir: &Path) -> Shell {
        let mut env: HashMap<String, String> = std::env::vars().collect();
        env.insert("TSH_TEST".into(), "v".into());
        Shell::new(env, dir.to_path_buf(), History::new(None))
    }

    fn run(sh: &mut Shell, line: &str) -> (i32, String, String) {
        let (mut out, mut err) = (Vec::new(), Vec::new());
        let code = sh.run_line(line, &mut out, &mut err);
        (code, String::from_utf8_lossy(&out).into_owned(), String::from_utf8_lossy(&err).into_owned())
    }

    fn tmp(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("tsh-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn file_builtins_round_trip() {
        let d = tmp("files");
        let mut sh = shell(&d);
        assert_eq!(run(&mut sh, "mkdir -p a/b && touch a/b/f.txt && ls a/b").1.trim(), "f.txt");
        let listing = run(&mut sh, "cp a/b/f.txt a/g.txt ; mv a/g.txt a/h.txt ; ls a").1;
        assert_eq!(listing.split_whitespace().collect::<Vec<_>>(), ["b/", "h.txt"]);   // padded columns
        std::fs::write(d.join("a/h.txt"), "héllo\n").unwrap();
        assert_eq!(run(&mut sh, "cat a/h.txt").1, "héllo\n");
        assert_eq!(run(&mut sh, "cp a c").0, 1, "directory copy needs -r");
        assert_eq!(run(&mut sh, "cp -r a c && cat c/h.txt").1, "héllo\n");
        assert_eq!(run(&mut sh, "rm c").0, 1, "rm needs -r for directories");
        assert_eq!(run(&mut sh, "rm -r c && ls").1.trim(), "a/");
        assert_eq!(run(&mut sh, "rm -f does-not-exist").0, 0);
        assert!(run(&mut sh, "ls -l a").1.contains("h.txt"));
        assert!(run(&mut sh, "ls -a").1.contains("a/"));
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn cd_pwd_and_previous() {
        let d = tmp("cd");
        std::fs::create_dir(d.join("sub")).unwrap();
        let mut sh = shell(&d);
        run(&mut sh, "cd sub");
        assert!(run(&mut sh, "pwd").1.trim().ends_with("sub"));
        run(&mut sh, "cd -");
        assert!(!run(&mut sh, "pwd").1.trim().ends_with("sub"));
        assert_eq!(run(&mut sh, "cd nope").0, 1);
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn env_export_unset_and_expansion() {
        let d = tmp("env");
        let mut sh = shell(&d);
        assert_eq!(run(&mut sh, "export GREETING=hi && echo $GREETING ${TSH_TEST}").1, "hi v\n");
        assert_eq!(run(&mut sh, "export GREETING").1, "GREETING=hi\n");
        assert!(run(&mut sh, "env").1.contains("GREETING=hi"));
        run(&mut sh, "unset GREETING");
        assert_eq!(run(&mut sh, "echo [$GREETING]").1, "[]\n");
        assert_eq!(run(&mut sh, "export 1BAD=x").0, 1);
        assert_eq!(run(&mut sh, "echo -n x").1, "x");
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn lists_status_and_exit() {
        let d = tmp("lists");
        let mut sh = shell(&d);
        let (code, _, err) = run(&mut sh, "no-such-cmd-xyz && echo never");
        assert_eq!(code, 127);
        assert!(err.contains("command not found"));
        assert_eq!(run(&mut sh, "echo $?").1, "127\n");
        assert_eq!(run(&mut sh, "no-such-cmd-xyz ; echo after").1, "after\n");
        assert_eq!(run(&mut sh, "ls | more").0, 2);
        assert_eq!(run(&mut sh, "exit 4 ; echo no").0, 4);
        assert_eq!(sh.exit_requested, Some(4));
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn refuses_to_remove_home_or_root() {
        let d = tmp("rm");
        let mut sh = shell(&d);
        sh.env.insert(if cfg!(windows) { "USERPROFILE" } else { "HOME" }.into(), d.display().to_string());
        assert_eq!(run(&mut sh, "rm -r ~").0, 1);
        let root = if cfg!(windows) { "C:\\" } else { "/" };
        let (code, _, err) = run(&mut sh, &format!("rm -r {root}"));
        assert_eq!(code, 1);
        assert!(err.contains("refusing"), "{err}");
        assert!(d.exists());
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn external_commands_and_which() {
        let d = tmp("ext");
        let mut sh = shell(&d);
        let (code, out, _) = run(&mut sh, "which ls whoami");
        assert_eq!(code, 0);
        assert!(out.contains("ls: Termora Shell built-in"));
        #[cfg(windows)]
        {
            assert!(run(&mut sh, "which cmd").1.to_lowercase().contains("cmd.exe"));
            assert_eq!(run(&mut sh, "cmd /d /c exit 5").0, 5);
            assert_eq!(run(&mut sh, "where.exe nothing-here-xyz").0, 1);
        }
        #[cfg(not(windows))]
        {
            assert_eq!(run(&mut sh, "sh -c 'exit 5'").0, 5);
        }
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn history_and_help() {
        let d = tmp("hist");
        let mut sh = shell(&d);
        sh.history.add("first");
        sh.history.add("second");
        assert!(run(&mut sh, "history").1.contains("    2  second"));
        run(&mut sh, "history -c");
        assert_eq!(run(&mut sh, "history").1, "");
        let help = run(&mut sh, "help").1;
        for name in builtins::NAMES {
            assert!(help.contains(name), "help misses {name}");
        }
        let _ = std::fs::remove_dir_all(d);
    }
}
