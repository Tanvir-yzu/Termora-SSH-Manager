//! Built-in commands. Each writes to the given output/error streams and returns an exit status.

use std::collections::HashMap;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::executor::{find_executable, Shell};

pub const NAMES: &[&str] = &[
    "help", "clear", "pwd", "cd", "ls", "cat", "mkdir", "touch", "rm", "cp", "mv", "echo", "env", "export",
    "unset", "history", "whoami", "date", "which", "exit",
];

const HELP: &[(&str, &str)] = &[
    ("help", "show this list"),
    ("clear", "clear the screen and scrollback"),
    ("pwd", "print the working directory"),
    ("cd [dir]", "change directory (no argument: home, `-`: previous)"),
    ("ls [-a] [-l] [path...]", "list a directory"),
    ("cat file...", "print files"),
    ("mkdir [-p] dir...", "create directories"),
    ("touch file...", "create files / update their modification time"),
    ("rm [-r] [-f] path...", "delete files (-r: directories too)"),
    ("cp [-r] src... dest", "copy files (-r: directories too)"),
    ("mv src... dest", "move or rename"),
    ("echo [-n] text...", "print text"),
    ("env", "print environment variables"),
    ("export NAME=value", "set an environment variable (`export NAME` shows it)"),
    ("unset NAME", "remove an environment variable"),
    ("history [-c]", "show (or clear) command history"),
    ("whoami", "print the user name"),
    ("date [-u]", "print the date and time (UTC)"),
    ("which name...", "show what a command name runs"),
    ("exit [code]", "leave the shell"),
];

pub fn is_builtin(name: &str) -> bool {
    NAMES.contains(&name)
}

type Out<'a> = &'a mut dyn Write;

/// Run builtin `argv[0]`. Errors are written as `name: message` to `err`.
pub fn run(sh: &mut Shell, argv: &[String], out: Out<'_>, err: Out<'_>) -> i32 {
    let name = argv[0].as_str();
    let args = &argv[1..];
    let result = match name {
        "help" => help(out),
        "clear" => write!(out, "\x1b[2J\x1b[3J\x1b[H").map(|_| 0).map_err(|e| e.to_string()),
        "pwd" => writeln!(out, "{}", sh.cwd.display()).map(|_| 0).map_err(|e| e.to_string()),
        "cd" => cd(sh, args),
        "ls" => ls(sh, args, out),
        "cat" => cat(sh, args, out),
        "mkdir" => mkdir(sh, args),
        "touch" => touch(sh, args),
        "rm" => rm(sh, args),
        "cp" => cp(sh, args),
        "mv" => mv(sh, args),
        "echo" => echo(args, out),
        "env" => env(&sh.env, out),
        "export" => export(sh, args, out),
        "unset" => {
            for a in args {
                sh.env.retain(|k, _| !names_equal(k, a));
            }
            Ok(0)
        }
        "history" => history(sh, args, out),
        "whoami" => {
            let user = crate::parser::lookup(&sh.env, if cfg!(windows) { "USERNAME" } else { "USER" })
                .cloned()
                .unwrap_or_else(|| "unknown".into());
            writeln!(out, "{user}").map(|_| 0).map_err(|e| e.to_string())
        }
        "date" => writeln!(out, "{}", utc_now()).map(|_| 0).map_err(|e| e.to_string()),
        "which" => which(sh, args, out),
        "exit" => {
            let code = match args.first() {
                None => sh.last_status,
                Some(a) => match a.parse::<i32>() {
                    Ok(c) => c,
                    Err(_) => return fail(err, name, &format!("numeric argument required: {a}"), 2),
                },
            };
            sh.exit_requested = Some(code);
            Ok(code)
        }
        _ => Err(format!("not a builtin: {name}")),
    };
    match result {
        Ok(code) => code,
        Err(msg) => fail(err, name, &msg, 1),
    }
}

fn fail(err: Out<'_>, name: &str, msg: &str, code: i32) -> i32 {
    let _ = writeln!(err, "\x1b[31m{name}: {msg}\x1b[0m");
    code
}

fn names_equal(a: &str, b: &str) -> bool {
    if cfg!(windows) {
        a.eq_ignore_ascii_case(b)
    } else {
        a == b
    }
}

fn split_flags<'a>(args: &'a [String], allowed: &str) -> Result<(String, Vec<&'a String>), String> {
    let mut flags = String::new();
    let mut rest = Vec::new();
    let mut only_paths = false;
    for a in args {
        if !only_paths && a == "--" {
            only_paths = true;
        } else if !only_paths && a.len() > 1 && a.starts_with('-') {
            for f in a[1..].chars() {
                if !allowed.contains(f) {
                    return Err(format!("unknown option -{f}"));
                }
                flags.push(f);
            }
        } else {
            rest.push(a);
        }
    }
    Ok((flags, rest))
}

