//! Command-line parsing: words, quoting, variable expansion and `;` / `&&` lists.
//!
//! Supported syntax (deliberately small, see docs/TERMORA_SHELL.md):
//!
//! * words separated by whitespace
//! * `'single quotes'` (literal), `"double quotes"` (with `$VAR` expansion and `\"` `\\` `\$` escapes)
//! * `\x` outside quotes escapes the next character (on Windows a backslash before anything other
//!   than a space, quote, `$`, `;`, `&` or another backslash is kept, so `C:\Users` works)
//! * `$NAME`, `${NAME}`, `$?` (last exit status), `~` / `~/...` at the start of a word
//! * `a ; b` runs both, `a && b` runs `b` only when `a` succeeded
//!
//! Not supported (reported as an error, never passed to another shell): pipes `|`, redirection
//! `<` `>`, background `&`, command substitution and globbing.

use std::collections::HashMap;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Joiner {
    /// `;` or end of line: always run the next command.
    Always,
    /// `&&`: run the next command only if this one succeeded.
    IfOk,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Command {
    pub argv: Vec<String>,
    pub then: Joiner,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParseError(pub String);

impl std::fmt::Display for ParseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

/// What `$NAME` and `~` expand to.
pub struct Vars<'a> {
    pub env: &'a HashMap<String, String>,
    pub last_status: i32,
    pub home: Option<&'a str>,
}

fn escapable(c: char) -> bool {
    if cfg!(windows) {
        matches!(c, ' ' | '\t' | '"' | '\'' | '\\' | '$' | ';' | '&' | '|' | '<' | '>')
    } else {
        true
    }
}

fn read_name(chars: &mut std::iter::Peekable<std::str::Chars<'_>>) -> Result<String, ParseError> {
    if chars.peek() == Some(&'{') {
        chars.next();
        let mut name = String::new();
        for c in chars.by_ref() {
            if c == '}' {
                return Ok(name);
            }
            name.push(c);
        }
        return Err(ParseError("unterminated ${".into()));
    }
    let mut name = String::new();
    while let Some(&c) = chars.peek() {
        if c.is_ascii_alphanumeric() || c == '_' {
            name.push(c);
            chars.next();
        } else {
            break;
        }
    }
    Ok(name)
}

fn expand_var(chars: &mut std::iter::Peekable<std::str::Chars<'_>>, vars: &Vars<'_>, out: &mut String) -> Result<(), ParseError> {
    if chars.peek() == Some(&'?') {
        chars.next();
        out.push_str(&vars.last_status.to_string());
        return Ok(());
    }
    let name = read_name(chars)?;
    if name.is_empty() {
        out.push('$');
    } else if let Some(v) = lookup(vars.env, &name) {
        out.push_str(v);
    }
    Ok(())
}

/// Environment lookup; case-insensitive on Windows like the OS itself.
pub fn lookup<'a>(env: &'a HashMap<String, String>, name: &str) -> Option<&'a String> {
    env.get(name).or_else(|| {
        if cfg!(windows) {
            env.iter().find(|(k, _)| k.eq_ignore_ascii_case(name)).map(|(_, v)| v)
        } else {
            None
        }
    })
}

/// Split a line into command segments at `;` / `&&` (outside quotes), *without* expanding anything,
/// so each command can be expanded when it runs (`export X=1 && echo $X` prints 1, as in sh).
/// The whole line is validated first, so a syntax error anywhere runs nothing.
pub fn split(line: &str, vars: &Vars<'_>) -> Result<Vec<(String, Joiner)>, ParseError> {
    parse(line, vars)?;
    let mut parts = Vec::new();
    let mut cur = String::new();
    let mut chars = line.chars().peekable();
    let (mut single, mut double) = (false, false);
    while let Some(c) = chars.next() {
        match c {
            '\'' if !double => single = !single,
            '"' if !single => double = !double,
            '\\' if !single => {
                cur.push(c);
                if let Some(n) = chars.next() {
                    cur.push(n);
                }
                continue;
            }
            // a comment starts at a word boundary, as in `parse`
            '#' if !single && !double && (cur.is_empty() || cur.ends_with([' ', '\t'])) => break,
            ';' if !single && !double => {
                parts.push((std::mem::take(&mut cur), Joiner::Always));
                continue;
            }
            '&' if !single && !double && chars.peek() == Some(&'&') => {
                chars.next();
                parts.push((std::mem::take(&mut cur), Joiner::IfOk));
                continue;
            }
            _ => {}
        }
        cur.push(c);
    }
    parts.push((cur, Joiner::Always));
    Ok(parts.into_iter().filter(|(s, _)| !s.trim().is_empty()).collect())
}

