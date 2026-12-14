//! Authentication methods. Secrets live only in these values and are dropped after connecting.

use std::sync::Arc;

use russh::client::Handle;
use russh::keys::{agent::AgentIdentity, PrivateKeyWithHashAlg};

use crate::client::Verifier;
use crate::{Result, SshError};

#[derive(Clone)]
pub enum Auth {
    Password(String),
    /// OpenSSH / PEM private key file, with its passphrase if it is encrypted.
    Key { path: String, passphrase: Option<String> },
    /// The running SSH agent (Windows: the OpenSSH agent service pipe; Unix: `$SSH_AUTH_SOCK`).
    Agent,
}

impl std::fmt::Debug for Auth {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Auth::Password(_) => f.write_str("Password(<redacted>)"),
            Auth::Key { path, passphrase } => {
                write!(f, "Key({path}, passphrase: {})", if passphrase.is_some() { "<redacted>" } else { "none" })
            }
            Auth::Agent => f.write_str("Agent"),
        }
    }
}

impl Auth {
    fn label(&self) -> &'static str {
        match self {
            Auth::Password(_) => "password",
            Auth::Key { .. } => "key",
            Auth::Agent => "agent",
        }
    }
}

pub(crate) async fn authenticate(handle: &mut Handle<Verifier>, user: &str, methods: &[Auth]) -> Result<()> {
    if methods.is_empty() {
        return Err(SshError::AuthFailed("no authentication method configured".into()));
    }
    let mut tried = Vec::new();
    for method in methods {
        tried.push(method.label());
        let ok = match method {
            Auth::Password(pw) => handle.authenticate_password(user, pw).await?.success(),
            Auth::Key { path, passphrase } => {
                if is_legacy_encrypted_pem(path) {
                    return Err(SshError::Key {
                        path: path.clone(),
                        reason: "legacy encrypted PEM keys are not supported by the native SSH backend; convert \
                                 it with `ssh-keygen -p -f <key>` or use OpenSSH"
                            .into(),
                    });
                }
                let key = russh::keys::load_secret_key(path, passphrase.as_deref()).map_err(|e| {
                    let reason = e.to_string();
                    if passphrase.is_none() && (reason.contains("encrypted") || reason.contains("passphrase")) {
                        SshError::PassphraseRequired(path.clone())
                    } else {
                        SshError::Key { path: path.clone(), reason }
                    }
                })?;
                let hash = handle.best_supported_rsa_hash().await?.flatten();
                handle
                    .authenticate_publickey(user, PrivateKeyWithHashAlg::new(Arc::new(key), hash))
                    .await?
                    .success()
            }
            Auth::Agent => agent_auth(handle, user).await,
        };
        if ok {
            return Ok(());
        }
    }
    Err(SshError::AuthFailed(tried.join(", ")))
}

/// `-----BEGIN RSA PRIVATE KEY-----` + `Proc-Type: 4,ENCRYPTED` (OpenSSL's old format).
fn is_legacy_encrypted_pem(path: &str) -> bool {
    std::fs::read(path)
        .map(|b| {
            let head = String::from_utf8_lossy(&b[..b.len().min(256)]).into_owned();
            head.contains("Proc-Type: 4,ENCRYPTED")
        })
        .unwrap_or(false)
}

async fn agent_auth(handle: &mut Handle<Verifier>, user: &str) -> bool {
    #[cfg(windows)]
    let agent = russh::keys::agent::client::AgentClient::connect_named_pipe(r"\\.\pipe\openssh-ssh-agent").await;
    #[cfg(unix)]
    let agent = russh::keys::agent::client::AgentClient::connect_env().await;
    let Ok(mut agent) = agent else {
        return false; // no agent running: try the next method
    };
    let Ok(identities) = agent.request_identities().await else {
        return false;
    };
    let hash = handle.best_supported_rsa_hash().await.ok().flatten().flatten();
    for identity in identities {
        if let AgentIdentity::PublicKey { key, .. } = identity {
            if let Ok(r) = handle.authenticate_publickey_with(user, key, hash, &mut agent).await {
                if r.success() {
                    return true;
                }
            }
        }
    }
    false
}
