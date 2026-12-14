//! `termora_engine.SshSession`: the optional native SSH backend (feature `ssh`).

use std::path::PathBuf;
use std::time::Duration;

use pyo3::create_exception;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use terminal_core::ReadOutcome;
use terminal_ssh::{Auth, HostKeyPolicy, SshConfig, SshError, SshSession};

use crate::{as_bytes, millis, SessionClosed, TerminalEngineError};

create_exception!(termora_engine, SshConnectError, TerminalEngineError, "Could not connect / the connection failed.");
create_exception!(termora_engine, SshAuthError, TerminalEngineError, "Authentication failed.");
create_exception!(
    termora_engine,
    UnknownHostError,
    TerminalEngineError,
    "The host key is not in known_hosts. args = (message, host, fingerprint, known_hosts_line)."
);
create_exception!(
    termora_engine,
    HostKeyChangedError,
    TerminalEngineError,
    "The host key differs from known_hosts. args = (message, host, line, fingerprint)."
);

fn to_py(e: SshError) -> PyErr {
    let msg = e.to_string();
    match e {
        SshError::UnknownHost { host, fingerprint, key_line } => {
            UnknownHostError::new_err((msg, host, fingerprint, key_line))
        }
        SshError::HostKeyChanged { host, line, fingerprint } => {
            HostKeyChangedError::new_err((msg, host, line, fingerprint))
        }
        SshError::AuthFailed(_) | SshError::PassphraseRequired(_) | SshError::Key { .. } => SshAuthError::new_err(msg),
        SshError::Closed => SessionClosed::new_err(msg),
        _ => SshConnectError::new_err(msg),
    }
}

/// An interactive shell on an SSH server (russh). Same read/write/resize/close API as PtySession.
#[pyclass(module = "termora_engine", name = "SshSession", frozen)]
pub struct PySshSession {
    inner: SshSession,
}

#[pymethods]
impl PySshSession {
    /// Connects immediately (the GIL is released while connecting). Authentication methods are
    /// tried in the order: agent, key, password (each only if given).
    #[new]
    #[pyo3(signature = (host, port, user, *, known_hosts, password=None, key_path=None, passphrase=None,
                        use_agent=false, trusted_fingerprint=None, save_trusted=false, timeout_ms=10000,
                        keepalive_s=30, term="xterm-256color".to_string(), cols=80, rows=24))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        host: String,
        port: u16,
        user: String,
        known_hosts: PathBuf,
        password: Option<String>,
        key_path: Option<String>,
        passphrase: Option<String>,
        use_agent: bool,
        trusted_fingerprint: Option<String>,
        save_trusted: bool,
        timeout_ms: i64,
        keepalive_s: u64,
        term: String,
        cols: u32,
        rows: u32,
    ) -> PyResult<Self> {
        let mut auth = Vec::new();
        if use_agent {
            auth.push(Auth::Agent);
        }
        if let Some(path) = key_path {
            auth.push(Auth::Key { path, passphrase });
        }
        if let Some(pw) = password {
            auth.push(Auth::Password(pw));
        }
        let cfg = SshConfig {
            host,
            port,
            user,
            auth,
            host_keys: HostKeyPolicy { known_hosts, trusted_fingerprint, save_trusted },
            connect_timeout: millis(timeout_ms.max(1000)),
            keepalive: (keepalive_s > 0).then(|| Duration::from_secs(keepalive_s)),
            term,
            cols: cols.max(10),
            rows: rows.max(2),
        };
        let inner = py.detach(|| SshSession::connect(cfg)).map_err(to_py)?;
        Ok(Self { inner })
    }

    /// SHA-256 fingerprint of the verified host key.
    #[getter]
    fn fingerprint(&self) -> String {
        self.inner.fingerprint.clone()
    }

    #[pyo3(signature = (timeout_ms=100, max_bytes=1048576))]
    fn read(&self, py: Python<'_>, timeout_ms: i64, max_bytes: usize) -> Option<String> {
        match py.detach(|| self.inner.read_text(max_bytes, millis(timeout_ms))) {
            ReadOutcome::Data(s) => Some(s),
            ReadOutcome::Timeout => Some(String::new()),
            ReadOutcome::Eof => None,
        }
    }

    #[pyo3(signature = (timeout_ms=100, max_bytes=1048576))]
    fn read_bytes<'py>(&self, py: Python<'py>, timeout_ms: i64, max_bytes: usize) -> Option<Bound<'py, PyBytes>> {
        match py.detach(|| self.inner.read(max_bytes, millis(timeout_ms))) {
            ReadOutcome::Data(d) => Some(PyBytes::new(py, &d)),
            ReadOutcome::Timeout => Some(PyBytes::new(py, b"")),
            ReadOutcome::Eof => None,
        }
    }

    fn write(&self, data: &Bound<'_, PyAny>) -> PyResult<()> {
        self.inner.write(&as_bytes(data)?).map_err(to_py)
    }

    fn resize(&self, cols: u32, rows: u32) -> PyResult<()> {
        self.inner.resize(cols, rows).map_err(to_py)
    }

    fn is_alive(&self) -> bool {
        self.inner.is_alive()
    }

    #[getter]
    fn exit_code(&self) -> Option<u32> {
        self.inner.exit_info().and_then(|i| i.code)
    }

    #[pyo3(signature = (timeout_ms=0))]
    fn wait(&self, py: Python<'_>, timeout_ms: i64) -> bool {
        py.detach(|| self.inner.wait(millis(timeout_ms)).is_some())
    }

    #[pyo3(signature = (timeout_ms=3000))]
    fn close(&self, py: Python<'_>, timeout_ms: i64) -> bool {
        py.detach(|| self.inner.close(millis(timeout_ms)))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PySshSession>()?;
    m.add("SshConnectError", m.py().get_type::<SshConnectError>())?;
    m.add("SshAuthError", m.py().get_type::<SshAuthError>())?;
    m.add("UnknownHostError", m.py().get_type::<UnknownHostError>())?;
    m.add("HostKeyChangedError", m.py().get_type::<HostKeyChangedError>())?;
    Ok(())
}
