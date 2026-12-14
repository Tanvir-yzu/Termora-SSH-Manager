//! Headless VT emulator built on `alacritty_terminal`.
//!
//! It parses everything a real terminal must (CSI/OSC/DCS, SGR 16/256/true colour, cursor movement,
//! scroll regions, alternate screen, wide characters, bracketed paste, mouse reporting modes) and
//! exposes the resulting screen as text and styled runs. Colours use pyte's naming
//! (`"default"`, `"red"`, `"brightbrown"`, hex `"rrggbb"`) so Termora's existing renderer and colour
//! schemes can draw either emulator's output.

use std::sync::{Arc, Mutex};

use alacritty_terminal::event::{Event, EventListener};
use alacritty_terminal::grid::Dimensions;
use alacritty_terminal::index::{Column, Line};
use alacritty_terminal::term::cell::{Cell, Flags};
use alacritty_terminal::term::{Config, TermMode};
use alacritty_terminal::vte::ansi::{Color, NamedColor, Processor, StdSyncHandler};
use alacritty_terminal::Term;

/// Side effects of feeding output into the emulator.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EmulatorEvent {
    /// Bytes the terminal must send back to the program (device status / attribute reports).
    Reply(String),
    Title(String),
    ResetTitle,
    Bell,
}

#[derive(Clone, Default)]
struct Listener(Arc<Mutex<Vec<EmulatorEvent>>>);

impl EventListener for Listener {
    fn send_event(&self, event: Event) {
        let ev = match event {
            Event::PtyWrite(s) => EmulatorEvent::Reply(s),
            Event::Title(t) => EmulatorEvent::Title(t),
            Event::ResetTitle => EmulatorEvent::ResetTitle,
            Event::Bell => EmulatorEvent::Bell,
            _ => return, // clipboard, colour queries, ... are not forwarded (no OSC 52 clipboard access)
        };
        self.0.lock().unwrap_or_else(|e| e.into_inner()).push(ev);
    }
}

#[derive(Clone, Copy)]
struct Size {
    cols: usize,
    lines: usize,
}

impl Dimensions for Size {
    fn total_lines(&self) -> usize {
        self.lines
    }
    fn screen_lines(&self) -> usize {
        self.lines
    }
    fn columns(&self) -> usize {
        self.cols
    }
}

/// A run of cells on one line sharing the same attributes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CellRun {
    pub col: usize,
    /// Number of terminal columns covered (a wide character covers two).
    pub width: usize,
    pub text: String,
    pub fg: String,
    pub bg: String,
    pub bold: bool,
    pub italic: bool,
    pub underline: bool,
    pub reverse: bool,
    pub strikethrough: bool,
    pub dim: bool,
}

pub struct Emulator {
    term: Term<Listener>,
    parser: Processor<StdSyncHandler>,
    events: Listener,
}

const NAMES: [&str; 8] = ["black", "red", "green", "brown", "blue", "magenta", "cyan", "white"];

fn indexed_hex(i: u8) -> String {
    let i = i as u32;
    let (r, g, b) = if i < 232 {
        let c = i - 16;
        let level = |v: u32| if v == 0 { 0 } else { 55 + v * 40 };
        (level(c / 36), level((c / 6) % 6), level(c % 6))
    } else {
        let v = 8 + (i - 232) * 10;
        (v, v, v)
    };
    format!("{r:02x}{g:02x}{b:02x}")
}

fn color_name(c: Color) -> String {
    match c {
        Color::Spec(rgb) => format!("{:02x}{:02x}{:02x}", rgb.r, rgb.g, rgb.b),
        Color::Indexed(i) if i < 8 => NAMES[i as usize].to_owned(),
        Color::Indexed(i) if i < 16 => format!("bright{}", NAMES[(i - 8) as usize]),
        Color::Indexed(i) => indexed_hex(i),
        Color::Named(n) => {
            let i = n as usize;
            if i < 8 {
                NAMES[i].to_owned()
            } else if i < 16 {
                format!("bright{}", NAMES[i - 8])
            } else {
                match n {
                    NamedColor::DimBlack => "black".into(),
                    NamedColor::DimRed => "red".into(),
                    NamedColor::DimGreen => "green".into(),
                    NamedColor::DimYellow => "brown".into(),
                    NamedColor::DimBlue => "blue".into(),
                    NamedColor::DimMagenta => "magenta".into(),
                    NamedColor::DimCyan => "cyan".into(),
                    NamedColor::DimWhite => "white".into(),
                    _ => "default".into(), // Foreground / Background / Cursor / BrightForeground ...
                }
            }
        }
    }
}

fn is_spacer(cell: &Cell) -> bool {
    cell.flags
        .intersects(Flags::WIDE_CHAR_SPACER | Flags::LEADING_WIDE_CHAR_SPACER)
}

fn cell_text(cell: &Cell, out: &mut String) {
    out.push(if cell.flags.contains(Flags::HIDDEN) { ' ' } else { cell.c });
    if let Some(extra) = cell.zerowidth() {
        out.extend(extra.iter());
    }
}

