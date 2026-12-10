# Remote Devices — architecture

Remote Devices is a module of the existing PySide6 application. It reuses the app's process helper, thread
pool, SQLite database, settings, event bus, terminal, theme and widgets; nothing else was replaced.

```
app/android/                     no Qt widgets; services are plain, blocking, unit-tested
  models.py        AndroidDevice, DeviceInfo, RemoteEntry, PackageInfo, LogEntry, WirelessService
  parsers.py       pure parsers for adb output (devices -l, getprop, dumpsys battery, wm, df, ls -la,
                   pm, install/pair/connect results, logcat threadtime, mdns)
  adb.py           Adb runner + validation (serial, host:port, pairing code, package, remote path,
                   sh_quote) + AdbError classification (missing, device gone, unauthorized, offline,
                   timeout, server, cancelled)
  tools.py         locate adb / scrcpy, read versions, validate user-chosen executables
  devices.py       DeviceService: list, info, pair, connect, disconnect, mdns, tcpip, reboot, screenshot
  files.py         DeviceFileService: list, size, mkdir, delete, push/pull with progress + cancel
  apps.py          ApkService: install (replace/downgrade), uninstall, packages, details
  repository.py    AndroidDeviceRepository: remembered devices + transfer history (migration v7)
  server.py        AdbServer: ADB host-protocol client over 127.0.0.1:5037 (device list + shell without
                   launching adb.exe); DeviceService falls back to adb.exe, which also starts the server
  transfers.py     TransferQueue: per-device concurrency, queue pause, cancel, retry, history
  automation.py    Task/Step model, validation, confirmation list, AutomationRepository, AutomationRunner
  media.py         ScreenRecorder (screenrecord → SIGINT → pull → delete temp) and screenshot capture
  notifications.py NotificationCenter (stored notifications, unread count, toasts per category)
  manager.py       AndroidManager: the adb executable + services, rebuilt when the path changes
  monitor.py       DeviceMonitor (QObject): polling, info refresh, Wi-Fi auto-reconnect with back-off
  logcat.py        LogcatStream (QObject): reader thread → queue → 150 ms batched GUI delivery
  scrcpy.py        ScrcpyManager (QObject): one scrcpy process per device, watched, cleaned up

app/ui/pages/devices_page.py     dashboard (stats, filter, cards) + device workspace; owns the shared
                                 TransferQueue, ScrcpyManager and ScreenRecorder
app/ui/pages/device_monitor_page.py, transfers_page.py, media_page.py, automation_page.py,
             notifications_page.py   the other DEVICES pages (+ sidebar bell)
app/ui/components/android/       device_card, wifi_dialog, info/files/apps/logcat panels, settings_panel
app/terminal/profiles.py         TerminalProfile kind "adb" (+ serial) → Terminal page "Android:" tabs
```

`AppContext` owns `android_repo` and `android` (the manager). `MainWindow` adds the *DEVICES* sidebar
section (with `devices:all|usb|wifi` filter shortcuts) and starts the monitor 0.8 s after start-up when
*auto-detect* is on.

## Threads and the GUI

* Every adb call runs in the shared `QThreadPool` through `run_task`; results come back on the GUI thread and
  are dropped if the receiving widget was destroyed.
* `DeviceMonitor` polls the device list (default every 2 s), never overlapping polls. With a real adb it
  asks the ADB server directly over its loopback socket (`host:devices-l`) — no process launch per scan;
  device information also goes through the socket (`host:transport` + `shell:`). If the server is not
  running, `adb.exe devices -l` is used once, which starts it. Remembered devices are read once per scan.
* Battery/storage refresh runs only while the Remote Devices page is visible; a new device is read once.
* The device workspace (Overview / Files / Apps / Logcat) is built on first use (≈60 ms off start-up).
* Skeleton placeholders share one animation timer, which stops when none is visible.
* Device information is fetched with **one** `adb shell` round trip per refresh (a constant script with
  section markers: getprop, battery, wm size/density, df, device name, wlan0 address).
* Long-running processes (logcat, push/pull, scrcpy) are started with `Popen`, assigned to Termora's
  Windows Job Object (they cannot outlive Termora) and terminated on stop / page shutdown.

## Connection state

ADB is the only source of truth. A device is **connected** only in the `device` state. `unauthorized`,
`offline`, `authorizing`, `no permissions` are displayed as such, without device data or actions. If adb
itself fails, the device list is emptied (no device can be confirmed) and an error banner appears. Remembered
Wi-Fi devices that adb does not report are shown as **Not connected** (`saved`), never as connected.

Wi-Fi reconnect: for remembered Wi-Fi devices with auto-reconnect on, `adb connect last_address` is retried
with exponential back-off (5 s → 300 s). A manual *Disconnect* turns auto-reconnect off for that device.

