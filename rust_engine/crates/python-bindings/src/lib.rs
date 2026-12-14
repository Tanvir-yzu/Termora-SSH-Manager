//! `termora_engine`: Python bindings for the Termora native terminal engine.
//!
//! Every call that can block (reading output, waiting for exit, closing) releases the GIL, so a
//! Python worker thread can sit in `read()` while the Qt GUI thread keeps running.
//!
//! ```python
//! import termora_engine as te
//! s = te.PtySession(["cmd.exe"], env=dict(os.environ), cwd=None, cols=120, rows=30)
//! s.write("dir\r\n")
//! chunk = s.read(timeout_ms=100)   # str with data, "" on timeout, None at end of output
//! s.close()
//! ```

use std::time::Duration;

use pyo3::create_exception;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString};

use terminal_core::{Emulator, EmulatorEvent, EngineError, PtyConfig, ReadOutcome, Session};

#[cfg(feature = "ssh")]
mod ssh;

create_exception!(termora_engine, TerminalEngineError, PyException, "Base error of the native terminal engine.");
create_exception!(termora_engine, SpawnError, TerminalEngineError, "The program could not be started in a PTY.");
create_exception!(termora_engine, SessionClosed, TerminalEngineError, "The session has ended or was closed.");

fn to_py(err: EngineError) -> PyErr {
    match err {
        EngineError::Spawn { .. } | EngineError::PtyOpen(_) => SpawnError::new_err(err.to_string()),
        EngineError::Closed => SessionClosed::new_err(err.to_string()),
        EngineError::InvalidArgument(_) => pyo3::exceptions::PyValueError::new_err(err.to_string()),
        EngineError::Io(_) => TerminalEngineError::new_err(err.to_string()),
    }
}

pub(crate) fn as_bytes(data: &Bound<'_, PyAny>) -> PyResult<Vec<u8>> {
    if let Ok(s) = data.cast::<PyString>() {
        return Ok(s.to_str()?.as_bytes().to_vec());
    }
    if let Ok(b) = data.cast::<PyBytes>() {
        return Ok(b.as_bytes().to_vec());
    }
    Err(pyo3::exceptions::PyTypeError::new_err("expected str or bytes"))
}

fn dim(v: i64) -> u16 {
    v.clamp(0, u16::MAX as i64) as u16
}

pub(crate) fn millis(ms: i64) -> Duration {
    Duration::from_millis(ms.max(0) as u64)
}

/// A program running in a native pseudo terminal (ConPTY on Windows, openpty on Linux).
#[pyclass(module = "termora_engine", name = "PtySession", frozen)]
struct PyPtySession {
    inner: Session,
}

#[pymethods]
impl PyPtySession {
    #[new]
    #[pyo3(signature = (argv, env=None, cwd=None, cols=80, rows=24, buffer_bytes=4194304))]
    fn new(
        py: Python<'_>,
        argv: Vec<String>,
        env: Option<&Bound<'_, PyDict>>,
        cwd: Option<String>,
        cols: i64,
        rows: i64,
        buffer_bytes: usize,
    ) -> PyResult<Self> {
        let env: Vec<(String, String)> = match env {
            Some(d) => d.extract::<std::collections::HashMap<String, String>>()?.into_iter().collect(),
            None => std::env::vars().collect(),
        };
        let config = PtyConfig {
            argv,
            env,
            cwd,
            cols: dim(cols),
            rows: dim(rows),
        };
        let inner = py
            .detach(|| Session::spawn_with_capacity(&config, buffer_bytes))
            .map_err(to_py)?;
        Ok(Self { inner })
    }

    /// Process id of the child.
    #[getter]
    fn pid(&self) -> Option<u32> {
        self.inner.pid()
    }

    /// Output decoded as UTF-8: a non-empty `str`, `""` after `timeout_ms` without output, or
    /// `None` once the program exited and everything was read.
    #[pyo3(signature = (timeout_ms=100, max_bytes=1048576))]
    fn read(&self, py: Python<'_>, timeout_ms: i64, max_bytes: usize) -> Option<String> {
        match py.detach(|| self.inner.read_text(max_bytes, millis(timeout_ms))) {
            ReadOutcome::Data(s) => Some(s),
            ReadOutcome::Timeout => Some(String::new()),
            ReadOutcome::Eof => None,
        }
    }

