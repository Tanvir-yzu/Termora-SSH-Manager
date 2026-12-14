use thiserror::Error;

/// Structured errors reported to the Python side (mapped to Python exception classes there).
#[derive(Debug, Error)]
pub enum EngineError {
    #[error("invalid argument: {0}")]
    InvalidArgument(String),
    #[error("could not open a pseudo terminal: {0}")]
    PtyOpen(String),
    #[error("could not start {program}: {reason}")]
    Spawn { program: String, reason: String },
    #[error("the session is closed")]
    Closed,
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
}

pub type Result<T> = std::result::Result<T, EngineError>;
