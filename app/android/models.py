"""Plain data types for Android devices, files, packages and log lines."""
from __future__ import annotations

from dataclasses import dataclass, field

# ADB transport states (``adb devices`` second column).
READY = "device"
UNAUTHORIZED = "unauthorized"
OFFLINE = "offline"
AUTHORIZING = "authorizing"
NO_PERMISSIONS = "no permissions"
SAVED = "saved"            # Termora-only: a remembered Wi-Fi device that is not connected now

USB, WIFI, EMULATOR = "usb", "wifi", "emulator"

STATE_TEXT = {
    READY: "Connected",
    UNAUTHORIZED: "Unauthorized",
    OFFLINE: "Offline",
    AUTHORIZING: "Authorizing…",
    NO_PERMISSIONS: "No permission",
    SAVED: "Not connected",
    "recovery": "Recovery mode",
    "sideload": "Sideload mode",
    "bootloader": "Bootloader",
    "host": "Host",
}

STATE_HELP = {
    UNAUTHORIZED: "Unlock the phone and accept the “Allow USB debugging?” prompt. "
                  "Tick “Always allow from this computer” to skip it next time.",
    OFFLINE: "ADB sees the device but it does not answer. Unplug and reconnect the cable, or toggle "
             "USB debugging off and on.",
    AUTHORIZING: "Waiting for the phone to finish authorization…",
    NO_PERMISSIONS: "Windows has no permission to talk to this device. Install the OEM USB driver.",
    SAVED: "This Wi-Fi device was paired before but is not connected now.",
}


@dataclass
class DeviceInfo:
    """Properties read from a connected device. ``None``/empty means "could not be retrieved"."""
    manufacturer: str = ""
    brand: str = ""
    model: str = ""
    device_name: str = ""          # Settings → About phone → Device name
    android_version: str = ""
    sdk: int | None = None
    security_patch: str = ""
    abi: str = ""
    build_id: str = ""
    battery_level: int | None = None
    battery_status: str = ""       # Charging / Discharging / Full / Not charging
    battery_temp_c: float | None = None
    powered_by: str = ""           # AC / USB / Wireless
    resolution: str = ""           # e.g. 1080x2400
    density: int | None = None
    storage_total_kb: int | None = None
    storage_free_kb: int | None = None
    wifi_ip: str = ""
    mem_total_kb: int | None = None
    mem_available_kb: int | None = None

    @property
    def display_name(self) -> str:
        if self.device_name:
            return self.device_name
        maker = self.manufacturer.strip().title() if self.manufacturer else ""
        if self.model and maker and not self.model.lower().startswith(maker.lower()):
            return f"{maker} {self.model}"
        return self.model or maker


@dataclass
class AndroidDevice:
    serial: str
    state: str
    connection: str                # usb | wifi | emulator
    model: str = ""                # from ``adb devices -l`` (underscores replaced)
    product: str = ""
    device: str = ""
    transport_id: str = ""
    usb_port: str = ""
    info: DeviceInfo | None = None
    connected_since: float | None = None   # monotonic time ADB first reported the device ready
    nickname: str = ""             # user-chosen name (saved devices)
    address: str = ""              # host:port for Wi-Fi devices
    last_seen: str = ""            # ISO time Termora last saw it connected (remembered devices)
    favorite: bool = False
    tags: list[str] = field(default_factory=list)
    group_name: str = ""
    profile: dict = field(default_factory=dict)    # per-device setting overrides

    @property
    def ready(self) -> bool:
        return self.state == READY

    @property
    def name(self) -> str:
        if self.nickname:
            return self.nickname
        if self.info and self.info.display_name:
            return self.info.display_name
        return self.model or self.serial

    @property
    def state_text(self) -> str:
        return STATE_TEXT.get(self.state, self.state.capitalize())

    @property
    def connection_text(self) -> str:
        return {USB: "USB", WIFI: "Wi-Fi", EMULATOR: "Emulator"}.get(self.connection, self.connection)


@dataclass
class RemoteEntry:
    name: str
    path: str
    is_dir: bool
    size: int | None = None
    modified: str = ""
    permissions: str = ""
    is_link: bool = False
    link_target: str = ""


@dataclass
class PackageInfo:
    name: str
    apk_path: str = ""
    system: bool = False
    version_name: str = ""
    version_code: str = ""
    first_install: str = ""
    last_update: str = ""
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class LogEntry:
    date: str
    time: str
    pid: str
    tid: str
    level: str                     # V D I W E F (A)
    tag: str
    message: str

    @property
    def text(self) -> str:
        return f"{self.date} {self.time} {self.pid:>5} {self.tid:>5} {self.level} {self.tag}: {self.message}"


@dataclass
class WirelessService:
    """An mDNS advertisement found by ``adb mdns services``."""
    name: str
    kind: str                      # pairing | connect
    host: str
    port: int

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"
