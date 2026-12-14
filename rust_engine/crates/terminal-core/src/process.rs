//! Exit-status tracking shared between the waiter thread and API callers.

use std::sync::{Condvar, Mutex};
use std::time::Duration;

/// How a child ended.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExitInfo {
    /// Process exit code (Windows: the full 32-bit code, e.g. 0xC000013A after Ctrl+C).
    pub code: Option<u32>,
    /// Unix: the terminating signal name, if any.
    pub signal: Option<String>,
}

#[derive(Default)]
pub struct ExitState {
    value: Mutex<Option<ExitInfo>>,
    changed: Condvar,
}

impl ExitState {
    pub fn set(&self, info: ExitInfo) {
        let mut v = self.value.lock().unwrap_or_else(|e| e.into_inner());
        if v.is_none() {
            *v = Some(info);
        }
        self.changed.notify_all();
    }

    pub fn get(&self) -> Option<ExitInfo> {
        self.value.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    /// Wait up to `timeout` for the child to exit.
    pub fn wait(&self, timeout: Duration) -> Option<ExitInfo> {
        let guard = self.value.lock().unwrap_or_else(|e| e.into_inner());
        let (guard, _) = self
            .changed
            .wait_timeout_while(guard, timeout, |v| v.is_none())
            .unwrap_or_else(|e| e.into_inner());
        guard.clone()
    }
}

pub fn exit_info(status: &portable_pty::ExitStatus) -> ExitInfo {
    ExitInfo {
        code: if status.signal().is_some() {
            None
        } else {
            Some(status.exit_code())
        },
        signal: status.signal().map(str::to_owned),
    }
}
