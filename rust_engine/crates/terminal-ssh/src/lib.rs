//! Optional native SSH client for Termora (russh), with a blocking API shaped like
//! `terminal_core::Session` so the Python side can treat it as another terminal session.
//!
//! Security rules (see docs/SSH_BACKEND.md):
//!
//! * host keys are checked against the caller's `known_hosts` file; an **unknown** host fails with
//!   [`SshError::UnknownHost`] carrying the SHA-256 fingerprint, and is accepted only when the caller
//!   passes that exact fingerprint back (after the user confirmed it); a **changed** key always fails
//! * passwords and passphrases are never logged or included in error messages
//! * every network step has a timeout

mod auth;
mod channel;
mod client;

pub use auth::Auth;
pub use channel::SshSession;
pub use client::{HostKeyPolicy, SshConfig};

use thiserror::Error;

#[derive(Debug, Error)]
pub enum SshError {
    #[error("could not connect to {0}")]
    Connect(String),
    #[error("timed out while {0}")]
    Timeout(&'static str),
    #[error("unknown host key for {host} ({fingerprint}); verify it before connecting")]
    UnknownHost { host: String, fingerprint: String, key_line: String },
    #[error("the host key for {host} CHANGED (known_hosts line {line}); refusing to connect")]
    HostKeyChanged { host: String, line: usize, fingerprint: String },
    #[error("host key check failed: {0}")]
    HostKeyCheck(String),
    #[error("authentication failed (tried: {0})")]
    AuthFailed(String),
    #[error("the private key {0} is encrypted; a passphrase is required")]
    PassphraseRequired(String),
    #[error("could not load the private key {path}: {reason}")]
    Key { path: String, reason: String },
    #[error("SSH protocol error: {0}")]
    Protocol(String),
    #[error("the session is closed")]
    Closed,
}

impl From<russh::Error> for SshError {
    fn from(e: russh::Error) -> Self {
        SshError::Protocol(e.to_string())
    }
}

pub type Result<T> = std::result::Result<T, SshError>;
