"""Device listing, information, Wireless debugging (pair / connect / disconnect) and device actions.

All methods block (they run ``adb``): call them through ``run_task`` from the GUI.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from app.android import parsers
from app.android.adb import (Adb, AdbError, address, sh_quote, validate_pair_code, validate_port,
                             validate_serial)
from app.android.models import READY, AndroidDevice, DeviceInfo, WirelessService

log = logging.getLogger(__name__)


class DeviceService:
    """``server``: optional :class:`AdbServer` socket client. When set, device listing and the info
    shell use the running ADB server directly (no process launch); ``adb.exe`` remains the fallback
    and is used to (re)start the server."""

    def __init__(self, adb: Adb, server=None):
        self.adb = adb
        self.server = server
        self.subprocess_calls = 0          # diagnostics: how often adb.exe had to be launched

    # -- discovery ----------------------------------------------------------------------------------------
    def start_server(self) -> None:
        self.adb.check(["start-server"], timeout=30)

    def list_devices(self) -> list[AndroidDevice]:
        """Devices exactly as ADB reports them (``state == "device"`` is the only *connected* state)."""
        if self.server is not None:
            try:
                return parsers.parse_devices(self.server.devices_text())
            except ConnectionError:
                pass   # server not running yet: adb.exe below starts it
        self.subprocess_calls += 1
        return parsers.parse_devices(self.adb.check(["devices", "-l"], timeout=20))

    def info(self, serial: str, timeout: float = 20) -> DeviceInfo:
        if self.server is not None:
            try:
                return parsers.parse_info(self.server.shell(serial, parsers.INFO_SCRIPT, timeout=timeout))
            except ConnectionError:
                pass
        self.subprocess_calls += 1
        out = self.adb.shell(serial, parsers.INFO_SCRIPT, timeout=timeout)
        return parsers.parse_info(out)

    # -- wireless debugging ---------------------------------------------------------------------------------
    def pair(self, host: str, port: int | str, code: str) -> str:
        """Android 11+ pairing. The 6-digit code goes to adb's stdin prompt, never onto a command line."""
        target = address(host, port)
        code = validate_pair_code(code)
        r = self.adb.run(["pair", target], input_text=code + "\n", timeout=45)
        ok, msg = parsers.pair_result(r.stdout + "\n" + r.stderr)
        if r.timed_out:
            raise AdbError("Pairing timed out. Keep the pairing dialog open on the phone and try again.",
                           AdbError.TIMEOUT)
        if not ok:
            raise AdbError(msg, AdbError.FAILED, detail=(r.stdout + r.stderr).strip())
        return msg

    def connect(self, host: str, port: int | str, timeout: float = 25) -> str:
        target = address(host, port)
        r = self.adb.run(["connect", target], timeout=timeout)
        if r.timed_out:
            raise AdbError("The device did not answer. Check the IP address and that both are on the same "
                           "network.", AdbError.TIMEOUT)
        ok, msg = parsers.connect_result((r.stdout + "\n" + r.stderr).strip())
        if not ok:
            raise AdbError(msg, AdbError.FAILED, detail=(r.stdout + r.stderr).strip())
        return target

    def disconnect(self, serial: str) -> None:
        serial = validate_serial(serial)
        r = self.adb.run(["disconnect", serial], timeout=15)
        text = (r.stdout + r.stderr).lower()
        if r.returncode != 0 and "no such device" not in text:
            raise parsers_error(r.stdout + r.stderr)

    def mdns_services(self) -> list[WirelessService]:
        r = self.adb.run(["mdns", "services"], timeout=15)
        return parsers.parse_mdns(r.stdout)

    def enable_tcpip(self, serial: str, port: int = 5555) -> str:
        """Switch an authorized USB device to ADB over TCP and return ``ip:port`` to connect to.

        This uses ``adb tcpip`` on an already-authorized USB connection (the documented way for
        Android 10 and older); no authorization step is skipped.
        """
        port = validate_port(port)
        ip = parsers.parse_wlan_ip(self.adb.shell(serial, "ip -f inet addr show wlan0", timeout=15))
        if not ip:
            raise AdbError("The device has no Wi-Fi address. Connect it to Wi-Fi first.")
        self.adb.check(["tcpip", str(port)], serial, timeout=20)
        return f"{ip}:{port}"

    def disable_tcpip(self, serial: str) -> None:
        """``adb usb``: restart adbd in USB-only mode, closing the network port opened by ``tcpip``."""
        self.adb.check(["usb"], serial, timeout=20)

    # -- actions --------------------------------------------------------------------------------------------
    def reconnect(self, serial: str) -> None:
        self.adb.run(["reconnect"], serial, timeout=15)

    def reboot(self, serial: str, mode: str = "") -> None:
        if mode not in ("", "recovery", "bootloader"):
            raise ValueError(mode)
        self.adb.check(["reboot", *([mode] if mode else [])], serial, timeout=20)

    def screenshot(self, serial: str, dest: Path, cancel_event: threading.Event | None = None) -> Path:
        """Save a PNG screenshot (``exec-out screencap -p``, binary-safe) to ``dest``."""
        import subprocess

        from app.core import process
        argv = self.adb.argv(["exec-out", "screencap", "-p"], serial)
        r = subprocess.run(argv, capture_output=True, timeout=30, creationflags=process.CREATE_NO_WINDOW)
        if r.returncode != 0 or not r.stdout.startswith(b"\x89PNG"):
            raise parsers_error(r.stderr.decode("utf-8", "replace") or "Screenshot failed")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(r.stdout)
        return dest

    def rotate(self, serial: str, rotation: int | None) -> None:
        """Lock the screen to ``rotation`` (0/1/2/3 = 0°/90°/180°/270°), or ``None`` to restore
        auto-rotate. Uses Android's own settings (``accelerometer_rotation`` / ``user_rotation``)."""
        if rotation is None:
            self.adb.shell(serial, "settings put system accelerometer_rotation 1", timeout=15)
            return
        if rotation not in (0, 1, 2, 3):
            raise ValueError(rotation)
        self.adb.shell(serial, f"settings put system accelerometer_rotation 0; "
                               f"settings put system user_rotation {int(rotation)}", timeout=15)

    def logcat_dump(self, serial: str, lines: int = 2000) -> str:
        """The last ``lines`` log lines (``logcat -d -t N``, threadtime format)."""
        return self.adb.check(["logcat", "-d", "-v", "threadtime", "-t", str(max(1, min(int(lines), 100000)))],
                              serial, timeout=60)

    def input_control_status(self, serial: str) -> tuple[bool, str]:
        """(allowed, manufacturer). Xiaomi / Redmi / POCO (MIUI, HyperOS) ignore injected touches and keys
        unless Developer options → "USB debugging (Security settings)" is on
        (``persist.security.adbinput=1``). Other brands allow input with plain USB debugging."""
        out = self.adb.shell(serial, "getprop ro.product.manufacturer; getprop persist.security.adbinput",
                             timeout=15)
        lines = (out.replace("\r", "").split("\n") + ["", ""])[:2]
        maker, flag = lines[0].strip(), lines[1].strip()
        if maker.lower() in ("xiaomi", "redmi", "poco"):
            return flag == "1", maker
        return True, maker

    def open_developer_options(self, serial: str) -> None:
        """Show Developer options on the phone (the user changes settings there; Termora does not)."""
        self.adb.shell(serial, "am start -a android.settings.APPLICATION_DEVELOPMENT_SETTINGS", timeout=15)

    def wifi_ip(self, serial: str) -> str:
        return parsers.parse_wlan_ip(self.adb.shell(serial, "ip -f inet addr show wlan0", timeout=15))

    def getprop(self, serial: str, name: str) -> str:
        return self.adb.shell(serial, f"getprop {sh_quote(name)}", timeout=15).strip()


def parsers_error(text: str) -> AdbError:
    from app.android.adb import classify
    return classify(text)


def ready(devices: list[AndroidDevice]) -> list[AndroidDevice]:
    return [d for d in devices if d.state == READY]