impl Emulator {
    pub fn new(cols: u16, rows: u16, scrollback: usize) -> Self {
        let events = Listener::default();
        let config = Config {
            scrolling_history: scrollback,
            ..Config::default()
        };
        let size = Size {
            cols: cols.max(2) as usize,
            lines: rows.max(1) as usize,
        };
        Self {
            term: Term::new(config, &size, events.clone()),
            parser: Processor::new(),
            events,
        }
    }

    /// Parse program output. Returns the events it produced (replies must be written to the PTY).
    pub fn feed(&mut self, bytes: &[u8]) -> Vec<EmulatorEvent> {
        self.parser.advance(&mut self.term, bytes);
        std::mem::take(&mut *self.events.0.lock().unwrap_or_else(|e| e.into_inner()))
    }

    pub fn resize(&mut self, cols: u16, rows: u16) {
        self.term.resize(Size {
            cols: cols.max(2) as usize,
            lines: rows.max(1) as usize,
        });
    }

    pub fn columns(&self) -> usize {
        self.term.grid().columns()
    }

    pub fn rows(&self) -> usize {
        self.term.grid().screen_lines()
    }

    pub fn history_size(&self) -> usize {
        self.term.grid().history_size()
    }

    /// Cursor position as (column, row) on the visible screen.
    pub fn cursor(&self) -> (usize, usize) {
        let p = self.term.grid().cursor.point;
        (p.column.0, p.line.0.max(0) as usize)
    }

    fn mode(&self) -> TermMode {
        *self.term.mode()
    }

    pub fn cursor_visible(&self) -> bool {
        self.mode().contains(TermMode::SHOW_CURSOR)
    }
    pub fn alt_screen(&self) -> bool {
        self.mode().contains(TermMode::ALT_SCREEN)
    }
    pub fn app_cursor(&self) -> bool {
        self.mode().contains(TermMode::APP_CURSOR)
    }
    pub fn bracketed_paste(&self) -> bool {
        self.mode().contains(TermMode::BRACKETED_PASTE)
    }
    /// Mouse reporting requested by the program (any of click / drag / motion).
    pub fn mouse_reporting(&self) -> bool {
        self.mode().intersects(TermMode::MOUSE_MODE)
    }
    pub fn sgr_mouse(&self) -> bool {
        self.mode().contains(TermMode::SGR_MOUSE)
    }

    /// `line` ranges from `-history_size()` (oldest scrollback) to `rows() - 1`.
    fn checked(&self, line: i32) -> Option<Line> {
        let g = self.term.grid();
        (line >= -(g.history_size() as i32) && line < g.screen_lines() as i32).then_some(Line(line))
    }

    pub fn line_text(&self, line: i32) -> String {
        let Some(l) = self.checked(line) else {
            return String::new();
        };
        let row = &self.term.grid()[l];
        let mut s = String::with_capacity(self.columns());
        for x in 0..self.columns() {
            let cell = &row[Column(x)];
            if !is_spacer(cell) {
                cell_text(cell, &mut s);
            }
        }
        s.truncate(s.trim_end().len());
        s
    }

    /// Visible screen as text, one line per row (trailing blanks removed).
    pub fn screen_text(&self) -> String {
        (0..self.rows() as i32)
            .map(|y| self.line_text(y))
            .collect::<Vec<_>>()
            .join("\n")
    }

    /// One entry per column, pyte-style: a wide character's second column has empty text.
    /// `flags` bits: 1 bold, 2 italic, 4 underline, 8 reverse, 16 strikethrough, 32 dim.
    pub fn line_cells(&self, line: i32) -> Vec<(String, String, String, u8)> {
        let Some(l) = self.checked(line) else {
            return Vec::new();
        };
        let row = &self.term.grid()[l];
        (0..self.columns())
            .map(|x| {
                let cell = &row[Column(x)];
                if is_spacer(cell) {
                    return (String::new(), "default".into(), "default".into(), 0);
                }
                let f = cell.flags;
                let mut bits = 0u8;
                for (flag, bit) in [
                    (Flags::BOLD, 1),
                    (Flags::ITALIC, 2),
                    (Flags::ALL_UNDERLINES, 4),
                    (Flags::INVERSE, 8),
                    (Flags::STRIKEOUT, 16),
                    (Flags::DIM, 32),
                ] {
                    if f.intersects(flag) {
                        bits |= bit;
                    }
                }
                let mut text = String::new();
                cell_text(cell, &mut text);
                (text, color_name(cell.fg), color_name(cell.bg), bits)
            })
            .collect()
    }

