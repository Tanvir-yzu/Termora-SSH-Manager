# Remote Devices — installation

Termora needs two free tools for Remote Devices. Neither needs administrator rights.

| Tool | Used for | winget id |
|---|---|---|
| Android SDK Platform Tools (`adb.exe`) | devices, files, apps, shell, logcat, Wi-Fi | `Google.PlatformTools` |
| scrcpy (`scrcpy.exe`) | live screen and control | `Genymobile.scrcpy` |

No extra Python packages are needed (Termora calls the executables).

Feature requirements:

| Feature | Needs |
|---|---|
| Devices, files, apps, shell, logcat, monitor, automation, screenshots | adb |
| Screen recording (Media Studio) | adb + Android's `screenrecord` on the device (Android 4.4+; missing on some TV / Wear builds) |
| Wireless debugging pairing / “Find on network” | Platform Tools 30+ / 31+, Android 11+ |
| Live screen control | scrcpy (2.0+ for audio forwarding, Android 11+ for audio) |
| Xiaomi / HyperOS: screen input, APK install via USB | *USB debugging (Security settings)* and *Install via USB* in Developer options |

The settings database is upgraded automatically on first start (schema v9; the new tables and columns can be
removed again with `Database.downgrade`). Termora does not copy the database before upgrading — make a backup
first under **Settings → General → Data & backup → Back up database…** if you want one.

## Option A — from Termora (recommended)

Settings → **Remote Devices** → **Install missing tools with winget**. A PowerShell window runs winget; when
it finishes click **Re-check**. The status lines show the detected path and version of each tool.

## Option B — scripts

The packaged app contains a `tools` folder next to `Termora.exe` (in the source tree: `scripts\`):

| Script | What it does |
|---|---|
| `check_environment.bat` | Reports adb / scrcpy (path and version) and lists connected devices. Changes nothing. |
| `install_dependencies.bat` | Installs whatever is missing, then lists devices. Add `-AddToPath` to put the tools on your user PATH. |
| `setup_remote_devices.ps1` | The script both call. Options: `-Check`, `-NoScrcpy`, `-AddToPath`, `-Portable`. |

`-Portable` (also used automatically when winget is missing) downloads the official archives — Platform Tools
from `dl.google.com`, scrcpy from the latest GitHub release — into `%LOCALAPPDATA%\Termora\tools`.

Existing installations are detected first and reused (Android Studio SDK, winget, Scoop, Chocolatey, PATH,
Termora tools folder), so nothing is installed twice.

## Option C — manual

1. Download *SDK Platform-Tools for Windows* from https://developer.android.com/tools/releases/platform-tools and
   extract it, e.g. to `%LOCALAPPDATA%\Termora\tools\platform-tools`.
2. Download `scrcpy-win64-vX.Y.zip` from https://github.com/Genymobile/scrcpy/releases and extract it to
   `%LOCALAPPDATA%\Termora\tools\scrcpy-win64-vX.Y`.
3. Termora finds both there automatically, or choose the executables in Settings → Remote Devices.

## How Termora finds the tools

1. The path set in Settings (validated: must exist and be named `adb.exe` / `scrcpy.exe`).
2. `PATH`.
3. `%ANDROID_HOME%`, `%ANDROID_SDK_ROOT%`, `%LOCALAPPDATA%\Android\Sdk` (Android Studio).
4. `%LOCALAPPDATA%\Termora\tools`, winget links and packages, Scoop shims, Chocolatey.
5. scrcpy's folder (it contains its own `adb.exe`).

Termora passes its adb to scrcpy (`ADB` environment variable), so only one ADB server runs. Mixing two
different adb versions makes them restart each other's server — if devices keep disappearing, see
[TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## USB drivers

* Google Pixel / Nexus and most recent phones work with the driver built into Windows 10/11.
* Samsung, Xiaomi, OnePlus, Oppo, Huawei and others may need the manufacturer's USB driver:
  https://developer.android.com/studio/run/oem-usb
* The cable must support data (some charging cables do not).

## Preparing the phone

1. Settings → About phone → tap **Build number** 7 times (enter your PIN) → *You are now a developer*.
2. Settings → System → **Developer options**:
   * **USB debugging** for USB;
   * **Wireless debugging** for Wi-Fi (Android 11+);
   * on Xiaomi also **USB debugging (Security settings)** to allow input control and app installs;
   * on some phones **Install via USB** must be allowed for APK installation.
