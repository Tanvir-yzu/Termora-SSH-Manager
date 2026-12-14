//! Connection set-up and host-key verification.

use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use russh::client::{self, Handle};
use russh::keys::{HashAlg, PublicKey, PublicKeyOrCertificate};

use crate::{auth::Auth, Result, SshError};

/// How the server's host key is checked. There is deliberately no "accept anything" option.
#[derive(Debug, Clone)]
pub struct HostKeyPolicy {
    /// OpenSSH `known_hosts` file to check against (Termora passes the same file OpenSSH uses).
    pub known_hosts: PathBuf,
    /// SHA-256 fingerprint (`SHA256:...`) the user confirmed for an unknown host.
    pub trusted_fingerprint: Option<String>,
    /// After a confirmed fingerprint is accepted, append the key to `known_hosts`.
    pub save_trusted: bool,
}

#[derive(Debug, Clone)]
pub struct SshConfig {
    pub host: String,
    pub port: u16,
    pub user: String,
    /// Tried in order until one succeeds.
    pub auth: Vec<Auth>,
    pub host_keys: HostKeyPolicy,
    pub connect_timeout: Duration,
    pub keepalive: Option<Duration>,
    pub term: String,
    pub cols: u32,
    pub rows: u32,
}

pub(crate) fn runtime() -> &'static tokio::runtime::Runtime {
    static RT: OnceLock<tokio::runtime::Runtime> = OnceLock::new();
    RT.get_or_init(|| {
        tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .thread_name("termora-ssh")
            .enable_all()
            .build()
            .expect("tokio runtime")
    })
}

pub(crate) struct Verifier {
    host: String,
    port: u16,
    policy: HostKeyPolicy,
    /// Why the key was rejected (the handler can only return `false`).
    pub rejection: Arc<Mutex<Option<SshError>>>,
    /// SHA-256 fingerprint of the key the server presented.
    pub seen: Arc<Mutex<String>>,
}

pub(crate) fn host_label(host: &str, port: u16) -> String {
    if port == 22 {
        host.to_owned()
    } else {
        format!("[{host}]:{port}")
    }
}

impl Verifier {
    fn decide(&self, key: &PublicKey) -> std::result::Result<bool, SshError> {
        let label = host_label(&self.host, self.port);
        let fingerprint = key.fingerprint(HashAlg::Sha256).to_string();
        *self.seen.lock().unwrap_or_else(|p| p.into_inner()) = fingerprint.clone();
        match russh::keys::check_known_hosts_path(&self.host, self.port, key, &self.policy.known_hosts) {
            Ok(true) => Ok(true),
            Err(russh::keys::Error::KeyChanged { line }) => {
                Err(SshError::HostKeyChanged { host: label, line, fingerprint })
            }
            // Not recorded (or no known_hosts file yet): only an explicitly confirmed fingerprint passes.
            Ok(false) | Err(russh::keys::Error::IO(_)) => {
                if self.policy.trusted_fingerprint.as_deref() == Some(fingerprint.as_str()) {
                    if self.policy.save_trusted {
                        if let Some(dir) = self.policy.known_hosts.parent() {
                            let _ = std::fs::create_dir_all(dir);
                        }
                        russh::keys::known_hosts::learn_known_hosts_path(
                            &self.host,
                            self.port,
                            key,
                            &self.policy.known_hosts,
                        )
                        .map_err(|e| SshError::HostKeyCheck(format!("could not save the host key: {e}")))?;
                    }
                    return Ok(true);
                }
                let key_line = format!("{label} {}", key.to_openssh().unwrap_or_default());
                Err(SshError::UnknownHost { host: label, fingerprint, key_line })
            }
            Err(e) => Err(SshError::HostKeyCheck(e.to_string())),
        }
    }
}

impl client::Handler for Verifier {
    type Error = russh::Error;

    async fn check_server_key(&mut self, server_key: &PublicKeyOrCertificate) -> std::result::Result<bool, Self::Error> {
        let verdict = match server_key {
            PublicKeyOrCertificate::PublicKey { key, .. } => self.decide(key),
            PublicKeyOrCertificate::Certificate(_) => Err(SshError::HostKeyCheck(
                "host certificates are not supported by the native SSH backend; use OpenSSH".into(),
            )),
        };
        match verdict {
            Ok(ok) => Ok(ok),
            Err(e) => {
                *self.rejection.lock().unwrap_or_else(|p| p.into_inner()) = Some(e);
                Ok(false)
            }
        }
    }
}

/// Connect, verify the host key and authenticate. Returns the handle and the verified fingerprint.
pub(crate) async fn connect(cfg: &SshConfig) -> Result<(Handle<Verifier>, String)> {
    let rejection = Arc::new(Mutex::new(None));
    let seen = Arc::new(Mutex::new(String::new()));
    let verifier = Verifier {
        host: cfg.host.clone(),
        port: cfg.port,
        policy: cfg.host_keys.clone(),
        rejection: Arc::clone(&rejection),
        seen: Arc::clone(&seen),
    };
    let config = Arc::new(client::Config {
        inactivity_timeout: None,
        keepalive_interval: cfg.keepalive,
        ..Default::default()
    });
    let target = (cfg.host.as_str(), cfg.port);
    let attempt = tokio::time::timeout(cfg.connect_timeout, client::connect(config, target, verifier)).await;
    let mut handle = match attempt {
        Err(_) => return Err(SshError::Timeout("connecting")),
        Ok(Ok(h)) => h,
        Ok(Err(e)) => {
            if let Some(reason) = rejection.lock().unwrap_or_else(|p| p.into_inner()).take() {
                return Err(reason);
            }
            return Err(match e {
                russh::Error::IO(io) => SshError::Connect(format!("{}:{} ({io})", cfg.host, cfg.port)),
                other => SshError::from(other),
            });
        }
    };
    tokio::time::timeout(cfg.connect_timeout, crate::auth::authenticate(&mut handle, &cfg.user, &cfg.auth))
        .await
        .map_err(|_| SshError::Timeout("authenticating"))??;
    let fingerprint = seen.lock().unwrap_or_else(|p| p.into_inner()).clone();
    Ok((handle, fingerprint))
}
