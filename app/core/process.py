"""Safe subprocess helpers.

Rules enforced here:
* arguments are always a ``list[str]`` -> never ``shell=True``
* no console window flashes on Windows
* timeouts kill the whole process
* command lines are logged only after redaction
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Mapping, Sequence

from app.core.logging_setup import redact

log = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class ProcessResult:
    args: list[str]
    returncode: int
    stdout: str
    stderr: str
    elapsed: float
    timed_out: bool = False
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.cancelled


def _check_args(args: Sequence[str]) -> list[str]:
    if isinstance(args, (str, bytes)):
        raise TypeError("process arguments must be a sequence, never a shell string")
    out = [str(a) for a in args]
    for a in out:
        if "\x00" in a:
            raise ValueError("NUL byte in process argument")
    return out


def build_env(extra: Mapping[str, str] | None = None, remove: Sequence[str] = ()) -> dict[str, str]:
    env = dict(os.environ)
    for k in remove:
        env.pop(k, None)
    if extra:
        env.update({k: str(v) for k, v in extra.items()})
    return env


def run(args: Sequence[str], *, timeout: float = 30.0, env: Mapping[str, str] | None = None,
        input_text: str | None = None, cancel_event: threading.Event | None = None,
        cwd: str | None = None) -> ProcessResult:
    """Run a process to completion, capturing text output.

    ``cancel_event`` allows another thread to abort the process early.
    """
    argv = _check_args(args)
    log.debug("exec: %s", redact(subprocess.list2cmdline(argv)))
    start = time.monotonic()
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=dict(env) if env is not None else None,
        cwd=cwd,
        creationflags=CREATE_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    timed_out = cancelled = False
    deadline = start + timeout
    stdout = stderr = ""
    pending_input = input_text
    while True:
        slice_timeout = 0.2
        try:
            out, err = proc.communicate(input=pending_input, timeout=slice_timeout)
            stdout += out or ""
            stderr += err or ""
            break
        except subprocess.TimeoutExpired:
            pending_input = None  # input is delivered on the first call only
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
            elif time.monotonic() >= deadline:
                timed_out = True
            else:
                continue
            terminate(proc)
            try:
                out, err = proc.communicate(timeout=5)
                stdout += out or ""
                stderr += err or ""
            except Exception:  # pragma: no cover
                pass
            break
    elapsed = time.monotonic() - start
    rc = proc.returncode if proc.returncode is not None else -1
    return ProcessResult(argv, rc, stdout, stderr, elapsed, timed_out, cancelled)


def terminate(proc: subprocess.Popen) -> None:
    """Terminate a process, escalating to kill."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:  # pragma: no cover
            pass