    pub fn line_runs(&self, line: i32) -> Vec<CellRun> {
        let Some(l) = self.checked(line) else {
            return Vec::new();
        };
        let row = &self.term.grid()[l];
        let mut runs: Vec<CellRun> = Vec::new();
        for x in 0..self.columns() {
            let cell = &row[Column(x)];
            if is_spacer(cell) {
                if let Some(last) = runs.last_mut() {
                    last.width += 1;
                }
                continue;
            }
            let f = cell.flags;
            let (fg, bg) = (color_name(cell.fg), color_name(cell.bg));
            let attrs = (
                f.contains(Flags::BOLD),
                f.contains(Flags::ITALIC),
                f.intersects(Flags::ALL_UNDERLINES),
                f.contains(Flags::INVERSE),
                f.contains(Flags::STRIKEOUT),
                f.contains(Flags::DIM),
            );
            let wide = f.contains(Flags::WIDE_CHAR);
            let same = runs.last().is_some_and(|r| {
                r.fg == fg
                    && r.bg == bg
                    && (r.bold, r.italic, r.underline, r.reverse, r.strikethrough, r.dim) == attrs
            });
            if !same {
                runs.push(CellRun {
                    col: x,
                    width: 0,
                    text: String::new(),
                    fg,
                    bg,
                    bold: attrs.0,
                    italic: attrs.1,
                    underline: attrs.2,
                    reverse: attrs.3,
                    strikethrough: attrs.4,
                    dim: attrs.5,
                });
            }
            let run = runs.last_mut().expect("run pushed above");
            cell_text(cell, &mut run.text);
            run.width += 1;
            let _ = wide; // the spacer that follows a wide char adds its second column
        }
        runs
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plain_text_and_cursor() {
        let mut e = Emulator::new(20, 4, 100);
        e.feed(b"hello\r\nworld");
        assert_eq!(e.line_text(0), "hello");
        assert_eq!(e.line_text(1), "world");
        assert_eq!(e.cursor(), (5, 1));
    }

    #[test]
    fn colors_16_256_truecolor() {
        let mut e = Emulator::new(40, 2, 10);
        e.feed(b"\x1b[31mR\x1b[0m\x1b[93mY\x1b[38;5;196mX\x1b[38;2;1;2;3mT\x1b[48;5;244mG\x1b[0m");
        let runs = e.line_runs(0);
        let fg: Vec<&str> = runs.iter().map(|r| r.fg.as_str()).collect();
        assert_eq!(&fg[..4], &["red", "brightbrown", "ff0000", "010203"]);
        assert_eq!(runs[4].bg, "808080");
    }

    #[test]
    fn scrollback_and_clear() {
        let mut e = Emulator::new(10, 3, 100);
        for i in 0..10 {
            e.feed(format!("line{i}\r\n").as_bytes());
        }
        assert_eq!(e.history_size(), 8);
        assert_eq!(e.line_text(-8), "line0");
        e.feed(b"\x1b[2J\x1b[H");
        assert_eq!(e.screen_text().trim(), "");
    }

    #[test]
    fn alternate_screen_restores_main() {
        let mut e = Emulator::new(10, 3, 100);
        e.feed(b"main");
        e.feed(b"\x1b[?1049h\x1b[HALT"); // 1049 saves the cursor but does not home it
        assert!(e.alt_screen());
        assert_eq!(e.line_text(0), "ALT");
        e.feed(b"\x1b[?1049l");
        assert!(!e.alt_screen());
        assert_eq!(e.line_text(0), "main");
    }

    #[test]
    fn wide_and_combining_characters() {
        let mut e = Emulator::new(10, 2, 10);
        e.feed("世界e\u{301}".as_bytes());
        assert_eq!(e.line_text(0), "世界e\u{301}");
        assert_eq!(e.cursor(), (5, 0));
        let runs = e.line_runs(0);
        assert_eq!(runs[0].width, 10);
        let cells = e.line_cells(0);
        assert_eq!(cells.len(), 10);
        assert_eq!((cells[0].0.as_str(), cells[1].0.as_str(), cells[2].0.as_str()), ("世", "", "界"));
        assert_eq!(cells[4].0, "e\u{301}");
    }

    #[test]
    fn cell_flags() {
        let mut e = Emulator::new(10, 2, 10);
        e.feed(b"\x1b[1;3;4;7;9mX\x1b[0mY");
        let cells = e.line_cells(0);
        assert_eq!(cells[0].3, 1 | 2 | 4 | 8 | 16);
        assert_eq!((cells[1].0.as_str(), cells[1].3), ("Y", 0));
    }

    #[test]
    fn device_status_report_reply() {
        let mut e = Emulator::new(10, 5, 10);
        let ev = e.feed(b"ab\x1b[6n");
        assert_eq!(ev, vec![EmulatorEvent::Reply("\x1b[1;3R".into())]);
    }

    #[test]
    fn modes_title_bell() {
        let mut e = Emulator::new(10, 2, 10);
        let ev = e.feed(b"\x1b]0;my title\x07\x07\x1b[?1h\x1b[?2004h\x1b[?1000h\x1b[?1006h");
        assert!(ev.contains(&EmulatorEvent::Title("my title".into())));
        assert!(ev.contains(&EmulatorEvent::Bell));
        assert!(e.app_cursor() && e.bracketed_paste() && e.mouse_reporting() && e.sgr_mouse());
    }

    #[test]
    fn resize_keeps_content() {
        let mut e = Emulator::new(20, 5, 100);
        e.feed(b"abc\r\ndef");
        e.resize(10, 3);
        assert_eq!((e.columns(), e.rows()), (10, 3));
        assert!(e.screen_text().contains("def"));
    }
}
