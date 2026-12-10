"""Parsers for ``adb`` output. Pure functions: no processes, no Qt (unit-tested with real samples)."""
from __future__ import annotations

import re

from app.android.models import (EMULATOR, USB, WIFI, AndroidDevice, DeviceInfo, LogEntry, PackageInfo,
                                RemoteEntry, WirelessService)

# ---------------------------------------------------------------------------------------------- devices

_DEVICE_LINE = re.compile(r"^(\S+)\s+(device|unauthorized|offline|authorizing|recovery|sideload|bootloader|host|"
                          r"no permissions|connecting|unknown)(?:\s+(.*))?$")


def connection_type(serial: str) -> str:
    if serial.startswith("emulator-"):
        return EMULATOR
    if "._adb-tls-connect._tcp" in serial or re.match(r"^\[?[0-9A-Fa-f:.]+\]?:\d+$", serial) or \
            re.match(r"^[A-Za-z0-9.\-]+:\d+$", serial):
        return WIFI
    return USB


def parse_devices(text: str) -> list[AndroidDevice]:
    """``adb devices -l`` → devices. Unknown lines (daemon start messages) are ignored."""
    out: list[AndroidDevice] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("List of devices", "*", "adb server", "error:")):
            continue
        m = _DEVICE_LINE.match(line)
        if not m:
            continue
        serial, state, rest = m.group(1), m.group(2), m.group(3) or ""
        if state == "no permissions":
            rest = re.sub(r"^\(.*?\)\s*", "", rest)  # Linux: "(user in plugdev group…); see [url]"
        fields: dict[str, str] = {}
        for tok in rest.split():
            if ":" in tok:
                k, _, v = tok.partition(":")
                fields[k] = v
        dev = AndroidDevice(serial=serial, state=state, connection=connection_type(serial),
                            model=fields.get("model", "").replace("_", " "),
                            product=fields.get("product", ""), device=fields.get("device", ""),
                            transport_id=fields.get("transport_id", ""), usb_port=fields.get("usb", ""))
        if dev.connection == WIFI and re.match(r".+:\d+$", serial):
            dev.address = serial
        out.append(dev)
    return out


# ---------------------------------------------------------------------------------------------- info
# One shell round trip collects everything (the script is constant: no user input is interpolated).
SECTION = "__TERMORA_SECTION__"
INFO_SCRIPT = (f"getprop; echo {SECTION}; dumpsys battery; echo {SECTION}; wm size; wm density; "
               f"echo {SECTION}; df -k /data; echo {SECTION}; settings get global device_name; "
               f"echo {SECTION}; ip -f inet addr show wlan0; echo {SECTION}; head -n 3 /proc/meminfo")

_PROP = re.compile(r"^\[([^\]]+)\]:\s*\[(.*)\]$")


def parse_getprop(text: str) -> dict[str, str]:
    props: dict[str, str] = {}
    for line in text.splitlines():
        m = _PROP.match(line.strip())
        if m:
            props[m.group(1)] = m.group(2)
    return props


_BATTERY_STATUS = {"1": "Unknown", "2": "Charging", "3": "Discharging", "4": "Not charging", "5": "Full"}


def parse_battery(text: str, info: DeviceInfo) -> None:
    vals: dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            k, _, v = line.strip().partition(":")
            vals[k.strip().lower()] = v.strip()
    level, scale = vals.get("level"), vals.get("scale") or "100"
    if level and level.lstrip("-").isdigit():
        try:
            info.battery_level = max(0, min(100, round(int(level) * 100 / max(1, int(scale)))))
        except ValueError:
            info.battery_level = None
    info.battery_status = _BATTERY_STATUS.get(vals.get("status", ""), "")
    temp = vals.get("temperature", "")
    if temp.lstrip("-").isdigit():
        info.battery_temp_c = int(temp) / 10
    for key, label in (("ac powered", "AC"), ("usb powered", "USB"), ("wireless powered", "Wireless")):
        if vals.get(key) == "true":
            info.powered_by = label
            break


def parse_wm(text: str, info: DeviceInfo) -> None:
    size = re.search(r"Override size:\s*(\d+x\d+)", text) or re.search(r"Physical size:\s*(\d+x\d+)", text)
    if size:
        info.resolution = size.group(1)
    dens = re.search(r"Override density:\s*(\d+)", text) or re.search(r"Physical density:\s*(\d+)", text)
    if dens:
        info.density = int(dens.group(1))


def parse_df(text: str) -> tuple[int | None, int | None]:
    """``df -k /data`` → (total KiB, available KiB)."""
    for line in text.splitlines()[1:]:
        parts = line.split()
        nums = [p for p in parts if p.isdigit()]
        if len(nums) >= 3:
            return int(nums[0]), int(nums[2])
    return None, None


