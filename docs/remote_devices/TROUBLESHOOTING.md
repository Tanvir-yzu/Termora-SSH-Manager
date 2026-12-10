# Remote Devices — troubleshooting

Termora's log (`%LOCALAPPDATA%\Termora\logs`) records adb calls (redacted) and errors. History → Activity shows
device connects, disconnects, installs and deletions.

## “ADB (Android Platform Tools) is not installed”
Settings → Remote Devices → **Install missing tools with winget**, or choose `adb.exe` with **Browse…**.
Android Studio users: the SDK in `%LOCALAPPDATA%\Android\Sdk` is found automatically.

## The phone does not appear (USB)
1. Is **USB debugging** on? (Developer options; see INSTALLATION.md.)
2. Use a **data** cable and a direct USB port (not a hub).
3. Pull down the notification shade: set the USB mode to **File transfer** — some phones only enable
   debugging in that mode.
4. Windows Device Manager shows a yellow “Android” device → install the OEM USB driver
   (https://developer.android.com/studio/run/oem-usb).
5. Click **Refresh**. Still nothing: run `tools\check_environment.bat`.

## “Unauthorized”
Unlock the phone and accept **Allow USB debugging?**. No prompt? Developer options → **Revoke USB debugging
authorizations**, unplug, plug in again.

## “Offline”
Unplug and reconnect, or toggle USB debugging off/on. If it persists, card → **Retry**.

## Devices keep disappearing / “ADB problem: The ADB server could not be started”
Another program runs a different adb version (Android Studio, phone suites, emulators, old scrcpy). They kill
each other's server on port 5037. Point every tool at the same adb, or close the other program. In Termora,
set the same `adb.exe` in Settings → Remote Devices.

## The status shows “ADB ready · adb.exe” instead of “server socket”
Termora talks to the ADB server directly when it can. “adb.exe” means the socket shortcut is off
(Settings → Remote Devices) or a custom/test adb is in use — everything still works, just with one adb
process per scan. A firewall product that blocks loopback connections to port 5037 also causes this.

## Screen windows open on top of each other / off-screen
Turn off *Place several screen windows side by side* in Settings (mixed-DPI multi-monitor setups).

## Wi-Fi pairing fails
* **“wrong pairing code”** — the code expires when the pairing dialog closes; open it again and use the new code.
* **“Could not reach the pairing port”** — use the IP:port shown *inside* the pairing dialog, not the main
  screen's. Phone and PC must be on the same network; guest networks and VPNs (e.g. a TUN VPN on the PC)
  often block it — disconnect the VPN or add a bypass for the local network.

## Wi-Fi connect fails
* **“pair it first”** — pair once with the code (Connect Wi-Fi → Pair with code).
* **“Connection refused … the port changed”** — Android picks a new port every time Wireless debugging is
  switched on. Use the current *IP address & Port* from the phone.
* **“The device did not answer”** — different network, firewall, or the phone's Wi-Fi went to sleep.
* A remembered device does not come back after restart: its port changed — click **Connect** on the card;
  Termora opens the Connect tab with the address pre-filled.

## Screen mirroring
* **“scrcpy was not found”** — install it (Settings → Remote Devices) or choose `scrcpy.exe`.
* **“could not find the device”** — the device disconnected or is unauthorized.
* No sound — audio needs Android 11+; turn *Forward audio* off for older devices.
* Mouse/keyboard do not work (Xiaomi) — enable **USB debugging (Security settings)**.
* Black window on some phones with DRM content (banking apps, Netflix): Android blocks capture; expected.
* Slow / laggy: lower *Maximum size* (e.g. 1280 px) and *Video bit rate* in Settings.

## Files
* **“Android does not allow access to /data/…”** — app-private storage is protected on unrooted phones.
  Use `/sdcard` (shared storage).
* **Permission denied / read-only** on upload — choose a folder in `/sdcard`.
* A cancelled upload removes the partial file on the phone; a cancelled download removes the partial file
  on the PC (only if it did not exist before).

## APK install
The result line explains common failures. *Blocked on the phone*: allow **Install via USB** in Developer
options and accept the prompt on the device. *Signature conflict*: uninstall the installed app first.

## Screen recording
* *“This device has no screenrecord tool”* — some TV / Wear OS builds lack it; use the scrcpy screen instead.
* The video is black — the app on screen is DRM-protected (Android blocks capture).
* It stops after 3 minutes — Android's `screenrecord` limit. Start a new recording.
* If Termora is closed while recording, it stops the recording and saves what was captured.

## Automation
* *“folder … does not exist”* when running — a path in a step was moved or deleted; edit the step.
* A device shows *skipped / Device not connected* — it was in the task's list but not connected at run time.
* A run shows *interrupted* — Termora was closed or crashed during the run.

## Rotation does not change anything
Some launchers and apps lock their own orientation. Choose *Auto-rotate* to give control back to the phone.

## Logcat stops with “device disconnected”
The device dropped off; reconnect it and press **Start** again.

## Manual hardware checklist
Automated tests use a fake adb. `tests/android/test_real_device.py` covers the non-destructive part on a real
phone (listing via the ADB socket, info, file round trip, screenshot/logcat/info automation, recording) — it
passed on a Xiaomi Civi 4 Pro (Android 16) on 2026-12-10. These still need a real phone by hand:

- [ ] USB: plug in → *Unauthorized* → accept → *Connected* with battery / Android version
- [ ] Two USB phones at once; unplug one during a file transfer → error, other keeps working
- [ ] Wi-Fi: pair with code → connect → card shows Wi-Fi; restart Termora → auto-reconnect
- [ ] Wi-Fi: wrong pairing code → readable error
- [ ] Screen: open, control with mouse/keyboard, clipboard both ways, audio (Android 11+), Alt+F, close
- [ ] Files: upload a folder, download a large file with progress, cancel, delete with confirmation
- [ ] APK: install on two devices, uninstall
- [ ] ADB Shell tab and Logcat (filter, pause, export)
- [ ] Switch to Wi-Fi (tcpip) on an Android 10 or older device, then *Close network ADB port*
- [ ] Two screens at once open side by side; unplug a mirrored phone and plug it back within 2 min → reopens
- [ ] Closing a screen with "turn screen off" enabled turns the phone's screen back on (graceful close)
- [ ] Dual-pane drag-and-drop both ways; conflict dialog (keep both / replace / skip); pause queue
- [ ] "ADB ready · server socket" shown with a real adb
