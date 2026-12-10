"""Persistence for remembered Android devices and the file-transfer history (SQLite, migration v7).

Only non-secret metadata is stored: serial, user nickname, model, last Wi-Fi address. The ADB
authorization keys stay where ADB keeps them (``%USERPROFILE%\\.android\\adbkey``) and are never
copied or read by Termora.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.android.models import AndroidDevice
from app.database.db import Database, now_iso


@dataclass
class SavedDevice:
    serial: str
    nickname: str = ""
    manufacturer: str = ""
    model: str = ""
    android_version: str = ""
    connection: str = "usb"
    last_address: str = ""
    auto_reconnect: bool = True
    first_seen: str = ""
    last_seen: str = ""
    favorite: bool = False
    tags: list[str] = field(default_factory=list)
    group_name: str = ""
    settings: dict = field(default_factory=dict)     # per-device overrides (see DEVICE_SETTING_KEYS)


# Per-device overrides of global settings. Missing key = use the global setting.
DEVICE_SETTING_KEYS = {
    "scrcpy_max_size": int, "scrcpy_bitrate_mbps": int, "scrcpy_max_fps": int, "scrcpy_audio": bool,
    "scrcpy_stay_awake": bool, "scrcpy_turn_screen_off": bool, "scrcpy_show_touches": bool,
    "scrcpy_always_on_top": bool, "adb_remote_start_dir": str,
}


def clean_tags(tags) -> list[str]:
    out: list[str] = []
    for t in tags or []:
        t = " ".join(str(t).split())[:32]
        if t and t.lower() not in (x.lower() for x in out):
            out.append(t)
    return out[:20]


def clean_device_settings(values: dict) -> dict:
    out = {}
    for k, v in (values or {}).items():
        typ = DEVICE_SETTING_KEYS.get(k)
        if typ is None or v is None:
            continue
        try:
            out[k] = typ(v) if typ is not bool else bool(v)
        except (TypeError, ValueError):
            continue
    if "adb_remote_start_dir" in out:
        from app.android.adb import validate_remote_path
        out["adb_remote_start_dir"] = validate_remote_path(out["adb_remote_start_dir"])
    return out


@dataclass
class InstallRecord:
    id: int
    serial: str
    device_name: str
    apk_path: str
    package: str
    action: str
    status: str
    message: str
    created_at: str


@dataclass
class MediaRecord:
    id: int
    serial: str
    device_name: str
    kind: str
    path: str
    size: int | None
    duration: float | None
    created_at: str


@dataclass
class TransferRecord:
    id: int
    serial: str
    device_name: str
    direction: str
    local_path: str
    remote_path: str
    size: int | None
    status: str
    message: str
    created_at: str


@dataclass
class ConnectionEvent:
    id: int
    serial: str
    device_name: str
    connection: str
    event: str            # connected | disconnected | unauthorized | paired | wifi-connected | wifi-disconnected
    detail: str
    created_at: str


class AndroidDeviceRepository:
    def __init__(self, db: Database):
        self.db = db

    # -- devices --------------------------------------------------------------------------------------------
    def remember(self, dev: AndroidDevice) -> None:
        """Insert or update a device that ADB reported as connected (authorized)."""
        info = dev.info
        ts = now_iso()
        self.db.execute(
            "INSERT INTO android_devices (serial, manufacturer, model, android_version, connection, last_address, "
            "first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(serial) DO UPDATE SET "
            "manufacturer = CASE WHEN excluded.manufacturer != '' THEN excluded.manufacturer ELSE manufacturer END, "
            "model = CASE WHEN excluded.model != '' THEN excluded.model ELSE model END, "
            "android_version = CASE WHEN excluded.android_version != '' THEN excluded.android_version "
            "ELSE android_version END, "
            "connection = excluded.connection, "
            "last_address = CASE WHEN excluded.last_address != '' THEN excluded.last_address ELSE last_address END, "
            "last_seen = excluded.last_seen",
            (dev.serial, info.manufacturer if info else "", (info.model if info else "") or dev.model,
             info.android_version if info else "", dev.connection, dev.address, ts, ts))

    def get(self, serial: str) -> SavedDevice | None:
        row = self.db.query_one("SELECT * FROM android_devices WHERE serial = ?", (serial,))
        return _saved(row) if row else None

    def list(self) -> list[SavedDevice]:
        return [_saved(r) for r in self.db.query("SELECT * FROM android_devices ORDER BY last_seen DESC")]

    def wifi_devices(self) -> list[SavedDevice]:
        return [d for d in self.list() if d.connection == "wifi" and d.last_address]

    def set_nickname(self, serial: str, nickname: str) -> None:
        self.db.execute("UPDATE android_devices SET nickname = ? WHERE serial = ?", (nickname.strip()[:80], serial))

    def set_auto_reconnect(self, serial: str, on: bool) -> None:
        self.db.execute("UPDATE android_devices SET auto_reconnect = ? WHERE serial = ?", (int(on), serial))

    def forget(self, serial: str) -> None:
        self.db.execute("DELETE FROM android_devices WHERE serial = ?", (serial,))

    # -- profile (migration v9) -----------------------------------------------------------------------------
    def ensure(self, dev: AndroidDevice) -> None:
        """Make sure a row exists (profile edits on a device whose info was not read yet)."""
        if self.get(dev.serial) is None:
            self.remember(dev)

    def set_favorite(self, serial: str, on: bool) -> None:
        self.db.execute("UPDATE android_devices SET favorite = ? WHERE serial = ?", (int(on), serial))

    def set_tags(self, serial: str, tags) -> list[str]:
        tags = clean_tags(tags)
        self.db.execute("UPDATE android_devices SET tags = ? WHERE serial = ?", (json.dumps(tags), serial))
        return tags

    def set_group(self, serial: str, group: str) -> None:
        group = " ".join(group.split())[:48]
        with self.db.transaction():
            if group:
                self.db.execute("INSERT OR IGNORE INTO android_device_groups (name, created_at) VALUES (?, ?)",
                                (group, now_iso()))
            self.db.execute("UPDATE android_devices SET group_name = ? WHERE serial = ?", (group, serial))

    def set_device_settings(self, serial: str, values: dict) -> dict:
        values = clean_device_settings(values)
        self.db.execute("UPDATE android_devices SET settings = ? WHERE serial = ?", (json.dumps(values), serial))
        return values

    def groups(self) -> list[str]:
        rows = self.db.query("SELECT name FROM android_device_groups UNION SELECT group_name FROM android_devices "
                             "WHERE group_name != '' ORDER BY 1 COLLATE NOCASE")
        return [r[0] for r in rows]

    def delete_group(self, name: str) -> None:
        with self.db.transaction():
            self.db.execute("UPDATE android_devices SET group_name = '' WHERE group_name = ?", (name,))
            self.db.execute("DELETE FROM android_device_groups WHERE name = ?", (name,))

    def all_tags(self) -> list[str]:
        seen: dict[str, str] = {}
        for d in self.list():
            for t in d.tags:
                seen.setdefault(t.lower(), t)
        return sorted(seen.values(), key=str.lower)

    # -- install history ------------------------------------------------------------------------------------
    def log_install(self, serial: str, device_name: str, action: str, status: str, message: str = "",
                    apk_path: str = "", package: str = "") -> None:
        self.db.execute(
            "INSERT INTO android_installs (serial, device_name, apk_path, package, action, status, message, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (serial, device_name[:120], apk_path, package, action, status, message[:500], now_iso()))

    def installs(self, limit: int = 300) -> list[InstallRecord]:
        rows = self.db.query("SELECT * FROM android_installs ORDER BY id DESC LIMIT ?", (limit,))
        return [InstallRecord(**{k: r[k] for k in r.keys()}) for r in rows]

    def clear_installs(self) -> None:
        self.db.execute("DELETE FROM android_installs")

    # -- media history --------------------------------------------------------------------------------------
    def log_media(self, serial: str, device_name: str, kind: str, path: str, size: int | None = None,
                  duration: float | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO android_media (serial, device_name, kind, path, size, duration, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", (serial, device_name[:120], kind, path, size, duration, now_iso()))
        return int(cur.lastrowid or 0)

    def media(self, serial: str | None = None, kind: str | None = None, limit: int = 500) -> list[MediaRecord]:
        sql, args = "SELECT * FROM android_media WHERE 1=1", []
        if serial:
            sql += " AND serial = ?"
            args.append(serial)
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        rows = self.db.query(sql + " ORDER BY id DESC LIMIT ?", (*args, limit))
        return [MediaRecord(**{k: r[k] for k in r.keys()}) for r in rows]

    def delete_media(self, media_id: int) -> None:
        self.db.execute("DELETE FROM android_media WHERE id = ?", (media_id,))

    # -- transfers ------------------------------------------------------------------------------------------
    def log_transfer(self, serial: str, device_name: str, direction: str, local_path: str, remote_path: str,
                     size: int | None, status: str, message: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO android_transfers (serial, device_name, direction, local_path, remote_path, size, status, "
            "message, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (serial, device_name, direction, local_path, remote_path, size, status, message[:500], now_iso()))
        return int(cur.lastrowid or 0)

    def transfers(self, limit: int = 200) -> list[TransferRecord]:
        rows = self.db.query("SELECT * FROM android_transfers ORDER BY id DESC LIMIT ?", (limit,))
        return [TransferRecord(**{k: r[k] for k in r.keys()}) for r in rows]

    def clear_transfers(self) -> None:
        self.db.execute("DELETE FROM android_transfers")

    # -- connection history (migration v8) ------------------------------------------------------------------
    def log_event(self, serial: str, device_name: str, connection: str, event: str, detail: str = "") -> None:
        self.db.execute(
            "INSERT INTO android_events (serial, device_name, connection, event, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)", (serial, device_name[:120], connection, event, detail[:300], now_iso()))

    def events(self, limit: int = 300, serial: str | None = None) -> list[ConnectionEvent]:
        if serial:
            rows = self.db.query("SELECT * FROM android_events WHERE serial = ? ORDER BY id DESC LIMIT ?",
                                 (serial, limit))
        else:
            rows = self.db.query("SELECT * FROM android_events ORDER BY id DESC LIMIT ?", (limit,))
        return [ConnectionEvent(**{k: r[k] for k in r.keys()}) for r in rows]

    def clear_events(self) -> None:
        self.db.execute("DELETE FROM android_events")

    def prune(self, days: int) -> None:
        cutoff = (datetime.now() - timedelta(days=max(1, days))).isoformat(timespec="seconds")
        self.db.execute("DELETE FROM android_transfers WHERE created_at < ?", (cutoff,))
        self.db.execute("DELETE FROM android_events WHERE created_at < ?", (cutoff,))
        self.db.execute("DELETE FROM android_installs WHERE created_at < ?", (cutoff,))
        self.db.execute("DELETE FROM automation_runs WHERE started_at < ?", (cutoff,))
        self.db.execute("DELETE FROM notifications WHERE created_at < ?", (cutoff,))


def _json(text, default):
    try:
        v = json.loads(text) if text else default
        return v if isinstance(v, type(default)) else default
    except ValueError:
        return default


def _saved(row) -> SavedDevice:
    keys = row.keys()
    return SavedDevice(serial=row["serial"], nickname=row["nickname"], manufacturer=row["manufacturer"],
                       model=row["model"], android_version=row["android_version"], connection=row["connection"],
                       last_address=row["last_address"], auto_reconnect=bool(row["auto_reconnect"]),
                       first_seen=row["first_seen"], last_seen=row["last_seen"],
                       favorite=bool(row["favorite"]) if "favorite" in keys else False,
                       tags=_json(row["tags"], []) if "tags" in keys else [],
                       group_name=row["group_name"] if "group_name" in keys else "",
                       settings=_json(row["settings"], {}) if "settings" in keys else {})