def parse_info(text: str) -> DeviceInfo:
    parts = text.split(SECTION)
    parts += [""] * (7 - len(parts))
    props = parse_getprop(parts[0])
    info = DeviceInfo(
        manufacturer=props.get("ro.product.manufacturer", ""),
        brand=props.get("ro.product.brand", ""),
        model=props.get("ro.product.model", ""),
        android_version=props.get("ro.build.version.release", ""),
        security_patch=props.get("ro.build.version.security_patch", ""),
        abi=props.get("ro.product.cpu.abi", ""),
        build_id=props.get("ro.build.display.id", ""),
    )
    sdk = props.get("ro.build.version.sdk", "")
    info.sdk = int(sdk) if sdk.isdigit() else None
    parse_battery(parts[1], info)
    parse_wm(parts[2], info)
    info.storage_total_kb, info.storage_free_kb = parse_df(parts[3])
    name = parts[4].strip()
    if name and name != "null" and "\n" not in name:
        info.device_name = name
    ip = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", parts[5])
    if ip:
        info.wifi_ip = ip.group(1)
    info.mem_total_kb, info.mem_available_kb = parse_meminfo(parts[6])
    return info


def parse_meminfo(text: str) -> tuple[int | None, int | None]:
    """``/proc/meminfo`` → (MemTotal KiB, MemAvailable KiB); MemFree when MemAvailable is missing."""
    vals: dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^(\w+):\s+(\d+)\s*kB", line.strip())
        if m:
            vals[m.group(1)] = int(m.group(2))
    total = vals.get("MemTotal")
    avail = vals.get("MemAvailable", vals.get("MemFree"))
    return total, avail


# ---------------------------------------------------------------------------------------------- files
_LS = re.compile(r"^([\-dlcbps][rwxsStT\-]{9}[.+@]?)\s+(\d+)\s+(\S+)\s+(\S+)\s+(?:(\d+),\s*)?(\d+)?\s*"
                 r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?: [+-]\d{4})?)\s(.+)$")


def parse_ls(text: str, folder: str) -> list[RemoteEntry]:
    """toybox ``ls -la`` → entries ("." / ".." and "total" lines skipped)."""
    base = folder.rstrip("/") or ""
    out: list[RemoteEntry] = []
    for line in text.splitlines():
        m = _LS.match(line.rstrip("\r"))
        if not m:
            continue
        perms, size, stamp, name = m.group(1), m.group(6), m.group(7), m.group(8)
        link_target = ""
        is_link = perms.startswith("l")
        if is_link and " -> " in name:
            name, _, link_target = name.partition(" -> ")
        if name in (".", ".."):
            continue
        is_dir = perms.startswith("d")
        if is_link and link_target.endswith("/"):
            is_dir = True
        out.append(RemoteEntry(name=name, path=f"{base}/{name}", is_dir=is_dir,
                               size=None if is_dir or size is None else int(size),
                               modified=stamp[:16], permissions=perms[:10], is_link=is_link,
                               link_target=link_target))
    out.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return out


