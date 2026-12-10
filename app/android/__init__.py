"""Android Remote Devices: ADB-based device management (USB + Wireless debugging).

Everything here talks to the official Android Debug Bridge (``adb``) and scrcpy executables through
``app.core.process`` (argument lists, never a shell). Android's own authorization (the USB debugging
RSA prompt, the Wireless debugging pairing code) is always required; nothing here bypasses it.
"""
