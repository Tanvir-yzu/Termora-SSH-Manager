"""Deep health checks: start one short real PTY session per engine and check its output.

Run off the GUI thread (they take ~0.1-1 s). Also used by ``Termora.exe --self-test-engines``.
"""
from __future__ import annotations

import logging
import os
import sys
import time

log = logging.getLogger(__name__)
MARKER = "termora-engine-selftest"


def _argv() -> list[str]:
    if sys.platform == "win32":
        comspec = os.environ.get("ComSpec") or r"C:\Windows\System32\cmd.exe"
        return [comspec, "/d", "/c", f"echo {MARKER}"]
    return ["/bin/sh", "-c", f"echo {MARKER}"]


def _env() -> dict[str, str]:
    from app.terminal.profiles import local_environment

    return local_environment()


def run_rust_self_test(module, timeout: float = 10.0) -> tuple[bool, str]:
    start = time.monotonic()
    try:
        s = module.PtySession(_argv(), env=_env(), cols=80, rows=24)
    except Exception as e:  # noqa: BLE001
        return False, f"Could not start a test process: {e}"
    out = []
    try:
        while time.monotonic() - start < timeout:
            chunk = s.read(100)
            if chunk is None:
                break
            out.append(chunk)
        s.wait(2000)
        code = s.exit_code
    finally:
        s.close(2000)
    text = "".join(out)
    ms = (time.monotonic() - start) * 1000
    if MARKER in text and code == 0:
        return True, f"Self-test passed ({ms:.0f} ms)."
    return False, f"Self-test failed (exit code {code}, marker {'found' if MARKER in text else 'missing'})."


def run_python_self_test(timeout: float = 10.0) -> tuple[bool, str]:
    from app.terminal.ptyproc import PtyProcess

    start = time.monotonic()
    try:
        proc = PtyProcess.spawn(_argv(), env=_env(), dimensions=(24, 80))
    except Exception as e:  # noqa: BLE001
        return False, f"Could not start a test process: {e}"
    out = []
    try:
        while time.monotonic() - start < timeout:
            try:
                out.append(proc.read(65536))
            except EOFError:
                break
            if MARKER in "".join(out) and not proc.isalive():
                break
    finally:
        try:
            proc.terminate(force=True)
        except Exception as e:  # noqa: BLE001 - the test process may already be gone
            log.debug("self-test cleanup: %s", e)
    ms = (time.monotonic() - start) * 1000
    if MARKER in "".join(out):
        return True, f"Self-test passed ({ms:.0f} ms)."
    return False, "Self-test failed (marker missing)."