fn resolve(sh: &Shell, p: &str) -> PathBuf {
    let path = Path::new(p);
    if path.is_absolute() {
        path.to_path_buf()
    } else {
        sh.cwd.join(path)
    }
}

fn io<T>(r: std::io::Result<T>, what: &str) -> Result<T, String> {
    r.map_err(|e| format!("{what}: {e}"))
}

fn help(out: Out<'_>) -> Result<i32, String> {
    let _ = writeln!(out, "Termora Shell built-in commands:\n");
    for (cmd, desc) in HELP {
        let _ = writeln!(out, "  {cmd:<26} {desc}");
    }
    let _ = writeln!(
        out,
        "\nOther names run programs found on PATH. `;` separates commands, `&&` runs the next one only\n\
         if the previous succeeded. Pipes, redirection and background jobs are not supported."
    );
    Ok(0)
}

fn cd(sh: &mut Shell, args: &[String]) -> Result<i32, String> {
    let target = match args.first().map(String::as_str) {
        None => PathBuf::from(sh.home().ok_or("HOME is not set")?),
        Some("-") => sh.prev_cwd.clone().ok_or("no previous directory")?,
        Some(p) => resolve(sh, p),
    };
    let canonical = io(fs::canonicalize(&target), &target.display().to_string())?;
    if !canonical.is_dir() {
        return Err(format!("{}: not a directory", target.display()));
    }
    sh.prev_cwd = Some(std::mem::replace(&mut sh.cwd, clean_path(canonical)));
    sh.env.insert("PWD".into(), sh.cwd.display().to_string());
    Ok(0)
}

/// Windows `canonicalize` returns `\\?\C:\...`; show the familiar form.
pub fn clean_path(p: PathBuf) -> PathBuf {
    let s = p.display().to_string();
    match s.strip_prefix(r"\\?\") {
        Some(rest) if !rest.starts_with("UNC\\") => PathBuf::from(rest),
        _ => p,
    }
}

fn ls(sh: &Shell, args: &[String], out: Out<'_>) -> Result<i32, String> {
    let (flags, paths) = split_flags(args, "al")?;
    let (all, long) = (flags.contains('a'), flags.contains('l'));
    let targets: Vec<String> = if paths.is_empty() { vec![".".into()] } else { paths.into_iter().cloned().collect() };
    let mut status = 0;
    for (i, t) in targets.iter().enumerate() {
        let path = resolve(sh, t);
        let meta = match fs::metadata(&path) {
            Ok(m) => m,
            Err(e) => {
                let _ = writeln!(out, "ls: {t}: {e}");
                status = 1;
                continue;
            }
        };
        if targets.len() > 1 && meta.is_dir() {
            let _ = writeln!(out, "{}{t}:", if i > 0 { "\n" } else { "" });
        }
        let mut entries: Vec<(String, fs::Metadata)> = if meta.is_dir() {
            io(fs::read_dir(&path), t)?
                .filter_map(Result::ok)
                .filter_map(|e| e.metadata().ok().map(|m| (e.file_name().to_string_lossy().into_owned(), m)))
                .filter(|(n, _)| all || !n.starts_with('.'))
                .collect()
        } else {
            vec![(t.clone(), meta)]
        };
        entries.sort_by_key(|(n, _)| n.to_lowercase());
        if long {
            for (name, m) in &entries {
                let kind = if m.is_dir() { 'd' } else if m.file_type().is_symlink() { 'l' } else { '-' };
                let modified = m.modified().ok().map(format_time).unwrap_or_default();
                let _ = writeln!(out, "{kind} {:>12}  {modified}  {name}{}", m.len(), if m.is_dir() { "/" } else { "" });
            }
        } else {
            let names: Vec<String> =
                entries.iter().map(|(n, m)| if m.is_dir() { format!("{n}/") } else { n.clone() }).collect();
            write_columns(out, &names, terminal_width(&sh.env));
        }
    }
    Ok(status)
}

fn terminal_width(env: &HashMap<String, String>) -> usize {
    crate::parser::lookup(env, "COLUMNS").and_then(|c| c.parse().ok()).unwrap_or(80)
}

