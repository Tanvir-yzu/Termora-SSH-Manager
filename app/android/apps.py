"""APK installation and app listing / uninstallation over ADB."""
from __future__ import annotations

import threading
from pathlib import Path

from app.android import parsers
from app.android.adb import Adb, AdbError, sh_quote, validate_package
from app.android.models import PackageInfo
from app.core.errors import ValidationError


def validate_apk(path: str) -> Path:
    p = Path(path)
    if p.suffix.lower() != ".apk":
        raise ValidationError(f"{p.name} is not an .apk file.")
    if not p.is_file():
        raise ValidationError(f"{path} does not exist.")
    with p.open("rb") as f:
        if f.read(2) != b"PK":
            raise ValidationError(f"{p.name} is not a valid APK (not a ZIP archive).")
    return p


class ApkService:
    def __init__(self, adb: Adb):
        self.adb = adb

    def install(self, serial: str, apk: str, *, replace: bool = True, downgrade: bool = False,
                cancel_event: threading.Event | None = None) -> str:
        """Install (or update) an APK. Returns the success message; raises :class:`AdbError` on failure."""
        p = validate_apk(apk)
        args = ["install"] + (["-r"] if replace else []) + (["-d"] if downgrade else []) + [str(p)]
        r = self.adb.run(args, serial, timeout=600, cancel_event=cancel_event)
        if r.cancelled:
            raise AdbError("Installation cancelled", AdbError.CANCELLED)
        if r.timed_out:
            raise AdbError("Installation timed out. Check the phone for a confirmation prompt.", AdbError.TIMEOUT)
        ok, msg = parsers.install_result(r.stdout + "\n" + r.stderr)
        if not ok:
            from app.android.adb import classify
            low = (r.stdout + r.stderr).lower()
            if "not found" in low and "device" in low or "unauthorized" in low or "offline" in low:
                raise classify(r.stderr, r.stdout)
            raise AdbError(msg, detail=(r.stdout + r.stderr).strip())
        return msg

    def uninstall(self, serial: str, package: str, keep_data: bool = False) -> str:
        package = validate_package(package)
        r = self.adb.run(["uninstall", *(["-k"] if keep_data else []), package], serial, timeout=120)
        text = (r.stdout + r.stderr).strip()
        if "Success" in text:
            return f"Uninstalled {package}"
        if "DELETE_FAILED_INTERNAL_ERROR" in text or "not installed" in text.lower():
            raise AdbError(f"{package} could not be uninstalled (system app, or not installed for this user).",
                           detail=text)
        from app.android.adb import classify
        raise classify(r.stderr, r.stdout)

    def packages(self, serial: str, include_system: bool = False) -> list[PackageInfo]:
        user = parsers.parse_packages(self.adb.shell(serial, "pm list packages -3 -f", timeout=60))
        if not include_system:
            return user
        system = parsers.parse_packages(self.adb.shell(serial, "pm list packages -s -f", timeout=60), system=True)
        return sorted(user + system, key=lambda p: p.name)

    def details(self, serial: str, pkg: PackageInfo) -> PackageInfo:
        name = validate_package(pkg.name)
        out = self.adb.shell(serial, f"dumpsys package {sh_quote(name)}", timeout=30)
        return parsers.parse_package_details(out, pkg)
