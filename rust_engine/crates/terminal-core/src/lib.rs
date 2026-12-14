//! Termora native terminal core.
//!
//! * [`pty`]          – open a pseudo terminal (ConPTY on Windows 10 1809+, openpty on Unix) and spawn a child
//! * [`process`]      – exit-status tracking and termination of the child
//! * [`terminal_io`]  – bounded, back-pressured output buffer and an incremental UTF-8 decoder
//! * [`session`]      – one interactive session: PTY + child + reader/writer/waiter threads
//! * [`emulator`]     – a VT emulator (alacritty_terminal) for headless screen state
//!
//! Nothing here touches Python or an async runtime; the bindings crate wraps it. Every blocking call
//! takes a timeout so the caller (the GUI's worker thread) can always make progress and shut down.

pub mod emulator;
pub mod error;
pub mod process;
pub mod pty;
pub mod session;
pub mod terminal_io;

pub use emulator::{CellRun, Emulator, EmulatorEvent};
pub use error::{EngineError, Result};
pub use pty::PtyConfig;
pub use session::{ReadOutcome, Session};

/// Version of the engine (shown in Settings → Terminal → Engine).
pub const VERSION: &str = env!("CARGO_PKG_VERSION");
