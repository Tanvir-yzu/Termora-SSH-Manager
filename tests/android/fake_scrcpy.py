"""Fake scrcpy: records its arguments and the ADB variable, then runs until killed.

``FAKE_ADB_DIR/scrcpy_mode``: "fail" → exits at once with a scrcpy-style error.
"""
import json
import os
import sys
import time
from pathlib import Path

base = Path(os.environ["FAKE_ADB_DIR"])
with (base / "scrcpy_calls.log").open("a", encoding="utf-8") as f:     # closed (flushed) before any kill
    f.write(json.dumps({"argv": sys.argv[1:], "ADB": os.environ.get("ADB", "")}) + "\n")
mode = (base / "scrcpy_mode").read_text().strip() if (base / "scrcpy_mode").exists() else ""
if "--version" in sys.argv:
    print("scrcpy 3.1 <https://github.com/Genymobile/scrcpy>")
    sys.exit(0)
if mode == "fail":
    sys.stderr.write("INFO: scrcpy 3.1\nERROR: Could not find any ADB device\n")
    sys.exit(1)
if mode == "inject":                     # mirroring works, but the phone refuses input (Xiaomi)
    sys.stderr.write("INFO: scrcpy 3.1\nERROR: Could not inject input event: java.lang.SecurityException: "
                     "Injecting input events requires the caller to have the INJECT_EVENTS permission.\n")
    sys.stderr.flush()
    while True:
        time.sleep(0.2)
if mode == "disconnect":                 # runs a while, then the device "drops off"
    time.sleep(3.5)
    sys.stderr.write("INFO: scrcpy 3.1\nERROR: Device disconnected\n")
    sys.exit(1)
while True:
    time.sleep(0.2)
