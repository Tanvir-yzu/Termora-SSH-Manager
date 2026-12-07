"""Entry point for the bundled ``termora-askpass.exe`` console helper (see app/security/askpass.py)."""
import sys

from app.security.askpass import main

if __name__ == "__main__":
    sys.exit(main())
