//! Command history, kept in memory and appended to a file (one command per line).

use std::fs::OpenOptions;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;

pub const MAX_ENTRIES: usize = 1000;

pub struct History {
    entries: Vec<String>,
    file: Option<PathBuf>,
}

impl History {
    /// `file`: where history persists (None = memory only). Unreadable files are ignored.
    pub fn new(file: Option<PathBuf>) -> Self {
        let mut entries = Vec::new();
        if let Some(path) = &file {
            if let Ok(f) = std::fs::File::open(path) {
                entries = BufReader::new(f).lines().map_while(Result::ok).filter(|l| !l.trim().is_empty()).collect();
            }
        }
        let skip = entries.len().saturating_sub(MAX_ENTRIES);
        entries.drain(..skip);
        Self { entries, file }
    }

    pub fn add(&mut self, line: &str) {
        let line = line.trim();
        if line.is_empty() || line.starts_with(' ') || self.entries.last().is_some_and(|l| l == line) {
            return;
        }
        self.entries.push(line.to_owned());
        if self.entries.len() > MAX_ENTRIES {
            self.entries.remove(0);
        }
        if let Some(path) = &self.file {
            if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(path) {
                let _ = writeln!(f, "{line}");
            }
        }
    }

    pub fn entries(&self) -> &[String] {
        &self.entries
    }

    pub fn clear(&mut self) {
        self.entries.clear();
        if let Some(path) = &self.file {
            let _ = std::fs::write(path, "");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn persists_and_dedups() {
        let dir = std::env::temp_dir().join(format!("tsh-hist-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("h");
        let mut h = History::new(Some(file.clone()));
        h.add("ls");
        h.add("ls");
        h.add("  ");
        h.add("pwd");
        assert_eq!(h.entries(), ["ls", "pwd"]);
        let again = History::new(Some(file.clone()));
        assert_eq!(again.entries(), ["ls", "pwd"]);
        h.clear();
        assert!(History::new(Some(file)).entries().is_empty());
        let _ = std::fs::remove_dir_all(dir);
    }
}
