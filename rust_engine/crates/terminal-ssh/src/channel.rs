//! An interactive remote shell with a PTY, exposed with the same blocking API as a local session.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use russh::{ChannelMsg, Disconnect};
use terminal_core::process::{ExitInfo, ExitState};
use terminal_core::terminal_io::{OutputBuffer, Pop, Utf8Stream, DEFAULT_CAPACITY};
use terminal_core::ReadOutcome;
use tokio::sync::mpsc;

use crate::client::{connect, runtime, SshConfig};
use crate::{Result, SshError};

enum Cmd {
    Data(Vec<u8>),
    Resize(u32, u32),
    Close,
}

pub struct SshSession {
    tx: mpsc::UnboundedSender<Cmd>,
    output: Arc<OutputBuffer>,
    exit: Arc<ExitState>,
    decoder: Mutex<Utf8Stream>,
    alive: Arc<AtomicBool>,
    task: Mutex<Option<tokio::task::JoinHandle<()>>>,
    /// SHA-256 fingerprint of the server's host key, for display.
    pub fingerprint: String,
}

impl SshSession {
    /// Connect (blocking, bounded by `connect_timeout`), open a PTY shell and start streaming.
    pub fn connect(cfg: SshConfig) -> Result<Self> {
        let rt = runtime();
        let (handle, channel, fingerprint) = rt.block_on(async {
            let (handle, fingerprint) = connect(&cfg).await?;
            let channel = tokio::time::timeout(cfg.connect_timeout, async {
                let ch = handle.channel_open_session().await?;
                ch.request_pty(true, &cfg.term, cfg.cols, cfg.rows, 0, 0, &[]).await?;
                ch.request_shell(true).await?;
                Ok::<_, SshError>(ch)
            })
            .await
            .map_err(|_| SshError::Timeout("opening the shell"))??;
            Ok::<_, SshError>((handle, channel, fingerprint))
        })?;
        drop(cfg); // passwords / passphrases are not kept after connecting

        let output = Arc::new(OutputBuffer::new(DEFAULT_CAPACITY));
        let exit = Arc::new(ExitState::default());
        let alive = Arc::new(AtomicBool::new(true));
        let (tx, mut rx) = mpsc::unbounded_channel::<Cmd>();
        let (out, ex, live) = (Arc::clone(&output), Arc::clone(&exit), Arc::clone(&alive));
        let task = rt.spawn(async move {
            let mut channel = channel;
            let mut status = ExitInfo { code: None, signal: None };
            loop {
                tokio::select! {
                    msg = channel.wait() => match msg {
                        Some(ChannelMsg::Data { data }) | Some(ChannelMsg::ExtendedData { data, .. }) => {
                            let o = Arc::clone(&out);
                            // The buffer applies back-pressure by blocking; keep that off the reactor.
                            if !tokio::task::block_in_place(move || o.push(&data)) {
                                break;
                            }
                        }
                        Some(ChannelMsg::ExitStatus { exit_status }) => status.code = Some(exit_status),
                        Some(ChannelMsg::ExitSignal { signal_name, .. }) => {
                            status.signal = Some(format!("{signal_name:?}"));
                        }
                        Some(ChannelMsg::Eof) | Some(ChannelMsg::Close) | None => break,
                        Some(_) => {}
                    },
                    cmd = rx.recv() => match cmd {
                        Some(Cmd::Data(d)) => {
                            if channel.data(&d[..]).await.is_err() {
                                break;
                            }
                        }
                        Some(Cmd::Resize(c, r)) => {
                            let _ = channel.window_change(c, r, 0, 0).await;
                        }
                        Some(Cmd::Close) | None => {
                            let _ = channel.close().await;
                            break;
                        }
                    },
                }
            }
            // Drain an exit status that arrives right after EOF.
            if status.code.is_none() && status.signal.is_none() {
                if let Ok(Some(ChannelMsg::ExitStatus { exit_status })) =
                    tokio::time::timeout(Duration::from_millis(300), channel.wait()).await
                {
                    status.code = Some(exit_status);
                }
            }
            live.store(false, Ordering::SeqCst);
            ex.set(status);
            out.set_eof();
            let _ = handle.disconnect(Disconnect::ByApplication, "", "en").await;
        });
        Ok(Self {
            tx,
            output,
            exit,
            decoder: Mutex::new(Utf8Stream::default()),
            alive,
            task: Mutex::new(Some(task)),
            fingerprint,
        })
    }

    pub fn is_alive(&self) -> bool {
        self.alive.load(Ordering::SeqCst)
    }

    pub fn exit_info(&self) -> Option<ExitInfo> {
        self.exit.get()
    }

    pub fn wait(&self, timeout: Duration) -> Option<ExitInfo> {
        self.exit.wait(timeout)
    }

    pub fn write(&self, data: &[u8]) -> Result<()> {
        if !self.is_alive() {
            return Err(SshError::Closed);
        }
        self.tx.send(Cmd::Data(data.to_vec())).map_err(|_| SshError::Closed)
    }

    pub fn resize(&self, cols: u32, rows: u32) -> Result<()> {
        self.tx.send(Cmd::Resize(cols.max(10), rows.max(2))).map_err(|_| SshError::Closed)
    }

    pub fn read(&self, max: usize, timeout: Duration) -> ReadOutcome<Vec<u8>> {
        match self.output.pop(max, timeout) {
            Pop::Data(d) => ReadOutcome::Data(d),
            Pop::Timeout => ReadOutcome::Timeout,
            Pop::Eof => ReadOutcome::Eof,
        }
    }

    pub fn read_text(&self, max: usize, timeout: Duration) -> ReadOutcome<String> {
        let mut dec = self.decoder.lock().unwrap_or_else(|p| p.into_inner());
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

    /// Close the channel and connection; returns true when the I/O task ended within `timeout`.
    pub fn close(&self, timeout: Duration) -> bool {
        let _ = self.tx.send(Cmd::Close);
        self.output.close();
        let task = self.task.lock().unwrap_or_else(|p| p.into_inner()).take();
        match task {
            Some(t) => {
                let rt = runtime();
                let done = rt.block_on(async { tokio::time::timeout(timeout, t).await.is_ok() });
                self.alive.store(false, Ordering::SeqCst);
                done
            }
            None => true,
        }
    }
}

impl Drop for SshSession {
    fn drop(&mut self) {
        let _ = self.tx.send(Cmd::Close);
        self.output.close();
    }
}