fn write_columns(out: Out<'_>, names: &[String], width: usize) {
    if names.is_empty() {
        return;
    }
    let col = names.iter().map(|n| n.chars().count()).max().unwrap_or(0) + 2;
    let per_line = (width / col).max(1);
    for chunk in names.chunks(per_line) {
        let line: String = chunk.iter().map(|n| format!("{n:<col$}")).collect();
        let _ = writeln!(out, "{}", line.trim_end());
    }
}

fn cat(sh: &Shell, args: &[String], out: Out<'_>) -> Result<i32, String> {
    if args.is_empty() {
        return Err("missing file operand".into());
    }
    for a in args {
        let data = io(fs::read(resolve(sh, a)), a)?;
        let _ = out.write_all(&data);
    }
    Ok(0)
}

fn mkdir(sh: &Shell, args: &[String]) -> Result<i32, String> {
    let (flags, paths) = split_flags(args, "p")?;
    if paths.is_empty() {
        return Err("missing operand".into());
    }
    for p in paths {
        let path = resolve(sh, p);
        if flags.contains('p') {
            io(fs::create_dir_all(&path), p)?;
        } else {
            io(fs::create_dir(&path), p)?;
        }
    }
    Ok(0)
}

fn touch(sh: &Shell, args: &[String]) -> Result<i32, String> {
    if args.is_empty() {
        return Err("missing file operand".into());
    }
    for a in args {
        let f = io(fs::OpenOptions::new().create(true).append(true).open(resolve(sh, a)), a)?;
        io(f.set_modified(SystemTime::now()), a)?;
    }
    Ok(0)
}

/// Refuse to delete a filesystem root or the home directory itself.
fn protected(sh: &Shell, path: &Path) -> bool {
    let canonical = fs::canonicalize(path).map(clean_path).unwrap_or_else(|_| path.to_path_buf());
    canonical.parent().is_none() || sh.home().map(PathBuf::from).is_some_and(|h| canonical == clean_path(fs::canonicalize(&h).unwrap_or(h)))
}

fn rm(sh: &Shell, args: &[String]) -> Result<i32, String> {
    let (flags, paths) = split_flags(args, "rRf")?;
    let (recursive, force) = (flags.contains('r') || flags.contains('R'), flags.contains('f'));
    if paths.is_empty() {
        return if force { Ok(0) } else { Err("missing operand".into()) };
    }
    let mut status = 0;
    for p in paths {
        let path = resolve(sh, p);
        let meta = match fs::symlink_metadata(&path) {
            Ok(m) => m,
            Err(_) if force => continue,
            Err(e) => return Err(format!("{p}: {e}")),
        };
        if protected(sh, &path) {
            return Err(format!("{p}: refusing to remove a root or home directory"));
        }
        let r = if meta.is_dir() {
            if !recursive {
                return Err(format!("{p}: is a directory (use rm -r)"));
            }
            fs::remove_dir_all(&path)
        } else {
            fs::remove_file(&path)
        };
        if let Err(e) = r {
            if !force {
                return Err(format!("{p}: {e}"));
            }
            status = 1;
        }
    }
    Ok(status)
}

fn copy_tree(src: &Path, dst: &Path) -> std::io::Result<()> {
    fs::create_dir_all(dst)?;
    for entry in fs::read_dir(src)? {
        let entry = entry?;
        let to = dst.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_tree(&entry.path(), &to)?;
        } else {
            fs::copy(entry.path(), to)?;
        }
    }
    Ok(())
}

/// Where `src` goes: into `dest` when it is a directory, else `dest` itself.
fn destination(src: &Path, dest: &Path, many: bool) -> Result<PathBuf, String> {
    if dest.is_dir() {
        Ok(dest.join(src.file_name().ok_or_else(|| format!("{}: invalid source", src.display()))?))
    } else if many {
        Err(format!("{}: not a directory", dest.display()))
    } else {
        Ok(dest.to_path_buf())
    }
}

fn cp(sh: &Shell, args: &[String]) -> Result<i32, String> {
    let (flags, paths) = split_flags(args, "rR")?;
    if paths.len() < 2 {
        return Err("usage: cp [-r] src... dest".into());
    }
    let (srcs, dest) = paths.split_at(paths.len() - 1);
    let dest = resolve(sh, dest[0]);
    for s in srcs {
        let src = resolve(sh, s);
        let to = destination(&src, &dest, srcs.len() > 1)?;
        if src.is_dir() {
            if !(flags.contains('r') || flags.contains('R')) {
                return Err(format!("{s}: is a directory (use cp -r)"));
            }
            if to.starts_with(&src) {
                return Err(format!("{s}: cannot copy a directory into itself"));
            }
            io(copy_tree(&src, &to), s)?;
        } else {
            io(fs::copy(&src, &to), s)?;
        }
    }
    Ok(0)
}

