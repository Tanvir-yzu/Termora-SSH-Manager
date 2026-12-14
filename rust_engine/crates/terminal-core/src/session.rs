//! One interactive PTY session.
//!
//! Threads per session (fixed, never more):
//!
//! * **reader** – blocking reads from the PTY into the bounded [`OutputBuffer`]
//! * **writer** – drains an input channel into the PTY, so `write()` never blocks the caller even
//!   when the child stops reading (a huge paste into a busy program)
//! * **waiter** – waits for the child, records its exit status and then closes the pseudo console
//!   so the reader sees EOF (on Windows ConPTY keeps the output pipe open until it is closed)
//!
//! `close()` kills the child, releases every thread and returns within the given timeout.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{self, Sender};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use portable_pty::{ChildKiller, MasterPty};

use crate::error::{EngineError, Result};
use crate::process::{exit_info, ExitInfo, ExitState};
use crate::pty::{self, clamp_size, PtyConfig};
use crate::terminal_io::{has_text, ConptyHandshake, OutputBuffer, Pop, Utf8Stream, DEFAULT_CAPACITY};

const READ_CHUNK: usize = 64 * 1024;
/// After the child exits, ConPTY may still be rendering its last output. The console is closed once
/// no new output arrived for `EXIT_QUIET` and the buffer is drained, or after `EXIT_STALL` without
/// any progress at all (a consumer that stopped reading).
const EXIT_QUIET: Duration = Duration::from_millis(200);
const EXIT_STALL: Duration = Duration::from_secs(30);

/// Windows: user input is held back until ConPTY's start-up handshake is answered (conhost mishandles
/// keystrokes that arrive before it: a typed line ran and then reappeared at the next prompt). The
/// cap covers Windows builds that never send the queries.
const INPUT_GATE_TIMEOUT: Duration = Duration::from_millis(500);

/// Items for the writer thread.
enum Input {
    /// Keystrokes from the user / application (held while the start-up gate is closed).
    User(Vec<u8>),
    /// Handshake replies: always written immediately.
    Reply(&'static [u8]),
}

#[derive(Debug, PartialEq, Eq)]
pub enum ReadOutcome<T> {
    Data(T),
    Timeout,
    Eof,
}

type SharedMaster = Arc<Mutex<Option<Box<dyn MasterPty + Send>>>>;

pub struct Session {
    master: SharedMaster,
    killer: Mutex<Box<dyn ChildKiller + Send + Sync>>,
    pid: Option<u32>,
    output: Arc<OutputBuffer>,
    exit: Arc<ExitState>,
    input: Mutex<Option<Sender<Input>>>,
    threads: Mutex<Vec<JoinHandle<()>>>,
    decoder: Mutex<Utf8Stream>,
    closed: AtomicBool,
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn spawn_thread(name: &str, f: impl FnOnce() + Send + 'static) -> Result<JoinHandle<()>> {
    std::thread::Builder::new()
        .name(name.to_owned())
        .stack_size(256 * 1024)
        .spawn(f)
        .map_err(EngineError::Io)
}

impl Session {
    pub fn spawn(config: &PtyConfig) -> Result<Self> {
        Self::spawn_with_capacity(config, DEFAULT_CAPACITY)
    }