    /// Like `read()` but raw bytes (`b""` on timeout, `None` at EOF).
    #[pyo3(signature = (timeout_ms=100, max_bytes=1048576))]
    fn read_bytes<'py>(&self, py: Python<'py>, timeout_ms: i64, max_bytes: usize) -> Option<Bound<'py, PyBytes>> {
        match py.detach(|| self.inner.read(max_bytes, millis(timeout_ms))) {
            ReadOutcome::Data(d) => Some(PyBytes::new(py, &d)),
            ReadOutcome::Timeout => Some(PyBytes::new(py, b"")),
            ReadOutcome::Eof => None,
        }
    }

    /// Queue `data` (str or bytes) for the program. Never blocks; raises SessionClosed after exit.
    fn write(&self, data: &Bound<'_, PyAny>) -> PyResult<()> {
        let bytes = as_bytes(data)?;
        self.inner.write(&bytes).map_err(to_py)
    }

    fn resize(&self, cols: i64, rows: i64) -> PyResult<()> {
        self.inner.resize(dim(cols), dim(rows)).map_err(to_py)
    }

    /// Current (cols, rows) of the pseudo terminal, or None when closed.
    #[getter]
    fn size(&self) -> Option<(u16, u16)> {
        self.inner.size()
    }

    fn is_alive(&self) -> bool {
        self.inner.is_alive()
    }

    /// Exit code once the program ended (None while running, or when killed by a signal).
    #[getter]
    fn exit_code(&self) -> Option<u32> {
        self.inner.exit_info().and_then(|i| i.code)
    }

    /// Unix: name of the signal that ended the program.
    #[getter]
    fn exit_signal(&self) -> Option<String> {
        self.inner.exit_info().and_then(|i| i.signal)
    }

    /// Wait up to `timeout_ms` for the program to exit; returns True when it has.
    #[pyo3(signature = (timeout_ms=0))]
    fn wait(&self, py: Python<'_>, timeout_ms: i64) -> bool {
        py.detach(|| self.inner.wait(millis(timeout_ms)).is_some())
    }

    fn kill(&self) -> PyResult<()> {
        self.inner.kill().map_err(to_py)
    }

    /// Kill the program and free the PTY and threads. Returns True when everything stopped within
    /// `timeout_ms`. Safe to call more than once.
    #[pyo3(signature = (timeout_ms=3000))]
    fn close(&self, py: Python<'_>, timeout_ms: i64) -> bool {
        py.detach(|| self.inner.close(millis(timeout_ms)))
    }

    fn __enter__(slf: Py<Self>) -> Py<Self> {
        slf
    }

    fn __exit__(&self, py: Python<'_>, _t: Py<PyAny>, _v: Py<PyAny>, _tb: Py<PyAny>) -> bool {
        py.detach(|| self.inner.close(Duration::from_secs(3)));
        false
    }
}

/// Headless VT emulator (alacritty_terminal): feed program output, read back the screen.
#[pyclass(module = "termora_engine", name = "Emulator")]
struct PyEmulator {
    inner: Emulator,
}

#[pymethods]
impl PyEmulator {
    #[new]
    #[pyo3(signature = (cols=80, rows=24, scrollback=5000))]
    fn new(cols: i64, rows: i64, scrollback: usize) -> Self {
        Self {
            inner: Emulator::new(dim(cols), dim(rows), scrollback),
        }
    }

    /// Parse output (str or bytes). Returns events as (kind, value) tuples:
    /// ("reply", text to write back to the program), ("title", t), ("reset_title", ""), ("bell", "").
    fn feed(&mut self, data: &Bound<'_, PyAny>) -> PyResult<Vec<(&'static str, String)>> {
        let bytes = as_bytes(data)?;
        Ok(self
            .inner
            .feed(&bytes)
            .into_iter()
            .map(|e| match e {
                EmulatorEvent::Reply(s) => ("reply", s),
                EmulatorEvent::Title(t) => ("title", t),
                EmulatorEvent::ResetTitle => ("reset_title", String::new()),
                EmulatorEvent::Bell => ("bell", String::new()),
            })
            .collect())
    }