# ---------------------------------------------------------------------------------------------- packages
def parse_packages(text: str, system: bool = False) -> list[PackageInfo]:
    """``pm list packages -f`` → packages (``package:/path/base.apk=com.name``)."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("package:"):
            continue
        body = line[len("package:"):]
        path, sep, name = body.rpartition("=")
        if not sep:
            path, name = "", body
        out.append(PackageInfo(name=name, apk_path=path, system=system))
    out.sort(key=lambda p: p.name)
    return out


def parse_package_details(text: str, pkg: PackageInfo) -> PackageInfo:
    for key, attr in (("versionName", "version_name"), ("versionCode", "version_code"),
                      ("firstInstallTime", "first_install"), ("lastUpdateTime", "last_update")):
        m = re.search(rf"{key}=(\S+(?: \S+)?)", text)
        if m:
            val = m.group(1)
            if key == "versionCode":
                val = val.split()[0]
            elif key == "versionName":
                val = val.split()[0]
            setattr(pkg, attr, val)
    m = re.search(r"targetSdk=(\d+)", text)
    if m:
        pkg.extra["Target SDK"] = m.group(1)
    m = re.search(r"minSdk=(\d+)", text)
    if m:
        pkg.extra["Min SDK"] = m.group(1)
    return pkg


def install_result(text: str) -> tuple[bool, str]:
    """``adb install`` output → (ok, message)."""
    if re.search(r"^\s*Success\s*$", text, re.M):
        return True, "Installed successfully"
    m = re.search(r"Failure \[([^\]]+)\]", text)
    if m:
        return False, explain_install_failure(m.group(1))
    m = re.search(r"(?:adb: |error: )(.+)", text)
    return False, (m.group(1).strip() if m else (text.strip().splitlines() or ["Installation failed"])[-1])


_INSTALL_HINTS = {
    "INSTALL_FAILED_VERSION_DOWNGRADE": "A newer version is already installed. Uninstall it first.",
    "INSTALL_FAILED_UPDATE_INCOMPATIBLE": "An app with the same name but a different signature is installed. "
                                          "Uninstall it first.",
    "INSTALL_FAILED_INSUFFICIENT_STORAGE": "Not enough free storage on the device.",
    "INSTALL_FAILED_INVALID_APK": "The file is not a valid APK.",
    "INSTALL_PARSE_FAILED_NOT_APK": "The file is not a valid APK.",
    "INSTALL_FAILED_OLDER_SDK": "This app needs a newer Android version than the device has.",
    "INSTALL_FAILED_NO_MATCHING_ABIS": "The app was not built for this device's CPU type.",
    "INSTALL_FAILED_USER_RESTRICTED": "Installation was blocked on the phone. Allow “Install via USB” "
                                      "(Developer options) and accept the prompt on the device.",
    "INSTALL_FAILED_ALREADY_EXISTS": "The app is already installed.",
    "INSTALL_FAILED_TEST_ONLY": "This is a test-only APK.",
}


def explain_install_failure(code: str) -> str:
    key = code.split(":")[0].strip()
    hint = _INSTALL_HINTS.get(key)
    return f"{hint} ({key})" if hint else code


# ---------------------------------------------------------------------------------------------- logcat
_LOGCAT = re.compile(r"^(\d\d-\d\d)\s+(\d\d:\d\d:\d\d\.\d+)\s+(\d+)\s+(\d+)\s+([VDIWEFAS])\s+(.*?)\s*:\s(.*)$")
_LOGCAT_EMPTY = re.compile(r"^(\d\d-\d\d)\s+(\d\d:\d\d:\d\d\.\d+)\s+(\d+)\s+(\d+)\s+([VDIWEFAS])\s+(.*?)\s*:?$")
LEVELS = "VDIWEF"


def parse_logcat_line(line: str) -> LogEntry | None:
    line = line.rstrip("\r\n")
    m = _LOGCAT.match(line) or _LOGCAT_EMPTY.match(line)
    if not m:
        return None
    g = m.groups()
    level = "F" if g[4] == "A" else g[4]
    return LogEntry(g[0], g[1], g[2], g[3], level, g[5].strip(), g[6] if len(g) > 6 else "")


# ---------------------------------------------------------------------------------------------- wireless
def pair_result(text: str) -> tuple[bool, str]:
    if "Successfully paired" in text:
        m = re.search(r"Successfully paired to (\S+)", text)
        return True, f"Paired with {m.group(1)}" if m else "Paired"
    low = text.lower()
    if "wrong password" in low or "protocol fault" in low or "failed:" in low:
        return False, "Pairing failed: wrong pairing code, or the pairing dialog on the phone was closed."
    if "unable to start pairing" in low or "connection refused" in low or "cannot connect" in low:
        return False, "Could not reach the pairing port. Check the IP address and port shown under " \
                      "“Pair device with pairing code”, and that both devices are on the same network."
    return False, (text.strip().splitlines() or ["Pairing failed"])[-1]


def connect_result(text: str) -> tuple[bool, str]:
    low = text.lower()
    if low.startswith("connected to") or "\nconnected to" in low or "already connected" in low:
        return True, text.strip().splitlines()[0]
    if "failed to authenticate" in low:
        return False, "The device refused the connection: pair it first (Wireless debugging → " \
                      "Pair device with pairing code), or accept the prompt on the phone."
    if "refused" in low or "actively refused" in low:
        return False, "Connection refused. Wireless debugging may be off, or the port changed " \
                      "(Android picks a new port each time Wireless debugging is turned on)."
    if "timed out" in low or "no route" in low or "unreachable" in low or "10060" in low:
        return False, "The device did not answer. Check that the phone and this PC are on the same Wi-Fi network."
    return False, (text.strip().splitlines() or ["Connection failed"])[-1]


def parse_mdns(text: str) -> list[WirelessService]:
    out = []
    for line in text.splitlines():
        m = re.match(r"^(\S+)\s+_adb-tls-(pairing|connect)\._tcp\.?\s+(\S+):(\d+)\s*$", line.strip())
        if m:
            out.append(WirelessService(m.group(1), m.group(2), m.group(3), int(m.group(4))))
    return out


def parse_wlan_ip(text: str) -> str:
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", text)
    return m.group(1) if m else ""
