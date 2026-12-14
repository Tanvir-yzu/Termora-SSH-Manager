//! Opening a pseudo terminal and spawning a child process into it.

use std::io::{Read, Write};

use portable_pty::{native_pty_system, Child, CommandBuilder, MasterPty, PtySize};

use crate::error::{EngineError, Result};

pub const MIN_COLS: u16 = 10;
pub const MIN_ROWS: u16 = 2;
pub const MAX_DIM: u16 = 4096;

/// What to run and how big the terminal is.
///
/// `env` is the complete environment of the child: the caller (Termora) already removed its own
/// private variables, so the inherited environment is cleared first and nothing leaks through.
#[derive(Debug, Clone, Default)]
pub struct PtyConfig {
    pub argv: Vec<String>,
    pub env: Vec<(String, String)>,
    pub cwd: Option<String>,
    pub cols: u16,
    pub rows: u16,
}

pub fn clamp_size(cols: u16, rows: u16) -> PtySize {
    PtySize {
        rows: rows.clamp(MIN_ROWS, MAX_DIM),
        cols: cols.clamp(MIN_COLS, MAX_DIM),
        pixel_width: 0,
        pixel_height: 0,
    }
}

/// The parts of a freshly spawned PTY child.
pub struct Spawned {
    pub master: Box<dyn MasterPty + Send>,
    pub child: Box<dyn Child + Send + Sync>,
    pub reader: Box<dyn Read + Send>,
    pub writer: Box<dyn Write + Send>,
}

pub fn spawn(config: &PtyConfig) -> Result<Spawned> {
    let program = config
        .argv
        .first()
        .cloned()
        .ok_or_else(|| EngineError::InvalidArgument("argv must not be empty".into()))?;
    if config.argv.iter().any(|a| a.contains('\0')) {
        return Err(EngineError::InvalidArgument("argv contains a NUL byte".into()));
    }
    let pair = native_pty_system()
        .openpty(clamp_size(config.cols, config.rows))
        .map_err(|e| EngineError::PtyOpen(e.to_string()))?;

    let mut cmd = CommandBuilder::from_argv(config.argv.iter().map(Into::into).collect());
    cmd.env_clear();
    for (k, v) in &config.env {
        if k.is_empty() || k.contains('=') || k.contains('\0') || v.contains('\0') {
            continue; // never pass a malformed variable to the OS
        }
        cmd.env(k, v);
    }
    if let Some(dir) = config.cwd.as_deref().filter(|d| !d.is_empty()) {
        cmd.cwd(dir);
    }
    let child = pair.slave.spawn_command(cmd).map_err(|e| EngineError::Spawn {
        program: program.clone(),
        reason: e.to_string(),
    })?;
    // The child owns its copy of the slave side. Dropping ours lets the master see EOF (Unix) once
    // the child and its descendants have exited.
    drop(pair.slave);
    let reader = pair
        .master
        .try_clone_reader()
        .map_err(|e| EngineError::PtyOpen(e.to_string()))?;
    let writer = pair
        .master
        .take_writer()
        .map_err(|e| EngineError::PtyOpen(e.to_string()))?;
    Ok(Spawned {
        master: pair.master,
        child,
        reader,
        writer,
    })
}
