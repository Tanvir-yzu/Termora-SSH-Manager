# Remote Devices (Android)

Termora manages Android phones and tablets next to your SSH servers. Everything goes through the official
**Android Debug Bridge (adb)** and **scrcpy**; Android's own security prompts are always required.

Open it from the sidebar: **DEVICES → Remote Devices** (or the *All / USB / Wi-Fi Devices* shortcuts).

| You want to… | Where |
|---|---|
| See all devices, battery, Android version, connection | Remote Devices dashboard (device cards) |
| Connect over Wi-Fi | **Connect Wi-Fi** button (pair with code / connect / find on network) |
| See and control the screen | Card → **Screen** (scrcpy window: mouse, keyboard, clipboard, audio) |
| Copy files to / from the phone | Card → **Files** (drag files from Explorer onto the list to upload) |
| Install or remove apps | **Install APK** (several devices at once) or the device's **Apps** tab |
| Run shell commands on the phone | Card → ⋯ → **ADB Shell** (opens an *Android:* tab in Terminal) |
| Read device logs | Card → ⋯ → **Logcat** |
| Change paths and behaviour | **Settings → Remote Devices** |

## Pages

| Sidebar (DEVICES) | Purpose |
|---|---|
| **Remote Devices** (+ All / USB / Wi-Fi) | dashboard, device workspace (Overview · Files · Apps · Logcat) |
| **Device Monitor** | live battery, storage, memory, screen, temperature, uptime for every connected device |
| **Transfers** | the transfer queue for all devices (same queue as the Files tab) |
| **Media Studio** | screenshots and screen recordings, gallery and history per device |
| **Automation** | reusable multi-step tasks — see [AUTOMATION_GUIDE.md](AUTOMATION_GUIDE.md) |
| 🔔 (sidebar footer) | **Notifications Center** with unread count |

## Device profiles

Card → ☆ marks a **favourite** (listed first; *★ Favorites* filter). Card → ⋯ → **Device settings, tags &
group…**: name, **group** (e.g. *Lab phones*; *Group by my groups* on the dashboard), **tags** (searchable),
automatic Wi-Fi reconnect, and **per-device screen settings** (size, bit rate, fps, audio, stay awake, screen
off, show touches, on top) and start folder that override the global settings for that device only.

## Media Studio

**Screenshot** saves a PNG; **Record** starts Android's `screenrecord` (max. 3 minutes — an Android limit),
**Stop recording** ends it cleanly (the MP4 is finalised), copies it to the PC and deletes the temporary file
on the phone. Choose the destination folder at the top. The gallery shows thumbnails of screenshots and the
list of recordings, filterable per device (open, show in folder, remove, delete). Recording is also on each
card (⋯ → Record screen). Devices without `screenrecord` (some TV / Wear builds) report that clearly; DRM
content records as black.

## Rotation

Card → ⋯ → **Rotate screen**: portrait, landscape, upside down, or back to auto-rotate. This sets Android's own
rotation lock (`user_rotation`) on the device; inside a scrcpy window Alt+←/→ rotates the mirrored view.

## Notifications

Device connected / disconnected, USB authorization required, Wi-Fi pairing failed, transfers completed / failed
(one summary per batch), APK installations, recordings and automation results are stored in the Notifications
Center (filter by category, unread only, mark all read, clear). Pop-ups can be switched off or muted per
category there. Messages never contain pairing codes or file contents.

## Dashboard

* **Search** by name, model, serial, IP or Android version; **filter** All / USB / Wi-Fi (also in the
  sidebar, with counts); **sort** by status, name, recently connected or battery; **group** by status
  (Connected · Needs attention · Recently connected) or by connection — the choice is remembered.
* **Select** several connected devices (checkbox on each card, or *Select all*) for batch actions: open
  all screens, screenshots, install one APK on all of them, disconnect Wi-Fi devices.
* **Recently connected** lists phones Termora has seen before, with when they were last connected.
* **History** shows every connect, disconnect and authorization wait (kept like the transfer history).
* While the first scan runs you see skeleton cards; if ADB stops answering, an error state with *Retry*
  replaces the cards (devices are never shown as connected without ADB confirming it).

## 1. One-time setup

1. **Tools.** Settings → Remote Devices shows whether adb and scrcpy were found. If not, click
   **Install missing tools with winget** (or run `tools\install_dependencies.bat` next to `Termora.exe`).
   An existing Android Studio SDK is detected automatically. See [INSTALLATION.md](INSTALLATION.md).
2. **Developer options on the phone.** Settings → About phone → tap **Build number** seven times.

## 2. USB

1. Developer options → **USB debugging** on.
2. Plug in the cable. The phone asks **“Allow USB debugging?”** — tick *Always allow from this computer* and
   tap **Allow**.
3. The device card turns **Connected** within about two seconds.

Until you accept, the card shows **Unauthorized** with no actions and no device data: Termora only treats a
device as connected when adb reports the `device` state.

## 3. Wi-Fi (Wireless debugging, Android 11+)

