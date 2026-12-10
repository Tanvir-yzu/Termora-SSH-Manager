"""Automation Center: reusable, user-defined device tasks.

A task is an ordered list of steps run on the target devices (one device after another, steps in
order). Rules:

* tasks only run when the user clicks *Run* — there is no scheduler and nothing runs silently;
* shell commands and destructive steps (uninstall, reboot) are listed and must be confirmed before
  every run (:func:`confirmation_items`);
* every value is validated when the task is saved *and* again at run time (paths, packages, commands);
* cancellation is checked between steps and passed into long steps (commands, installs, transfers);
* a ``connect`` step runs once, before the per-device steps, and adds the connected device to the targets.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.android.adb import (AdbError, safe_local_name, split_address, validate_package, validate_remote_path)
from app.core.errors import ValidationError
from app.database.db import Database, now_iso

log = logging.getLogger(__name__)

# type: (label, parameters {name: (kind, default, label)}, per_device, destructive)
STEP_TYPES: dict[str, dict[str, Any]] = {
    "connect": {"label": "Connect a Wi-Fi device", "per_device": False, "destructive": False,
                "params": {"address": ("address", "", "IP address & port")}},
    "shell": {"label": "Run an ADB shell command", "per_device": True, "destructive": True,
              "params": {"command": ("command", "", "Shell command (runs on the device)")}},
    "install_apk": {"label": "Install an APK", "per_device": True, "destructive": False,
                    "params": {"apk": ("file", "", "APK file"), "replace": ("bool", True, "Replace if installed")}},
    "uninstall": {"label": "Uninstall an app", "per_device": True, "destructive": True,
                  "params": {"package": ("package", "", "Package name")}},
    "push": {"label": "Copy a file to the device", "per_device": True, "destructive": False,
             "params": {"local": ("path", "", "File or folder on this PC"),
                        "remote_folder": ("remote", "/sdcard/Download", "Device folder")}},
    "pull": {"label": "Copy a file from the device", "per_device": True, "destructive": False,
             "params": {"remote": ("remote", "/sdcard/Download/", "Device file or folder"),
                        "local_folder": ("folder", "", "PC folder")}},
    "screenshot": {"label": "Capture a screenshot", "per_device": True, "destructive": False,
                   "params": {"folder": ("folder", "", "PC folder")}},
    "info": {"label": "Collect device information", "per_device": True, "destructive": False,
             "params": {"folder": ("folder", "", "PC folder")}},
    "logcat": {"label": "Export logcat", "per_device": True, "destructive": False,
               "params": {"folder": ("folder", "", "PC folder"), "lines": ("int", 5000, "Last lines")}},
    "wait": {"label": "Wait", "per_device": True, "destructive": False,
             "params": {"seconds": ("int", 5, "Seconds")}},
    "reboot": {"label": "Reboot the device", "per_device": True, "destructive": True, "params": {}},
    "disconnect": {"label": "Disconnect (Wi-Fi devices)", "per_device": True, "destructive": False, "params": {}},
}

OK, FAILED, SKIPPED, CANCELLED = "ok", "failed", "skipped", "cancelled"


@dataclass
class Step:
    type: str
    params: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return STEP_TYPES.get(self.type, {}).get("label", self.type)

    def summary(self) -> str:
        p = self.params
        detail = {"connect": p.get("address"), "shell": p.get("command"), "install_apk": Path(p.get("apk", "")).name,
                  "uninstall": p.get("package"), "push": f"{Path(p.get('local', '')).name} → {p.get('remote_folder')}",
                  "pull": f"{p.get('remote')} → {p.get('local_folder')}", "screenshot": p.get("folder"),
                  "info": p.get("folder"), "logcat": f"{p.get('lines')} lines → {p.get('folder')}",
                  "wait": f"{p.get('seconds')} s"}.get(self.type)
        return f"{self.label}: {detail}" if detail else self.label


@dataclass
class Task:
    name: str
    description: str = ""
    steps: list[Step] = field(default_factory=list)
    targets: dict = field(default_factory=lambda: {"mode": "selected", "serials": []})
    continue_on_error: bool = False
    id: int | None = None
    created_at: str = ""
    updated_at: str = ""

    def to_json(self) -> tuple[str, str]:
        steps = json.dumps([{"type": s.type, "params": s.params} for s in self.steps])
        targets = json.dumps({**self.targets, "continue_on_error": self.continue_on_error})
        return steps, targets


@dataclass
class StepResult:
    serial: str
    device: str
    step: int
    type: str
    status: str
    message: str = ""
    elapsed: float = 0.0
    output: str = ""          # file written / command output (truncated)

    def to_dict(self) -> dict:
        return self.__dict__.copy()


# ------------------------------------------------------------------------------------------------ validation
def validate_step(step: Step, at_run: bool = False) -> None:
    spec = STEP_TYPES.get(step.type)
    if spec is None:
        raise ValidationError(f"Unknown step type '{step.type}'.")
    p = step.params
    for name, (kind, _default, label) in spec["params"].items():
        v = p.get(name)
        if kind in ("address", "command", "file", "package", "path", "remote", "folder") and not str(v or "").strip():
            raise ValidationError(f"{step.label}: “{label}” is required.")
        if kind == "address":
            split_address(str(v))
        elif kind == "command":
            if any(c in str(v) for c in "\x00\r\n"):
                raise ValidationError("Shell commands must be a single line.")
            if len(str(v)) > 2000:
                raise ValidationError("Shell command is too long.")
        elif kind == "package":
            validate_package(str(v))
        elif kind == "remote":
            validate_remote_path(str(v))
        elif kind in ("file", "path", "folder"):
            path = Path(str(v)).expanduser()
            if not path.is_absolute():
                raise ValidationError(f"{step.label}: “{label}” must be a full path.")
            if at_run:
                if kind == "folder" and not path.is_dir():
                    raise ValidationError(f"{step.label}: folder {path} does not exist.")
                if kind in ("file", "path") and not path.exists():
                    raise ValidationError(f"{step.label}: {path} does not exist.")
            if kind == "file" and step.type == "install_apk" and path.suffix.lower() != ".apk":
                raise ValidationError("The APK file must end with .apk.")
        elif kind == "int":
            try:
                n = int(v)
            except (TypeError, ValueError):
                raise ValidationError(f"{step.label}: “{label}” must be a number.") from None
            if step.type == "wait" and not 0 <= n <= 3600:
                raise ValidationError("Wait must be between 0 and 3600 seconds.")
            if step.type == "logcat" and not 1 <= n <= 100000:
                raise ValidationError("Logcat lines must be between 1 and 100000.")


def validate_task(task: Task, at_run: bool = False) -> None:
    if not task.name.strip():
        raise ValidationError("Give the task a name.")
    if not task.steps:
        raise ValidationError("Add at least one step.")
    for s in task.steps:
        validate_step(s, at_run)
    mode = task.targets.get("mode")
    if mode not in ("selected", "all_connected"):
        raise ValidationError("Choose the target devices.")
    if mode == "selected" and not task.targets.get("serials") and not any(s.type == "connect" for s in task.steps):
        raise ValidationError("Select at least one target device.")


def confirmation_items(task: Task) -> list[str]:
    """Steps the user must explicitly approve before each run (exact commands are shown)."""
    out = []
    for s in task.steps:
        if s.type == "shell":
            out.append(f"Run on each device:  {s.params.get('command', '')}")
        elif STEP_TYPES.get(s.type, {}).get("destructive"):
            out.append(s.summary())
    return out


# ------------------------------------------------------------------------------------------------ storage
@dataclass
class RunRecord:
    id: int
    task_id: int | None
    task_name: str
    status: str
    started_at: str
    finished_at: str | None
    summary: str
    log: list[dict]


class AutomationRepository:
    def __init__(self, db: Database):
        self.db = db

    def save(self, task: Task) -> Task:
        validate_task(task)
        steps, targets = task.to_json()
        ts = now_iso()
        if task.id is None:
            cur = self.db.execute("INSERT INTO automation_tasks (name, description, steps, targets, created_at, "
                                  "updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                                  (task.name.strip()[:120], task.description.strip()[:1000], steps, targets, ts, ts))
            task.id = int(cur.lastrowid)
        else:
            self.db.execute("UPDATE automation_tasks SET name = ?, description = ?, steps = ?, targets = ?, "
                            "updated_at = ? WHERE id = ?",
                            (task.name.strip()[:120], task.description.strip()[:1000], steps, targets, ts, task.id))
        return self.get(task.id)  # type: ignore[return-value]

    def get(self, task_id: int) -> Task | None:
        row = self.db.query_one("SELECT * FROM automation_tasks WHERE id = ?", (task_id,))
        return _task(row) if row else None

    def list(self) -> list[Task]:
        return [_task(r) for r in self.db.query("SELECT * FROM automation_tasks ORDER BY name COLLATE NOCASE, id")]

    def delete(self, task_id: int) -> None:
        self.db.execute("DELETE FROM automation_tasks WHERE id = ?", (task_id,))

    def start_run(self, task: Task) -> int:
        cur = self.db.execute("INSERT INTO automation_runs (task_id, task_name, status, started_at) VALUES (?, ?, ?, ?)",
                              (task.id, task.name, "running", now_iso()))
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, summary: str, results: list[StepResult]) -> None:
        self.db.execute("UPDATE automation_runs SET status = ?, finished_at = ?, summary = ?, log = ? WHERE id = ?",
                        (status, now_iso(), summary[:500], json.dumps([r.to_dict() for r in results])[:500000],
                         run_id))

    def runs(self, limit: int = 200, task_id: int | None = None) -> list[RunRecord]:
        if task_id:
            rows = self.db.query("SELECT * FROM automation_runs WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                                 (task_id, limit))
        else:
            rows = self.db.query("SELECT * FROM automation_runs ORDER BY id DESC LIMIT ?", (limit,))
        out = []
        for r in rows:
            try:
                log_items = json.loads(r["log"] or "[]")
            except ValueError:
                log_items = []
            out.append(RunRecord(r["id"], r["task_id"], r["task_name"], r["status"], r["started_at"],
                                 r["finished_at"], r["summary"], log_items))
        return out

    def clear_runs(self) -> None:
        self.db.execute("DELETE FROM automation_runs")

    def mark_interrupted(self) -> None:
        """Runs left "running" by a crash or forced exit are closed as interrupted at start-up."""
        self.db.execute("UPDATE automation_runs SET status = 'interrupted', finished_at = ? WHERE status = 'running'",
                        (now_iso(),))


def _task(row) -> Task:
    try:
        steps = [Step(s["type"], dict(s.get("params") or {})) for s in json.loads(row["steps"] or "[]")]
    except (ValueError, KeyError, TypeError):
        steps = []
    try:
        targets = json.loads(row["targets"] or "{}")
    except ValueError:
        targets = {}
    cont = bool(targets.pop("continue_on_error", False))
    targets.setdefault("mode", "selected")
    targets.setdefault("serials", [])
    return Task(row["name"], row["description"], steps, targets, cont, row["id"], row["created_at"], row["updated_at"])


# ------------------------------------------------------------------------------------------------ engine
class AutomationRunner:
    """Executes a task (blocking; call through ``run_task``). ``progress`` receives StepResult objects."""

    def __init__(self, manager, devices_lookup: Callable[[], dict[str, str]]):
        self.manager = manager                    # AndroidManager
        self.devices_lookup = devices_lookup      # → {serial: display name} of connected devices

    def run(self, task: Task, *, progress: Callable[[Any], None] | None = None,
            cancel_event: threading.Event | None = None) -> list[StepResult]:
        validate_task(task, at_run=True)
        cancel_event = cancel_event or threading.Event()
        results: list[StepResult] = []

        def report(r: StepResult) -> None:
            results.append(r)
            if progress:
                progress(r)

        connected = self.devices_lookup()
        targets = list(connected) if task.targets.get("mode") == "all_connected" else \
            [s for s in task.targets.get("serials", [])]
        # global connect steps first
        for i, s in enumerate(task.steps):
            if s.type != "connect":
                continue
            if cancel_event.is_set():
                break
            t0 = time.monotonic()
            host, port = split_address(s.params["address"])
            try:
                serial = self.manager.devices.connect(host, port)
                if serial not in targets:
                    targets.append(serial)
                connected.setdefault(serial, serial)
                report(StepResult(serial, serial, i, s.type, OK, f"Connected {serial}", time.monotonic() - t0))
            except Exception as e:  # noqa: BLE001
                report(StepResult(f"{host}:{port}", f"{host}:{port}", i, s.type, FAILED, _msg(e), time.monotonic() - t0))
                if not task.continue_on_error:
                    return results
        per_device = [(i, s) for i, s in enumerate(task.steps) if s.type != "connect"]
        if per_device and not targets:
            report(StepResult("", "", 0, "", FAILED, "No target device is connected."))
            return results
        for serial in targets:
            name = connected.get(serial, serial)
            if serial not in connected:
                for i, s in per_device:
                    report(StepResult(serial, name, i, s.type, SKIPPED, "Device not connected"))
                continue
            failed = False
            for i, s in per_device:
                if cancel_event.is_set():
                    report(StepResult(serial, name, i, s.type, CANCELLED, "Cancelled"))
                    continue
                if failed and not task.continue_on_error:
                    report(StepResult(serial, name, i, s.type, SKIPPED, "Skipped after an earlier failure"))
                    continue
                t0 = time.monotonic()
                try:
                    msg, output = self._step(s, serial, name, cancel_event)
                    report(StepResult(serial, name, i, s.type, OK, msg, time.monotonic() - t0, output[:4000]))
                except Exception as e:  # noqa: BLE001 - reported per step
                    cancelled = isinstance(e, AdbError) and e.kind == AdbError.CANCELLED
                    report(StepResult(serial, name, i, s.type, CANCELLED if cancelled else FAILED, _msg(e),
                                      time.monotonic() - t0))
                    failed = True
        return results

    def _step(self, s: Step, serial: str, name: str, cancel: threading.Event) -> tuple[str, str]:
        m, p = self.manager, s.params
        if s.type == "shell":
            r = m.adb.run(["shell", p["command"]], serial, timeout=300, cancel_event=cancel)
            if r.cancelled:
                raise AdbError("Cancelled", AdbError.CANCELLED)
            out = (r.stdout + r.stderr).strip()
            if r.returncode != 0:
                raise AdbError(f"Exit code {r.returncode}: {out.splitlines()[-1] if out else 'failed'}")
            return f"Command finished ({len(out.splitlines())} line(s) of output)", out
        if s.type == "install_apk":
            return m.apps.install(serial, p["apk"], replace=bool(p.get("replace", True)), cancel_event=cancel), ""
        if s.type == "uninstall":
            return m.apps.uninstall(serial, p["package"]), ""
        if s.type == "push":
            path = m.files.push(serial, p["local"], p["remote_folder"], cancel_event=cancel)
            return f"Copied to {path}", path
        if s.type == "pull":
            folder = Path(p["local_folder"]) / safe_local_name(name)
            folder.mkdir(parents=True, exist_ok=True)
            path = m.files.pull(serial, p["remote"], str(folder), cancel_event=cancel)
            return f"Saved {path}", path
        if s.type == "screenshot":
            from app.android.media import capture_screenshot
            path = capture_screenshot(m.devices, serial, name, Path(p["folder"]))
            try:
                m.repo.log_media(serial, name, "screenshot", str(path), path.stat().st_size)
            except Exception:  # noqa: BLE001
                pass
            return f"Saved {path.name}", str(path)
        if s.type == "info":
            info = m.devices.info(serial)
            path = Path(p["folder"]) / safe_local_name(f"DeviceInfo_{name}_{time.strftime('%Y%m%d-%H%M%S')}.json")
            path.write_text(json.dumps({"serial": serial, **info.__dict__}, indent=2), encoding="utf-8")
            return f"Saved {path.name}", str(path)
        if s.type == "logcat":
            text = m.devices.logcat_dump(serial, int(p.get("lines") or 5000))
            path = Path(p["folder"]) / safe_local_name(f"Logcat_{name}_{time.strftime('%Y%m%d-%H%M%S')}.txt")
            path.write_text(text, encoding="utf-8")
            return f"Saved {len(text.splitlines())} lines to {path.name}", str(path)
        if s.type == "wait":
            if cancel.wait(int(p.get("seconds") or 0)):
                raise AdbError("Cancelled", AdbError.CANCELLED)
            return f"Waited {p.get('seconds')} s", ""
        if s.type == "reboot":
            m.devices.reboot(serial)
            return "Reboot requested", ""
        if s.type == "disconnect":
            from app.android.parsers import connection_type
            if connection_type(serial) != "wifi":
                return "USB device: nothing to disconnect", ""
            m.devices.disconnect(serial)
            return "Disconnected", ""
        raise ValidationError(f"Unknown step type '{s.type}'.")


def summarize(results: list[StepResult]) -> tuple[str, str]:
    """(status, one-line summary) for a run."""
    ok = sum(1 for r in results if r.status == OK)
    bad = sum(1 for r in results if r.status == FAILED)
    cancelled = any(r.status == CANCELLED for r in results)
    skipped = sum(1 for r in results if r.status == SKIPPED)
    status = "cancelled" if cancelled else ("failed" if bad and not ok else "partial" if bad else "success")
    devices = len({r.serial for r in results if r.serial})
    return status, f"{ok} step(s) succeeded, {bad} failed, {skipped} skipped on {devices} device(s)"


def _msg(e: BaseException) -> str:
    return getattr(e, "user_message", "") or str(e) or type(e).__name__