## Security

* **No shell on the PC.** Every adb invocation is an argument list (`app.core.process`, `shell=False`,
  `CREATE_NO_WINDOW`), with timeouts that kill the process.
* **Validated inputs.** Serials (`[A-Za-z0-9._:\-\[\]%@]`, no leading `-`), hosts (shared validator),
  ports, 6-digit pairing codes, package names, absolute remote paths without NUL/CR/LF.
* **Device shell quoting.** Values that reach `adb shell` are single-quoted with `sh_quote` (`'` → `'\''`);
  a file called `a'; rm -rf /sdcard; '` stays a file name (covered by a test).
* **Pairing code never on a command line.** `adb pair host:port` reads it from stdin, so it does not appear
  in the process list or logs (covered by a test).
* **Android authorization is never bypassed.** USB needs the RSA prompt; Wi-Fi needs pairing. Termora never
  touches `adbkey`; it only stores non-secret metadata (serial, nickname, model, last Wi-Fi address).
* **Path normalisation.** Device paths are normalised before any check (`/sdcard/../system` → `/system`);
  a fixed list of system and storage roots can never be deleted or renamed.
* **Download names are chosen by Termora, not the device.** Names with `\ / : * ? " < > |`, control
  characters, trailing dots or reserved names (`CON`, `NUL`…) are made safe, the target must stay inside the
  chosen folder, and a folder download is refused if anything inside has such a name (prevents path
  traversal on Windows). Local paths are fully resolved before reaching adb.
* **Network mode.** `adb tcpip` asks for confirmation with a security note and can be undone (`adb usb`,
  *Close network ADB port*). `adb connect`/`pair` to a public IP requires an explicit confirmation.
* **Graceful process shutdown.** scrcpy windows get WM_CLOSE first (3 s), then terminate; every process is
  in the Job Object. The socket client only connects to 127.0.0.1 and caps responses at 32 MiB.
* **Setup script.** A portable Platform-Tools download is checked for a valid Authenticode signature
  (Google LLC); temporary archives are deleted after extraction.
* **Destructive actions confirm first:** delete files, uninstall, reboot, forget device, clear device log,
  switch to tcpip. Top-level storage folders (`/`, `/sdcard`, `/data`, `/system`, …) are refused outright.
* The ADB shell is an explicit, user-typed interactive session, labelled as running on the phone.
* The winget installer runs only after a confirmation and in a visible console window.

## Storage

Migration **v9** (reversible, SQLite ≥ 3.35 for `DROP COLUMN`) adds the device-profile columns
`favorite`, `tags` (JSON), `group_name`, `settings` (JSON, validated per-device overrides) to `android_devices`
and the tables `android_device_groups`, `android_installs` (installation log), `android_media`
(screenshots / recordings), `automation_tasks`, `automation_runs` (status, summary, per-step JSON log) and
`notifications`. `Database.transaction()` is re-entrant: nested blocks join the outer transaction, so a
dialog can save several profile fields atomically.

Screen recording stops `screenrecord` with SIGINT selected by `/proc/<pid>/cmdline` (`pkill -f <path>` also
matched the shell running it and killed itself — found on a real Xiaomi device), then pulls the MP4 and deletes
the temporary `/sdcard/Download/.termora_rec_*.mp4`.

Migration **v8** adds `android_events(serial, device_name, connection, event, detail, created_at)` —
the connection history (connected / disconnected / unauthorized), pruned with the transfer history.

Migration **v7** (`app/database/db.py`, reversible):

* `android_devices(serial PK, nickname, manufacturer, model, android_version, connection, last_address,
  auto_reconnect, first_seen, last_seen)`
* `android_transfers(id, serial, device_name, direction, local_path, remote_path, size, status, message,
  created_at)` — pruned after `adb_transfer_retention_days`.

Settings keys start with `adb_` and `scrcpy_` (`SettingsRepository.DEFAULTS`).

## Tests

`tests/android/` — no hardware required:

* `fake_adb.py` is a stand-in adb with the same command line and output formats, driven by a JSON state file
  (devices, Wi-Fi endpoints, pairing dialogs, storage directories, packages, failure modes);
  `fake_scrcpy.py` records its arguments and the `ADB` variable.
* `test_parsers.py` uses output captured from real devices; `test_services.py` and `test_devices_gui.py`
  cover the 14 scenarios of the test plan (no device, USB ×1/×n, unauthorized, Wi-Fi pair/connect ×n,
  invalid code, Wi-Fi loss, unplug during use, files, APK, screen, adb failure, restart + reconnect, terminal).

Real-hardware checks still have to be done by hand — see the checklist in
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#manual-hardware-checklist).