/// Parse one input line into a list of commands.
pub fn parse(line: &str, vars: &Vars<'_>) -> Result<Vec<Command>, ParseError> {
    let mut commands = Vec::new();
    let mut argv: Vec<String> = Vec::new();
    let mut word = String::new();
    let mut in_word = false;
    let mut chars = line.chars().peekable();

    fn finish_word(word: &mut String, in_word: &mut bool, argv: &mut Vec<String>) {
        if *in_word {
            argv.push(std::mem::take(word));
            *in_word = false;
        }
    }

    while let Some(c) = chars.next() {
        match c {
            ' ' | '\t' | '\r' | '\n' => finish_word(&mut word, &mut in_word, &mut argv),
            '#' if !in_word => break, // comment
            '\'' => {
                in_word = true;
                loop {
                    match chars.next() {
                        Some('\'') => break,
                        Some(ch) => word.push(ch),
                        None => return Err(ParseError("unterminated single quote".into())),
                    }
                }
            }
            '"' => {
                in_word = true;
                loop {
                    match chars.next() {
                        Some('"') => break,
                        Some('\\') => match chars.peek() {
                            Some(&n @ ('"' | '\\' | '$')) => {
                                word.push(n);
                                chars.next();
                            }
                            _ => word.push('\\'),
                        },
                        Some('$') => expand_var(&mut chars, vars, &mut word)?,
                        Some(ch) => word.push(ch),
                        None => return Err(ParseError("unterminated double quote".into())),
                    }
                }
            }
            '\\' => {
                in_word = true;
                match chars.peek() {
                    Some(&n) if escapable(n) => {
                        word.push(n);
                        chars.next();
                    }
                    _ => word.push('\\'),
                }
            }
            '$' => {
                in_word = true;
                expand_var(&mut chars, vars, &mut word)?;
            }
            '~' if !in_word && matches!(chars.peek(), None | Some('/') | Some('\\') | Some(' ')) => {
                in_word = true;
                word.push_str(vars.home.unwrap_or("~"));
            }
            ';' => {
                finish_word(&mut word, &mut in_word, &mut argv);
                if !argv.is_empty() {
                    commands.push(Command { argv: std::mem::take(&mut argv), then: Joiner::Always });
                }
            }
            '&' if chars.peek() == Some(&'&') => {
                chars.next();
                finish_word(&mut word, &mut in_word, &mut argv);
                if argv.is_empty() {
                    return Err(ParseError("syntax error near `&&`".into()));
                }
                commands.push(Command { argv: std::mem::take(&mut argv), then: Joiner::IfOk });
            }
            '|' | '<' | '>' | '&' | '`' => {
                return Err(ParseError(format!(
                    "`{c}` is not supported by Termora Shell (no pipes, redirection or background jobs); \
                     quote it to use it literally"
                )))
            }
            _ => {
                in_word = true;
                word.push(c);
            }
        }
    }
    finish_word(&mut word, &mut in_word, &mut argv);
    if !argv.is_empty() {
        commands.push(Command { argv, then: Joiner::Always });
    } else if commands.last().is_some_and(|c| c.then == Joiner::IfOk) {
        return Err(ParseError("syntax error: `&&` at end of line".into()));
    }
    Ok(commands)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn p(line: &str) -> Result<Vec<Vec<String>>, ParseError> {
        let mut env = HashMap::new();
        env.insert("NAME".to_string(), "World".to_string());
        env.insert("EMPTY".to_string(), String::new());
        let vars = Vars { env: &env, last_status: 3, home: Some("/home/u") };
        parse(line, &vars).map(|cs| cs.into_iter().map(|c| c.argv).collect())
    }

    fn w(v: &[&str]) -> Vec<String> {
        v.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn words_and_quotes() {
        assert_eq!(p("echo  a   b").unwrap(), vec![w(&["echo", "a", "b"])]);
        assert_eq!(p("echo 'a  b' \"c d\"").unwrap(), vec![w(&["echo", "a  b", "c d"])]);
        assert_eq!(p("echo '' \"\"").unwrap(), vec![w(&["echo", "", ""])]);
        assert_eq!(p("echo a'b'\"c\"").unwrap(), vec![w(&["echo", "abc"])]);
    }

    #[test]
    fn variables() {
        assert_eq!(p("echo $NAME ${NAME}! \"hi $NAME\" '$NAME'").unwrap(),
                   vec![w(&["echo", "World", "World!", "hi World", "$NAME"])]);
        assert_eq!(p("echo $? $MISSING. $").unwrap(), vec![w(&["echo", "3", ".", "$"])]);
        assert_eq!(p("echo \"$EMPTY\"").unwrap(), vec![w(&["echo", ""])]);
    }

    #[test]
    fn home() {
        assert_eq!(p("cd ~ ; ls ~/x a~").unwrap(), vec![w(&["cd", "/home/u"]), w(&["ls", "/home/u/x", "a~"])]);
    }

    #[test]
    fn lists() {
        let mut env = HashMap::new();
        env.insert("A".into(), "1".into());
        let vars = Vars { env: &env, last_status: 0, home: None };
        let cs = parse("a ; b && c;", &vars).unwrap();
        assert_eq!(cs.iter().map(|c| c.then.clone()).collect::<Vec<_>>(),
                   vec![Joiner::Always, Joiner::IfOk, Joiner::Always]);
        assert!(parse("a &&", &vars).is_err());
        assert!(parse("&& a", &vars).is_err());
    }

    #[test]
    fn unsupported_operators_are_errors() {
        for line in ["ls | more", "echo x > f", "cat < f", "sleep 1 &", "echo `id`"] {
            assert!(p(line).is_err(), "{line}");
        }
        assert_eq!(p("echo 'a|b>c'").unwrap(), vec![w(&["echo", "a|b>c"])]);
    }

    #[test]
    fn errors_and_comments() {
        assert!(p("echo 'x").is_err());
        assert!(p("echo \"x").is_err());
        assert!(p("echo ${X").is_err());
        assert_eq!(p("echo a # comment").unwrap(), vec![w(&["echo", "a"])]);
        assert_eq!(p("   ").unwrap(), Vec::<Vec<String>>::new());
    }

    #[test]
    fn backslashes() {
        assert_eq!(p("echo a\\ b").unwrap(), vec![w(&["echo", "a b"])]);
        if cfg!(windows) {
            assert_eq!(p("cd C:\\Users\\me").unwrap(), vec![w(&["cd", "C:\\Users\\me"])]);
        }
    }
}
