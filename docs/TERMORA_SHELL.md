# Termora Shell

A small built-in command shell (`termora-shell`, Rust), offered as **Termora Shell** in the new-tab
menu and the default-shell list when it is bundled (packaged builds) or built (`rust_engine/target`).
It runs in a terminal pane like any other shell, on either engine.

It is **not** a POSIX shell. It supports exactly what is listed here.

## Syntax

* words separated by spaces; `'single quotes'` are literal; `"double quotes"` expand variables and
  accept `\"` `\\` `\$`
* `\x` escapes the next character (on Windows a backslash is kept unless it precedes a space, quote,
  `$`, `;`, `&`, `|`, `<`, `>` or `\`, so `cd C:\Users` works)
* `$NAME`, `${NAME}`, `$?` (status of the last command), `~` / `~/…` at the start of a word
* `a ; b` runs both; `a && b` runs `b` only if `a` succeeded. Variables are expanded per command, so
  `export X=1 && echo $X` prints `1`
* `# comment` at a word boundary
* **Not supported** (reported as an error, never passed to another shell): pipes `|`, redirection
  `<` `>`, background `&`, command substitution, globbing, functions, scripts

Programs that are not built-ins are found on `PATH` (`PATHEXT` on Windows; the current directory is
not searched for bare names) and started directly with an argument list — no string is ever handed to
`cmd`, `sh` or an `eval`.

## Built-in commands

`help`, `clear`, `pwd`, `cd [dir|-]`, `ls [-a] [-l] [path…]`, `cat file…`, `mkdir [-p] dir…`,
`touch file…`, `rm [-r] [-f] path…` (refuses a filesystem root or the home directory), `cp [-r] src… dest`,
`mv src… dest` (copy + delete across drives), `echo [-n]`, `env`, `export NAME=value` / `export NAME`,
`unset NAME`, `history [-c]`, `whoami`, `date` (UTC; no time-zone database), `which name…`, `exit [code]`.

Exit status: builtins 0/1 (2 for usage/syntax errors), 127 command not found, 126 could not start.

## Interactive behaviour

* Prompt: `termora <cwd> ❯` (red mark after a failed command).
* Line editing and in-session recall come from the terminal's line discipline (conhost's cooked
  input on Windows: arrows, F7; the tty on Linux). There is no custom line editor yet.
* History is appended to `TERMORA_SHELL_HISTORY` (Termora sets it to `<data dir>/termora_shell_history`),
  max 1000 entries, consecutive duplicates and lines starting with a space are not saved.
* Ctrl+C is handled by the shell (it keeps running) and delivered to the running program.
  **Open issue:** in automated tests, a Ctrl+C byte written to a pseudo console did not stop `ping`
  on either engine (also with cmd.exe under the Python engine, so it predates this shell); see
  DEVELOPMENT_CHECKLIST.md. Needs a manual check in the running app.
* `termora-shell -c "line"` runs one line and exits with its status; `--version` prints the version.

## Tests

`cargo test -p termora-shell`: parser, history, every builtin on real files in a temp directory,
external commands and exit codes, the root/home guard, and the real binary driven through a PTY
(`tests/interactive.rs`). GUI: `tests/terminal_engine/test_shell_profiles.py` opens a Termora Shell pane.