1. Phone and PC on the same network. Developer options → **Wireless debugging** on.
2. In Termora: **Connect Wi-Fi → Pair with code**. On the phone tap **Pair device with pairing code** and type
   the *IP address & port* and the *6-digit code* into Termora. Pairing is needed once per PC.
3. Enter the **IP address & Port** from the main Wireless debugging screen (it differs from the pairing port)
   in *Then connect to*, or on the **Connect** tab.

*Find on network* lists phones that advertise Wireless debugging via mDNS (some routers block it).

**Older phones (Android 10 and below):** connect by USB first, then card → ⋯ → **Switch to Wi-Fi** (runs
`adb tcpip 5555` and connects to the phone's Wi-Fi address). This lasts until the phone reboots. In this mode
the phone listens on port 5555 without Wireless-debugging pairing — use it only on trusted networks and close
it with card → ⋯ → **Close network ADB port** when done. Connecting to a public (non-local) IP address asks
for confirmation first.

Connected Wi-Fi devices are remembered. After a restart they appear as **Not connected** and Termora
reconnects them automatically (Settings → *Reconnect remembered Wi-Fi devices*). Android picks a new port
each time Wireless debugging is switched on; if reconnecting fails, use **Connect** and enter the new port.
Clicking **Disconnect** turns automatic reconnection off for that device until you click **Connect**.

## 4. Remote screen

Card → **Screen** opens scrcpy in its own window titled “*device* — Termora”:

* mouse and keyboard control, clipboard sync (Ctrl+C / Ctrl+V), audio on Android 11+;
* **Alt+F** fullscreen, **Alt+←/→** rotate, **Alt+H** home, **Alt+B** back, **Alt+O** screen off;
* several devices can be mirrored at once — windows open **side by side** on the screen showing Termora;
* the **Screen sessions** strip lists running sessions with their uptime and a close button (*Close all*);
* closing a session (or Termora) closes the window **gracefully**, so scrcpy restores the phone's screen;
  only an unresponsive scrcpy is killed after 3 s;
* if the phone disconnects while mirroring and comes back within 2 minutes, the screen **reopens by itself**.

Options (audio, stay awake, screen off, max size, bit rate, fps, always on top, side-by-side, auto-reopen) are
in Settings. Termora adapts the command line to the installed scrcpy version (1.x, 2.x, 3.x).

## 5. Files

The **Files** tab is a dual-pane manager: **This PC** on the left, the **Android device** (`/sdcard`) on the
right. Drag files between the panes — or from Windows Explorer onto the device pane — or use the
**Upload →** / **← Download** buttons for the selection (several items at once).

* **Conflicts:** when items already exist you choose *Keep both* (`photo (1).jpg`), *Replace* or *Skip*.
* **Queue:** transfers run in a queue (2 at a time per device, configurable) with progress, speed and
  status. **Pause queue** stops new transfers from starting; running ones finish. *ADB cannot pause or
  resume a single transfer mid-file*, so that is not offered. **Cancel** stops transfers (a partial file
  is removed), **Retry** re-queues failed or cancelled ones, **History** lists past transfers.
* Device pane: new folder, rename, delete (always asks first), copy path.
* Names that Windows cannot store (e.g. containing `\ : * ? " < > |`) are renamed safely when downloaded;
  folders containing such names must be downloaded file by file.

Android only lets adb read shared storage. App-private folders (`/data/data/...`) show “Android does not allow
access” on normal phones — that is Android's protection, not an error in Termora.

## 6. Apps

**Install APK** (header) installs one APK on all selected devices and reports the result per device. The
**Apps** tab lists installed apps (tick *Show system apps* for all), shows version and install dates, and
**Uninstall** removes user apps after confirmation. **Install history** is the installation log for all devices
(install / uninstall, device, app, result and the device's error message). Readable explanations are shown for common failures
(downgrade, signature conflict, low storage, wrong CPU type, blocked by the phone).

## 7. ADB shell and logcat

**ADB Shell** opens a tab named **Android: *device*** with a phone icon in the Terminal page. A banner states
that commands run on the phone, not on Windows. Copy, paste, clear, search and command history work as in
other terminals; history is kept separately per device.

**Logcat** streams the device log live with level filter (Verbose…Fatal), text search, timestamps on/off,
pause/resume (lines keep being collected), clear (optionally also the device buffer) and export to a text file.

## 8. Device information

The **Overview** tab and the cards show only values adb returned: manufacturer, model, device name,
Android version and SDK, security patch, CPU ABI, battery level/status/temperature, power source, screen
resolution and density, storage of `/data`, Wi-Fi IP, serial, connection type and how long it has been
connected. Battery and storage refresh every 30 s (configurable).

## Limitations

* **Android only.** iOS devices cannot be managed through adb.
* The screen opens in scrcpy's own window; embedding it inside Termora's page is not done because foreign
  SDL windows cannot be re-parented reliably on Windows (focus, DPI and fullscreen break).
* Audio forwarding needs Android 11+. Clipboard sync and some controls depend on the scrcpy version.
* Wireless debugging needs Android 11+ (older devices: *Switch to Wi-Fi* over USB).
* Without root, adb cannot read app-private data; Termora does not try to bypass this.

More: [INSTALLATION.md](INSTALLATION.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