    fn resize(&mut self, cols: i64, rows: i64) {
        self.inner.resize(dim(cols), dim(rows));
    }

    #[getter]
    fn columns(&self) -> usize {
        self.inner.columns()
    }
    #[getter]
    fn rows(&self) -> usize {
        self.inner.rows()
    }
    #[getter]
    fn history_size(&self) -> usize {
        self.inner.history_size()
    }
    /// (column, row) of the cursor on the visible screen.
    #[getter]
    fn cursor(&self) -> (usize, usize) {
        self.inner.cursor()
    }
    #[getter]
    fn cursor_visible(&self) -> bool {
        self.inner.cursor_visible()
    }
    #[getter]
    fn alt_screen(&self) -> bool {
        self.inner.alt_screen()
    }
    #[getter]
    fn app_cursor(&self) -> bool {
        self.inner.app_cursor()
    }
    #[getter]
    fn bracketed_paste(&self) -> bool {
        self.inner.bracketed_paste()
    }
    #[getter]
    fn mouse_reporting(&self) -> bool {
        self.inner.mouse_reporting()
    }
    #[getter]
    fn sgr_mouse(&self) -> bool {
        self.inner.sgr_mouse()
    }

    /// Text of a line: 0..rows-1 is the screen, negative numbers reach into scrollback.
    fn line_text(&self, line: i32) -> String {
        self.inner.line_text(line)
    }

    /// One (text, fg, bg, flags) tuple per column; flags: 1 bold, 2 italic, 4 underline, 8 reverse,
    /// 16 strikethrough, 32 dim. A wide character's second column has text "".
    fn line_cells(&self, line: i32) -> Vec<(String, String, String, u8)> {
        self.inner.line_cells(line)
    }

    fn screen_text(&self) -> String {
        self.inner.screen_text()
    }

    /// Styled runs of a line: (col, width, text, fg, bg, bold, italic, underline, reverse,
    /// strikethrough, dim). Colours use pyte names ("default", "red", "brightbrown", "rrggbb").
    #[allow(clippy::type_complexity)]
    fn line_runs(
        &self,
        line: i32,
    ) -> Vec<(usize, usize, String, String, String, bool, bool, bool, bool, bool, bool)> {
        self.inner
            .line_runs(line)
            .into_iter()
            .map(|r| {
                (
                    r.col, r.width, r.text, r.fg, r.bg, r.bold, r.italic, r.underline, r.reverse,
                    r.strikethrough, r.dim,
                )
            })
            .collect()
    }
}

/// Static facts about the engine (no process is started).
#[pyfunction]
fn health_check(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("version", terminal_core::VERSION)?;
    d.set_item("platform", std::env::consts::OS)?;
    d.set_item("arch", std::env::consts::ARCH)?;
    d.set_item("pty", if cfg!(windows) { "conpty" } else { "openpty" })?;
    d.set_item("emulator", "alacritty_terminal")?;
    d.set_item("ssh", cfg!(feature = "ssh"))?;
    Ok(d)
}

#[pyfunction]
fn version() -> &'static str {
    terminal_core::VERSION
}

#[pymodule]
fn termora_engine(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", terminal_core::VERSION)?;
    m.add_class::<PyPtySession>()?;
    m.add_class::<PyEmulator>()?;
    m.add_function(wrap_pyfunction!(health_check, m)?)?;
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add("TerminalEngineError", m.py().get_type::<TerminalEngineError>())?;
    m.add("SpawnError", m.py().get_type::<SpawnError>())?;
    m.add("SessionClosed", m.py().get_type::<SessionClosed>())?;
    #[cfg(feature = "ssh")]
    ssh::register(m)?;
    Ok(())
}
