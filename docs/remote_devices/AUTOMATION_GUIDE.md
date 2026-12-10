# Automation Center

Automate repetitive work on your Android devices: collect device reports, capture screenshots on every
test phone, install a build on several devices, export logs. Sidebar: **DEVICES → Automation**.

## Concepts

* **Task** — a name, a description, the target devices and an ordered list of **steps**.
* **Targets** — either *all devices connected when the task runs* or a fixed list of devices (devices that are
  not connected at run time are skipped and reported).
* **Run** — tasks run **only when you click Run**. There is no scheduler; nothing runs in the background.
* Devices are processed one after another; on each device the steps run in order. By default the remaining
  steps of a device are skipped after a failure; tick *Continue with the next steps when a step fails* to
  change that.

## Step types

| Step | What it does | Notes |
|---|---|---|
| Connect a Wi-Fi device | `adb connect IP:port` once, before the other steps; the device becomes a target | pair it first (Remote Devices → Connect Wi-Fi) |
| Run an ADB shell command ⚠ | runs your single-line command in the device shell; output is kept in the run log | shown and confirmed before every run |
| Install an APK | installs (or updates) the APK | the phone may ask to confirm |
| Uninstall an app ⚠ | uninstalls a package | confirmed before every run |
| Copy a file to the device | push a file or folder to a device folder | |
| Copy a file from the device | pull into *PC folder\Device name\* (one sub-folder per device) | unsafe Windows names are refused |
| Capture a screenshot | PNG into a PC folder; also listed in Media Studio | |
| Collect device information | JSON with model, Android, battery, storage, memory, screen, IP… | only values the device returned |
| Export logcat | last *N* log lines into a text file | |
| Wait | pause N seconds (cancellable) | |
| Reboot the device ⚠ | `adb reboot` | confirmed before every run |
| Disconnect | disconnects Wi-Fi devices (USB devices are left alone) | |

⚠ = listed in the confirmation dialog. The dialog shows shell commands **exactly** as they will run.

## Creating a task

1. **New task** (or **From template**: *Device report*, *Export logcat*, *Install test build*).
2. Enter a name and description, choose the targets.
3. **Add step** → choose a type → fill in the fields (*File…* / *Folder…* pick paths). Reorder with *Up* /
   *Down*; double-click a step to edit it.
4. **Save task**. Every field is validated now (full paths, package names, device paths, single-line
   commands) and again when the task runs (files and folders must still exist).

## Running

**Run** shows the target devices and any commands / destructive steps; nothing happens until you confirm.
The *Current run* tab lists each step per device with its result, details and duration (double-click a row to
open the file it wrote or to read the command output). **Cancel run** stops before the next step and interrupts
running commands, waits and transfers; an APK installation that the device already started may still finish.

When the run ends you get a notification and an entry in *History* (double-click for the full log). Runs left
unfinished by a crash are shown as *interrupted* the next time Termora starts.

## Security

* Commands run through adb as an argument (no Windows shell). The device shell runs them as the ADB `shell`
  user — the same rights as `adb shell`; Android's protections still apply.
* Nothing runs silently: each run is confirmed, commands and destructive steps are listed explicitly.
* The activity log records that a task ran and its outcome, **not** the command text (commands may contain
  sensitive values). The run history stores command output; clear it under *History → Clear history*.
* Pairing codes are never stored; a Connect step only uses an already-paired device's address.

## Examples

**Morning check of all test phones** — targets: all connected · steps: Collect device information →
Capture a screenshot → Export logcat (2000 lines).

**Install the nightly build** — targets: the three QA phones · steps: Install an APK (`D:\builds\app-debug.apk`)
→ Run an ADB shell command (`am start -n com.example/.MainActivity`).
