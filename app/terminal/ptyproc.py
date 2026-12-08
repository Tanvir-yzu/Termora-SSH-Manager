"""The pseudo-terminal process class for this platform.

* Windows: ``winpty.PtyProcess`` (pywinpty, ConPTY).
* Linux / macOS: ``ptyprocess.PtyProcessUnicode`` - the same API (pywinpty copied it), so callers use
  ``spawn(argv, cwd=, env=, dimensions=(rows, cols))``, ``read``/``write`` text, ``isalive()``,
  ``exitstatus``, ``setwinsize(rows, cols)`` and ``terminate(force=True)`` on both.

Imported lazily by callers so a missing backend only breaks terminals, not the whole app.
"""
from __future__ import annotations

import sys

if sys.platform == "win32":
    from winpty import PtyProcess  # noqa: F401
else:
    from ptyprocess import PtyProcessUnicode as _Unicode

    class PtyProcess(_Unicode):  # type: ignore[no-redef]
        """``ptyprocess`` with UTF-8 decoding that never fails on stray bytes from a program."""

        def __init__(self, pid, fd, encoding="utf-8", codec_errors="replace"):
            super().__init__(pid, fd, encoding=encoding, codec_errors=codec_errors)
