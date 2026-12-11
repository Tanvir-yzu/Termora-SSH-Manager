"""Entry point of termora-plugin-host: runs ONE plugin in its own process (see app/plugins/host/runtime.py).

Started by Termora only; it needs TERMORA_PLUGIN_* environment variables, including the launch token.
"""
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    # python -I does not put this folder on sys.path; the host needs app/plugins (standard library only)
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.plugins.host.runtime import main

if __name__ == "__main__":
    sys.exit(main())
