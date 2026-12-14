//! Output buffering between the PTY reader thread and the consumer, plus UTF-8 decoding.
//!
//! The buffer is bounded: when the consumer falls behind (a GUI repainting a huge `cat`), the reader
//! thread blocks, the PTY fills up and the child is paused by the OS. Memory therefore stays flat no
//! matter how much a program prints.

use std::collections::VecDeque;
use std::sync::{Condvar, Mutex};
use std::time::{Duration, Instant};

pub const DEFAULT_CAPACITY: usize = 4 * 1024 * 1024;

#[derive(Default)]
struct Inner {
    chunks: VecDeque<Vec<u8>>,
    len: usize,
    eof: bool,
    closed: bool,
}

pub struct OutputBuffer {
    inner: Mutex<Inner>,
    readable: Condvar,
    writable: Condvar,
    capacity: usize,
}

/// Result of [`OutputBuffer::pop`].
#[derive(Debug, PartialEq, Eq)]
pub enum Pop {
    Data(Vec<u8>),
    Timeout,
    Eof,
}

impl OutputBuffer {
    pub fn new(capacity: usize) -> Self {
        Self {
            inner: Mutex::new(Inner::default()),
            readable: Condvar::new(),
            writable: Condvar::new(),
            capacity: capacity.max(64 * 1024),
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Producer side. Blocks while the buffer is full; returns `false` once the buffer is closed.
    pub fn push(&self, data: &[u8]) -> bool {
        let mut g = self.lock();
        while g.len >= self.capacity && !g.closed {
            g = self.writable.wait(g).unwrap_or_else(|e| e.into_inner());
        }
        if g.closed {
            return false;
        }
        g.len += data.len();
        g.chunks.push_back(data.to_vec());
        self.readable.notify_all();
        true
    }

    pub fn set_eof(&self) {
        self.lock().eof = true;
        self.readable.notify_all();
    }

    /// Stop the producer (it returns from `push`) and wake any consumer.
    pub fn close(&self) {
        let mut g = self.lock();
        g.closed = true;
        g.eof = true;
        g.chunks.clear();
        g.len = 0;
        self.readable.notify_all();
        self.writable.notify_all();
    }

    /// Consumer side: wait up to `timeout` for output and return up to `max` bytes (whole chunks
    /// are coalesced, so a burst of small writes costs one call, not hundreds).
    pub fn pop(&self, max: usize, timeout: Duration) -> Pop {
        let deadline = Instant::now() + timeout;
        let mut g = self.lock();
        while g.chunks.is_empty() && !g.eof {
            let now = Instant::now();
            if now >= deadline {
                return Pop::Timeout;
            }
            g = self
                .readable
                .wait_timeout(g, deadline - now)
                .unwrap_or_else(|e| e.into_inner())
                .0;
        }
        if g.chunks.is_empty() {
            return Pop::Eof;
        }
        let max = max.max(1);
        let mut out = g.chunks.pop_front().unwrap_or_default();
        if out.len() > max {
            let rest = out.split_off(max);
            g.chunks.push_front(rest);
        }
        while out.len() < max {
            match g.chunks.front_mut() {
                Some(next) if out.len() + next.len() <= max => {
                    let next = g.chunks.pop_front().unwrap_or_default();
                    out.extend_from_slice(&next);
                }
                _ => break,
            }
        }
        g.len -= out.len();
        self.writable.notify_all();
        Pop::Data(out)
    }

    pub fn is_closed(&self) -> bool {
        self.lock().closed
    }

    pub fn buffered(&self) -> usize {
        self.lock().len
    }
}

/// Start-up queries ConPTY sends to its terminal, and the replies the session gives on its behalf.
///
/// * `ESC[c`  (DA1, device attributes): recent conhost builds wait for this answer before letting the
///   child finish; without it a short `cmd /c echo` takes ~3.2 s instead of ~0.2 s (measured on
///   Windows 11 build 26300). The reply is `ESC[?6c`, the same one Termora's pyte screen gives.
/// * `ESC[6n` (DSR, cursor position): sent because portable-pty sets `PSEUDOCONSOLE_INHERIT_CURSOR`.
///   A fresh console's cursor is at row 1, column 1.
pub const HANDSHAKE_REPLIES: [(&[u8], &[u8]); 2] = [(b"\x1b[c", b"\x1b[?6c"), (b"\x1b[6n", b"\x1b[1;1R")];
/// The handshake is only looked for at the very start of the output.
const HANDSHAKE_WINDOW: usize = 16 * 1024;

/// ConPTY start-up handshake: answers each query in [`HANDSHAKE_REPLIES`] once and removes it from the
/// output, so the screen layer never sees it and can never answer twice. Queries that come later
/// (from programs such as vim) pass through to the screen untouched.
#[derive(Default)]
pub struct ConptyHandshake {
    seen: usize,
    answered: [bool; HANDSHAKE_REPLIES.len()],
}

impl ConptyHandshake {
    /// Returns the chunk without the start-up queries, and the replies to write (in order).
    pub fn filter(&mut self, chunk: &[u8]) -> (Vec<u8>, Vec<&'static [u8]>) {
        if self.done() {
            return (chunk.to_vec(), Vec::new());
        }
        self.seen += chunk.len();
        let mut out = chunk.to_vec();
        let mut replies = Vec::new();
        for (i, (query, reply)) in HANDSHAKE_REPLIES.iter().enumerate() {
            if self.answered[i] {
                continue;
            }
            if let Some(pos) = out.windows(query.len()).position(|w| w == *query) {
                out.drain(pos..pos + query.len());
                self.answered[i] = true;
                replies.push(*reply);
            }
        }
        (out, replies)
    }

    pub fn done(&self) -> bool {
        self.answered.iter().all(|a| *a) || self.seen >= HANDSHAKE_WINDOW
    }
}

/// True when `chunk` contains printable text outside escape sequences (CSI, OSC, two-byte ESC).
pub fn has_text(chunk: &[u8]) -> bool {
    let mut i = 0;
    while i < chunk.len() {
        match chunk[i] {
            0x1b => {
                i += 1;
                match chunk.get(i) {
                    Some(b'[') => {
                        i += 1;
                        while i < chunk.len() && !(0x40..=0x7e).contains(&chunk[i]) {
                            i += 1;
                        }
                    }
                    Some(b']') => {
                        while i < chunk.len() && chunk[i] != 0x07 && !(chunk[i] == b'\\' && chunk[i - 1] == 0x1b) {
                            i += 1;
                        }
                    }
                    _ => {}
                }
                i += 1;
            }
            b if b > 0x20 && b != 0x7f => return true,
            _ => i += 1,
        }
    }
    false
}

/// Incremental UTF-8 decoder: invalid bytes become U+FFFD, but a code point split across two
/// reads is kept until the rest arrives instead of being mangled.
#[derive(Default)]
pub struct Utf8Stream {
    pending: Vec<u8>,
}

impl Utf8Stream {
    pub fn decode(&mut self, data: &[u8]) -> String {
        let mut buf = std::mem::take(&mut self.pending);
        buf.extend_from_slice(data);
        let mut out = String::with_capacity(buf.len());
        let mut rest: &[u8] = &buf;
        loop {
            match std::str::from_utf8(rest) {
                Ok(s) => {
                    out.push_str(s);
                    break;
                }
                Err(e) => {
                    let (good, bad) = rest.split_at(e.valid_up_to());
                    // SAFETY-free: `good` was validated by from_utf8 above.
                    out.push_str(std::str::from_utf8(good).unwrap_or_default());
                    match e.error_len() {
                        Some(n) => {
                            out.push('\u{FFFD}');
                            rest = &bad[n..];
                        }
                        None => {
                            self.pending = bad.to_vec(); // incomplete sequence at the end
                            break;
                        }
                    }
                }
            }
        }
        out
    }

    /// Bytes left over at EOF are invalid by definition.
    pub fn finish(&mut self) -> String {
        if self.pending.is_empty() {
            String::new()
        } else {
            self.pending.clear();
            "\u{FFFD}".to_owned()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn utf8_split_across_reads() {
        let mut d = Utf8Stream::default();
        let bytes = "héllo 世界 🎉".as_bytes();
        let mut out = String::new();
        for b in bytes {
            out.push_str(&d.decode(std::slice::from_ref(b)));
        }
        assert_eq!(out, "héllo 世界 🎉");
        assert_eq!(d.finish(), "");
    }

    #[test]
    fn utf8_invalid_bytes_replaced() {
        let mut d = Utf8Stream::default();
        assert_eq!(d.decode(b"a\xffb"), "a\u{FFFD}b");
        assert_eq!(d.decode(b"\xe4\xb8"), "");
        assert_eq!(d.finish(), "\u{FFFD}");
    }

    #[test]
    fn handshake_answers_first_queries_only() {
        let mut h = ConptyHandshake::default();
        assert_eq!(h.filter(b"\x1b[?25l"), (b"\x1b[?25l".to_vec(), vec![]));
        let (out, replies) = h.filter(b"\x1b[1t\x1b[6n\x1b[c\x1b[?1004h");
        assert_eq!(out, b"\x1b[1t\x1b[?1004h".to_vec());
        assert_eq!(replies, vec![&b"\x1b[?6c"[..], &b"\x1b[1;1R"[..]]);
        assert!(h.done());
        // A program's own queries later on are passed through untouched.
        assert_eq!(h.filter(b"\x1b[6n\x1b[c"), (b"\x1b[6n\x1b[c".to_vec(), vec![]));
    }

    #[test]
    fn text_detection_ignores_escape_sequences() {
        assert!(!has_text(b"\x1b[1t\x1b[?1004h\x1b[?9001h\x1b[?7l\r\n "));
        assert!(!has_text(b"\x1b]0;C:\\cmd.exe\x07\x1b]0;t\x1b\\"));
        assert!(has_text(b"\x1b[?25lMicrosoft Windows"));
        assert!(has_text("\x1b[0m世界".as_bytes()));
    }

    #[test]
    fn handshake_window_expires() {
        let mut h = ConptyHandshake::default();
        h.filter(&vec![b'x'; HANDSHAKE_WINDOW]);
        assert!(h.done());
        assert_eq!(h.filter(b"\x1b[6n"), (b"\x1b[6n".to_vec(), vec![]));
    }

    #[test]
    fn buffer_coalesces_and_respects_max() {
        let b = OutputBuffer::new(1 << 20);
        for _ in 0..10 {
            assert!(b.push(b"abc"));
        }
        assert_eq!(b.pop(7, Duration::ZERO), Pop::Data(b"abcabc".to_vec()));
        assert_eq!(b.buffered(), 24);
        b.set_eof();
        let mut total = 6;
        while let Pop::Data(d) = b.pop(1000, Duration::ZERO) {
            total += d.len();
        }
        assert_eq!(total, 30);
        assert_eq!(b.pop(10, Duration::ZERO), Pop::Eof);
    }

    #[test]
    fn buffer_splits_large_chunk() {
        let b = OutputBuffer::new(1 << 20);
        b.push(&[1u8; 100]);
        assert_eq!(b.pop(40, Duration::ZERO), Pop::Data(vec![1u8; 40]));
        assert_eq!(b.pop(100, Duration::ZERO), Pop::Data(vec![1u8; 60]));
        assert_eq!(b.pop(100, Duration::from_millis(10)), Pop::Timeout);
    }

    #[test]
    fn full_buffer_blocks_producer_until_drained() {
        use std::sync::Arc;
        let b = Arc::new(OutputBuffer::new(64 * 1024));
        let p = Arc::clone(&b);
        let t = std::thread::spawn(move || {
            for _ in 0..64 {
                p.push(&[0u8; 4096]);
            }
            p.set_eof();
        });
        std::thread::sleep(Duration::from_millis(50));
        assert!(b.buffered() <= 64 * 1024 + 4096, "producer must block at capacity");
        let mut total = 0;
        loop {
            match b.pop(1 << 20, Duration::from_secs(5)) {
                Pop::Data(d) => total += d.len(),
                Pop::Eof => break,
                Pop::Timeout => panic!("stalled"),
            }
        }
        t.join().unwrap();
        assert_eq!(total, 64 * 4096);
    }

    #[test]
    fn close_releases_blocked_producer() {
        use std::sync::Arc;
        let b = Arc::new(OutputBuffer::new(64 * 1024));
        let p = Arc::clone(&b);
        let t = std::thread::spawn(move || {
            let mut ok = true;
            while ok {
                ok = p.push(&[0u8; 4096]);
            }
        });
        std::thread::sleep(Duration::from_millis(30));
        b.close();
        t.join().unwrap();
        assert_eq!(b.pop(10, Duration::ZERO), Pop::Eof);
    }
}