    pub fn spawn_with_capacity(config: &PtyConfig, capacity: usize) -> Result<Self> {
        let pty::Spawned {
            master,
            mut child,
            mut reader,
            mut writer,
        } = pty::spawn(config)?;
        let pid = child.process_id();
        let killer = child.clone_killer();
        let master: SharedMaster = Arc::new(Mutex::new(Some(master)));
        let output = Arc::new(OutputBuffer::new(capacity));
        let exit = Arc::new(ExitState::default());
        let mut threads = Vec::with_capacity(3);

        let (tx, rx) = mpsc::channel::<Input>();
        let gate_open = Arc::new(AtomicBool::new(!cfg!(windows)));
        let bytes_read = Arc::new(AtomicU64::new(0));
        let (out, counter) = (Arc::clone(&output), Arc::clone(&bytes_read));
        // Windows: answer ConPTY's start-up queries ourselves (see `ConptyHandshake`). The
        // reader keeps a sender only until the handshake window has passed.
        let mut handshake = cfg!(windows).then(|| (ConptyHandshake::default(), tx.clone()));
        let gate = Arc::clone(&gate_open);
        threads.push(spawn_thread("termora-pty-reader", move || {
            let mut buf = vec![0u8; READ_CHUNK];
            loop {
                match reader.read(&mut buf) {
                    Ok(0) => break,
                    Ok(n) => {
                        counter.fetch_add(n as u64, Ordering::SeqCst);
                        let mut chunk = &buf[..n];
                        let filtered;
                        if let Some((hs, reply)) = handshake.as_mut() {
                            let (data, answers) = hs.filter(chunk);
                            for answer in answers {
                                let _ = reply.send(Input::Reply(answer));
                            }
                            filtered = data;
                            chunk = &filtered;
                            if hs.done() {
                                handshake = None; // drops the extra sender
                            }
                        }
                        // Open the input gate once the handshake is over and the program has
                        // drawn real text (it is running and reading its console by then).
                        if handshake.is_none() && !gate.load(Ordering::Relaxed) && has_text(chunk) {
                            gate.store(true, Ordering::SeqCst);
                        }
                        if !chunk.is_empty() && !out.push(chunk) {
                            break;
                        }
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                    Err(_) => break, // EIO on Unix when the slave side is gone
                }
            }
            out.set_eof();
        })?);

        let gate = Arc::clone(&gate_open);
        threads.push(spawn_thread("termora-pty-writer", move || {
            let mut write = |data: &[u8]| writer.write_all(data).and_then(|_| writer.flush()).is_ok();
            let deadline = Instant::now() + INPUT_GATE_TIMEOUT;
            let mut held: Vec<Vec<u8>> = Vec::new();
            let mut open = gate.load(Ordering::SeqCst);
            loop {
                if !open && (gate.load(Ordering::SeqCst) || Instant::now() >= deadline) {
                    open = true;
                    if !held.drain(..).all(|d| write(&d)) {
                        return;
                    }
                }
                let msg = if open {
                    rx.recv().map_err(|_| mpsc::RecvTimeoutError::Disconnected)
                } else {
                    rx.recv_timeout(Duration::from_millis(10))
                };
                let ok = match msg {
                    Ok(Input::Reply(d)) => write(d),
                    Ok(Input::User(d)) if open => write(&d),
                    Ok(Input::User(d)) => {
                        held.push(d);
                        true
                    }
                    Err(mpsc::RecvTimeoutError::Timeout) => true,
                    Err(mpsc::RecvTimeoutError::Disconnected) => false,
                };
                if !ok {
                    return;
                }
            }
        })?);

        let (ex, out, m) = (Arc::clone(&exit), Arc::clone(&output), Arc::clone(&master));
        threads.push(spawn_thread("termora-pty-waiter", move || {
            let info = match child.wait() {
                Ok(status) => exit_info(&status),
                Err(_) => ExitInfo {
                    code: None,
                    signal: None,
                },
            };
            ex.set(info);
            let (mut last, mut last_change, mut quiet_since) =
                (bytes_read.load(Ordering::SeqCst), Instant::now(), Instant::now());
            loop {
                std::thread::sleep(Duration::from_millis(25));
                let (now_read, buffered) = (bytes_read.load(Ordering::SeqCst), out.buffered());
                if now_read != last || buffered > 0 {
                    if now_read != last || out.buffered() != buffered {
                        last_change = Instant::now();
                    }
                    last = now_read;
                    quiet_since = Instant::now();
                }
                if out.is_closed()
                    || quiet_since.elapsed() >= EXIT_QUIET
                    || last_change.elapsed() >= EXIT_STALL
                {
                    break;
                }
            }
            // Closing the console makes the reader return EOF; on Windows it would wait forever.
            let master = lock(&m).take();
            drop(master);
        })?);

        Ok(Self {
            master,
            killer: Mutex::new(killer),
            pid,
            output,
            exit,
            input: Mutex::new(Some(tx)),
            threads: Mutex::new(threads),
            decoder: Mutex::new(Utf8Stream::default()),
            closed: AtomicBool::new(false),
        })
    }

    pub fn pid(&self) -> Option<u32> {
        self.pid
    }

    pub fn is_alive(&self) -> bool {
        !self.closed.load(Ordering::SeqCst) && self.exit.get().is_none()
    }

    pub fn exit_info(&self) -> Option<ExitInfo> {
        self.exit.get()
    }

    /// Wait up to `timeout` for the child to exit.
    pub fn wait(&self, timeout: Duration) -> Option<ExitInfo> {
        self.exit.wait(timeout)
    }

    /// Queue input for the child. Never blocks.
    pub fn write(&self, data: &[u8]) -> Result<()> {
        if data.is_empty() {
            return Ok(());
        }
        match lock(&self.input).as_ref() {
            Some(tx) if self.is_alive() => tx.send(Input::User(data.to_vec())).map_err(|_| EngineError::Closed),
            _ => Err(EngineError::Closed),
        }
    }

    pub fn resize(&self, cols: u16, rows: u16) -> Result<()> {
        match lock(&self.master).as_ref() {
            Some(m) if self.is_alive() => m
                .resize(clamp_size(cols, rows))
                .map_err(|e| EngineError::Io(std::io::Error::other(e.to_string()))),
            _ => Err(EngineError::Closed),
        }
    }

    pub fn size(&self) -> Option<(u16, u16)> {
        lock(&self.master)
            .as_ref()
            .and_then(|m| m.get_size().ok())
            .map(|s| (s.cols, s.rows))
    }

    /// Raw output bytes (up to `max`), waiting up to `timeout`.
    pub fn read(&self, max: usize, timeout: Duration) -> ReadOutcome<Vec<u8>> {
        match self.output.pop(max, timeout) {
            Pop::Data(d) => ReadOutcome::Data(d),
            Pop::Timeout => ReadOutcome::Timeout,
            Pop::Eof => ReadOutcome::Eof,
        }
    }

    /// Output decoded as UTF-8 (split code points are carried over to the next call).
    pub fn read_text(&self, max: usize, timeout: Duration) -> ReadOutcome<String> {
        let mut dec = lock(&self.decoder);
        match self.read(max, timeout) {
            ReadOutcome::Data(d) => ReadOutcome::Data(dec.decode(&d)),
            ReadOutcome::Timeout => ReadOutcome::Timeout,
            ReadOutcome::Eof => {
                let tail = dec.finish();
                if tail.is_empty() {
                    ReadOutcome::Eof
                } else {
                    ReadOutcome::Data(tail)
                }
            }
        }
    }

    /// Terminate the child (if still running). Output already produced stays readable.
    pub fn kill(&self) -> Result<()> {
        if self.exit.get().is_some() {
            return Ok(());
        }
        match lock(&self.killer).kill() {
            Ok(()) => Ok(()),
            // portable-pty 0.9 on Windows reports a *successful* TerminateProcess as an error
            // carrying GetLastError() == 0 ("The operation completed successfully").
            Err(e) if cfg!(windows) && e.raw_os_error() == Some(0) => Ok(()),
            Err(e) => Err(EngineError::Io(e)),
        }
    }

    /// Kill the child and release all resources; returns `true` when every thread stopped within
    /// `timeout`. Safe to call repeatedly.
    pub fn close(&self, timeout: Duration) -> bool {
        if self.closed.swap(true, Ordering::SeqCst) {
            return lock(&self.threads).is_empty();
        }
        let _ = self.kill();
        self.output.close();
        lock(&self.input).take();
        if let Some(master) = lock(&self.master).take() {
            // ClosePseudoConsole can wait for conhost; never make the caller wait for it.
            let _ = std::thread::Builder::new()
                .name("termora-pty-close".into())
                .spawn(move || drop(master));
        }
        let deadline = Instant::now() + timeout;
        let mut threads = lock(&self.threads);
        while Instant::now() < deadline && threads.iter().any(|t| !t.is_finished()) {
            std::thread::sleep(Duration::from_millis(5));
        }
        let all_done = threads.iter().all(|t| t.is_finished());
        for t in threads.drain(..) {
            if t.is_finished() {
                let _ = t.join();
            } // else: detached; it ends as soon as its blocking call returns
        }
        all_done
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        self.close(Duration::from_millis(500));
    }
}