fn mv(sh: &Shell, args: &[String]) -> Result<i32, String> {
    let (_, paths) = split_flags(args, "")?;
    if paths.len() < 2 {
        return Err("usage: mv src... dest".into());
    }
    let (srcs, dest) = paths.split_at(paths.len() - 1);
    let dest = resolve(sh, dest[0]);
    for s in srcs {
        let src = resolve(sh, s);
        let to = destination(&src, &dest, srcs.len() > 1)?;
        if fs::rename(&src, &to).is_err() {
            // e.g. across drives: copy, then delete the original only if the copy succeeded
            if src.is_dir() {
                io(copy_tree(&src, &to), s)?;
                io(fs::remove_dir_all(&src), s)?;
            } else {
                io(fs::copy(&src, &to), s)?;
                io(fs::remove_file(&src), s)?;
            }
        }
    }
    Ok(0)
}

fn echo(args: &[String], out: Out<'_>) -> Result<i32, String> {
    let (newline, words) = match args.first().map(String::as_str) {
        Some("-n") => (false, &args[1..]),
        _ => (true, args),
    };
    let _ = write!(out, "{}{}", words.join(" "), if newline { "\n" } else { "" });
    Ok(0)
}

fn env(env: &HashMap<String, String>, out: Out<'_>) -> Result<i32, String> {
    let mut keys: Vec<&String> = env.keys().collect();
    keys.sort_by_key(|k| k.to_lowercase());
    for k in keys {
        let _ = writeln!(out, "{k}={}", env[k]);
    }
    Ok(0)
}

fn valid_name(n: &str) -> bool {
    !n.is_empty() && !n.starts_with(|c: char| c.is_ascii_digit()) && n.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
}

fn export(sh: &mut Shell, args: &[String], out: Out<'_>) -> Result<i32, String> {
    if args.is_empty() {
        return env(&sh.env, out);
    }
    for a in args {
        match a.split_once('=') {
            Some((k, v)) if valid_name(k) => {
                sh.env.retain(|key, _| !names_equal(key, k));
                sh.env.insert(k.to_owned(), v.to_owned());
            }
            Some((k, _)) => return Err(format!("not a valid name: {k}")),
            None if valid_name(a) => match crate::parser::lookup(&sh.env, a) {
                Some(v) => {
                    let _ = writeln!(out, "{a}={v}");
                }
                None => return Err(format!("{a}: not set")),
            },
            None => return Err(format!("not a valid name: {a}")),
        }
    }
    Ok(0)
}

fn history(sh: &mut Shell, args: &[String], out: Out<'_>) -> Result<i32, String> {
    if args.first().map(String::as_str) == Some("-c") {
        sh.history.clear();
        return Ok(0);
    }
    for (i, line) in sh.history.entries().iter().enumerate() {
        let _ = writeln!(out, "{:>5}  {line}", i + 1);
    }
    Ok(0)
}

fn which(sh: &Shell, args: &[String], out: Out<'_>) -> Result<i32, String> {
    if args.is_empty() {
        return Err("missing name".into());
    }
    let mut status = 0;
    for a in args {
        if is_builtin(a) {
            let _ = writeln!(out, "{a}: Termora Shell built-in");
        } else if let Some(p) = find_executable(a, &sh.env, &sh.cwd) {
            let _ = writeln!(out, "{}", p.display());
        } else {
            let _ = writeln!(out, "{a}: not found");
            status = 1;
        }
    }
    Ok(status)
}

// -- time (UTC, no time-zone database) ------------------------------------------------------------
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    // Howard Hinnant's algorithm: days since 1970-01-01 -> (year, month, day)
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (yoe + era * 400 + i64::from(m <= 2), m, d)
}

pub fn format_unix(secs: i64) -> String {
    let (y, m, d) = civil_from_days(secs.div_euclid(86_400));
    let s = secs.rem_euclid(86_400);
    format!("{y:04}-{m:02}-{d:02} {:02}:{:02}:{:02} UTC", s / 3600, (s / 60) % 60, s % 60)
}

fn format_time(t: SystemTime) -> String {
    let secs = t.duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0);
    format_unix(secs)[..16].to_owned()
}

fn utc_now() -> String {
    format_unix(SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates() {
        assert_eq!(format_unix(0), "1970-01-01 00:00:00 UTC");
        assert_eq!(format_unix(951_782_400), "2000-02-29 00:00:00 UTC");
        assert_eq!(format_unix(1_798_761_599), "2026-12-31 23:59:59 UTC");
    }
}
