"""A fake ``adb`` for tests: same command line, same output formats, state kept in a JSON file.

Environment: ``FAKE_ADB_DIR`` holds ``state.json``, ``calls.log`` (one JSON argv per line) and
``storage/<serial>/...`` (each device's files; device path ``/sdcard/x`` → ``storage/<serial>/sdcard/x``).

state.json keys:
  devices      [{serial, state, model, product, device, usb}]   current transports
  connectable  {"host:port": {serial, model, requires_pair: "host"}}   Wi-Fi endpoints
  pairing      {"host:port": {"code": "123456", "host": "host"}}       open pairing dialogs
  paired       ["host", ...]
  props        {serial: {prop: value}}   extra getprop values
  packages     {serial: [names]}
  apk_package  package name an install adds;  install_failure: "INSTALL_FAILED_..."
  fail         "server" → every command fails like a dead ADB server
  slow         seconds a push/pull takes (for cancel tests)
  mdns         [[name, "pairing"|"connect", "host:port"]]
  logcat_exit  true → logcat prints its lines then exits (device unplugged)
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import time
from pathlib import Path

BASE = Path(os.environ["FAKE_ADB_DIR"])
STATE = BASE / "state.json"
def _png(w: int = 100, h: int = 200) -> bytes:
    """A real (decodable) solid-colour PNG, portrait like a phone screen."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x20\x60\xc0" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


PNG = _png()


_LOCK_FH = None


def lock() -> None:
    """Exclusive lock around read-modify-write of state.json (several fake adb processes run at once)."""
    global _LOCK_FH
    if _LOCK_FH is not None:
        return
    fh = open(BASE / "state.lock", "a+")
    if sys.platform == "win32":
        import msvcrt
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(0.005)
    else:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_EX)
    _LOCK_FH = fh


def unlock() -> None:
    """Release before anything long-running (streams, recordings, slow transfers)."""
    global _LOCK_FH
    fh, _LOCK_FH = _LOCK_FH, None
    if fh is None:
        return
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        fh.close()


def load() -> dict:
    return json.loads(STATE.read_text("utf-8")) if STATE.exists() else {}


def save(st: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), "utf-8")
    os.replace(tmp, STATE)


def out(text: str = "") -> None:
    sys.stdout.write(text + ("\n" if text and not text.endswith("\n") else ""))


def fail(text: str, code: int = 1) -> None:
    sys.stderr.write(text + "\n")
    sys.exit(code)


def storage(serial: str, device_path: str) -> Path:
    rel = device_path.strip().lstrip("/")
    root = BASE / "storage" / serial.replace(":", "_")
    p = (root / rel).resolve()
    if root.resolve() not in p.parents and p != root.resolve():
        fail("Permission denied")
    return p


def find_device(st: dict, serial: str | None) -> dict:
    devs = st.get("devices", [])
    if serial is None:
        ready = [d for d in devs if d["state"] == "device"]
        if len(devs) == 0:
            fail("adb: no devices/emulators found")
        if len(devs) > 1:
            fail("adb: more than one device/emulator")
        d = devs[0]
    else:
        match = [d for d in devs if d["serial"] == serial]
        if not match:
            fail(f"adb: device '{serial}' not found")
        d = match[0]
    if d["state"] == "unauthorized":
        fail("adb: device unauthorized.\nThis adb server's $ADB_VENDOR_KEYS is not set\n"
             "Try 'adb kill-server' if that seems wrong.\nOtherwise check for a confirmation dialog on your device.")
    if d["state"] == "offline":
        fail("adb: device offline")
    return d


def ls_line(p: Path) -> str:
    st = p.stat()
    kind = "d" if p.is_dir() else "-"
    perms = "rwxrwx--x" if p.is_dir() else "rw-rw----"
    size = 3452 if p.is_dir() else st.st_size
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
    return f"{kind}{perms} 2 root sdcard_rw {size:>8} {stamp} {p.name}"


def interactive(dev: dict) -> None:
    prompt = f"{dev.get('device', 'panther')}:/ $ "
    sys.stdout.write(prompt)
    sys.stdout.flush()
    unlock()
    for line in sys.stdin:
        cmd = line.strip()
        if cmd == "exit":
            return
        if cmd == "getprop ro.product.model":
            sys.stdout.write(dev.get("model", "Pixel_7").replace("_", " ") + "\n")
        elif cmd:
            sys.stdout.write(f"/system/bin/sh: {cmd.split()[0]}: inaccessible or not found\n")
        sys.stdout.write(prompt)
        sys.stdout.flush()


def shell(st: dict, dev: dict, cmd: str) -> None:
    serial = dev["serial"]
    if not cmd.strip():
        interactive(dev)
        return
    if cmd.startswith("getprop;"):
        props = {"ro.product.manufacturer": "Google", "ro.product.brand": "google",
                 "ro.product.model": dev.get("model", "Pixel 7").replace("_", " "),
                 "ro.build.version.release": "14", "ro.build.version.sdk": "34",
                 "ro.build.version.security_patch": "2024-05-05", "ro.product.cpu.abi": "arm64-v8a",
                 "ro.build.display.id": "UQ1A.240505.004"}
        props.update(st.get("props", {}).get(serial, {}))
        out("\n".join(f"[{k}]: [{v}]" for k, v in props.items()))
        out("__TERMORA_SECTION__")
        out("Current Battery Service state:\n  AC powered: false\n  USB powered: true\n  status: 2\n"
            "  level: 81\n  scale: 100\n  temperature: 305")
        out("__TERMORA_SECTION__")
        out("Physical size: 1080x2400\nPhysical density: 420")
        out("__TERMORA_SECTION__")
        out("Filesystem       1K-blocks     Used Available Use% Mounted on\n"
            "/dev/block/dm-48 115712000 61234000  54478000  53% /data")
        out("__TERMORA_SECTION__")
        out(st.get("props", {}).get(serial, {}).get("device_name", "null"))
        out("__TERMORA_SECTION__")
        out("47: wlan0: <BROADCAST,MULTICAST,UP>\n    inet 192.168.0.50/24 brd 192.168.0.255 scope global wlan0")
        out("__TERMORA_SECTION__")
        out("MemTotal:        7812344 kB\nMemFree:          412000 kB\nMemAvailable:    3125000 kB")
        return
    words = shlex.split(cmd)
    if words[:3] == ["ls", "-la"] or words[:2] == ["ls", "-la"]:
        p = storage(serial, words[2])
        if not p.exists():
            fail(f"ls: {words[2]}: No such file or directory")
        if p.name == "private":
            fail(f"ls: {words[2]}: Permission denied")
        out(f"total {len(list(p.iterdir()))}")
        out(f"drwxrwx--x 4 root sdcard_rw 3452 2024-05-01 10:22 .")
        out(f"drwxr-xr-x 4 root root 3452 2024-05-01 10:22 ..")
        for child in sorted(p.iterdir()):
            out(ls_line(child))
        return
    if words[:1] == ["if"]:            # size: if [ -d P ]; then du -sk P; else stat -c %s P; fi
        p = storage(serial, words[3])
        if p.is_dir():
            total = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            out(f"{max(1, total // 1024)}\t{words[3]}")
        elif p.exists():
            out(str(p.stat().st_size))
        else:
            fail(f"stat: {words[3]}: No such file or directory")
        return
    if words[:1] == ["["] and "mv" not in words:   # [ -e P ] / [ -d P ] && echo yes || echo no
        p = storage(serial, words[2])
        ok = p.is_dir() if words[1] == "-d" else p.exists()
        out("yes" if ok else "no")
        return
    if words[:1] == ["find"]:          # find P -mindepth 1
        p = storage(serial, words[1])
        names = st.get("odd_names", {}).get(words[1], [])
        for child in sorted(p.rglob("*")):
            out(words[1].rstrip("/") + "/" + child.relative_to(p).as_posix())
        for n in names:
            out(words[1].rstrip("/") + "/" + n)
        return
    if words[:1] == ["["] and "mv" in words:     # [ -e T ] && echo __EXISTS__ || mv P T && echo __OK__
        target = storage(serial, words[2])
        if target.exists():
            out("__EXISTS__")
            return
        i = words.index("mv")
        storage(serial, words[i + 1]).rename(storage(serial, words[i + 2]))
        out("__OK__")
        return
    if words[:1] == ["mkdir"]:
        p = storage(serial, words[1])
        if p.exists():
            fail(f"mkdir: '{words[1]}': File exists")
        p.mkdir(parents=False)
        return
    if words[:2] in (["rm", "-rf"], ["rm", "-f"]):
        p = storage(serial, words[2])
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
        if "__OK__" in cmd:
            out("__OK__")
        return
    if words[:5] == ["ip", "-f", "inet", "addr", "show"]:
        out("47: wlan0: <BROADCAST,MULTICAST,UP>\n    inet 192.168.0.50/24 brd 192.168.0.255 scope global wlan0")
        return
    if words[:3] == ["pm", "list", "packages"]:
        system = "-s" in words
        names = ["android", "com.android.settings"] if system else st.get("packages", {}).get(serial, [])
        for n in names:
            out(f"package:/data/app/~~x==/{n}-1/base.apk={n}")
        return
    if words[:2] == ["dumpsys", "package"]:
        out(f"Packages:\n  Package [{words[2]}] (abc):\n    versionCode=42 minSdk=24 targetSdk=34\n"
            f"    versionName=1.4.2\n    firstInstallTime=2024-05-01 10:00:00\n    lastUpdateTime=2024-06-01 09:30:00")
        return
    if words[:2] == ["settings", "put"]:              # rotation: record what was set
        for part in cmd.split(";"):
            w = part.split()
            if w[:2] == ["settings", "put"]:
                st.setdefault("settings", {})[w[3]] = w[4]
        save(st)
        return
    if words[:1] == ["screenrecord"]:                 # writes the file, runs until SIGINT (pkill) or limit
        if st.get("no_screenrecord"):
            fail("/system/bin/sh: screenrecord: inaccessible or not found", 127)
        target = storage(serial, words[-1])
        target.parent.mkdir(parents=True, exist_ok=True)
        limit = float(words[words.index("--time-limit") + 1]) if "--time-limit" in words else 180
        flag = BASE / "screenrecord.stop"
        start = time.time()
        unlock()
        with target.open("wb") as f:
            f.write(b"\x00\x00\x00\x18ftypmp42")
            while not flag.exists() and time.time() - start < limit:
                f.write(b"frame")
                f.flush()
                time.sleep(0.1)
        if flag.exists():
            flag.unlink()
        return
    if words[:1] == ["for"] and "pidof screenrecord" in cmd and "kill -INT" in cmd:
        (BASE / "screenrecord.stop").write_text("1")
        return
    if "mWakefulness" in cmd:                        # is_awake()
        out("  mWakefulness=" + ("Asleep" if st.get("asleep") else "Awake"))
        return
    if words[:3] == ["settings", "get", "system"] and len(words) > 3:
        defaults = {"screen_off_timeout": "60000", "show_touches": "0"}
        out(st.get("settings", {}).get(words[3], defaults.get(words[3], "null")))
        return
    if words[:1] == ["input"] and words[1:3] == ["keyevent", "224"]:
        st["asleep"] = False                         # KEYCODE_WAKEUP turns the display on
    if words[:1] == ["input"]:                        # tap / swipe / keyevent / text
        if st.get("input_blocked"):
            out("java.lang.SecurityException: Injecting input events requires the caller (or the source of the "
                "instrumentation, if any) to have the INJECT_EVENTS permission.")
            return
        st.setdefault("inputs", []).append(words[1:])
        save(st)
        return
    if words[:2] == ["cmd", "statusbar"]:
        st.setdefault("inputs", []).append(words[1:])
        save(st)
        return
    if "persist.security.adbinput" in cmd:           # input_control_status()
        props = st.get("props", {}).get(serial, {})
        out(props.get("ro.product.manufacturer", "Google"))
        out(props.get("persist.security.adbinput", ""))
        return
    if words[:3] == ["am", "start", "-a"]:
        st.setdefault("activities", []).append(words[3])
        save(st)
        out(f"Starting: Intent {{ act={words[3]} }}")
        return
    if words[:1] == ["getprop"]:
        default = dev.get("model", "Pixel_7").replace("_", " ") if words[1] == "ro.product.model" else ""
        out(st.get("props", {}).get(serial, {}).get(words[1], default))
        return
    fail(f"/system/bin/sh: {words[0]}: inaccessible or not found", 127)


def main(argv: list[str]) -> None:
    with (BASE / "calls.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps(argv) + "\n")
    lock()
    st = load()
    serial = None
    if argv[:1] == ["-s"]:
        serial, argv = argv[1], argv[2:]
    if not argv:
        fail("adb: usage")
    cmd, args = argv[0], argv[1:]
    if cmd == "version":
        out("Android Debug Bridge version 1.0.41\nVersion 99.0.0-fake\nInstalled as fake")
        return
    if st.get("fail") == "server":
        fail("* daemon not running; starting now at tcp:5037\ncould not read ok from ADB Server\n"
             "* failed to start daemon\nadb: cannot connect to daemon")
    if cmd == "start-server":
        return
    if cmd == "devices":
        out("List of devices attached")
        for d in st.get("devices", []):
            extra = ""
            if d["state"] == "device":
                usb = f"usb:{d['usb']} " if d.get("usb") else ""
                extra = (f" {usb}product:{d.get('product', 'panther')} model:{d.get('model', 'Pixel_7')} "
                         f"device:{d.get('device', 'panther')} transport_id:{d.get('tid', 1)}")
            elif d.get("usb"):
                extra = f" usb:{d['usb']} transport_id:{d.get('tid', 1)}"
            out(f"{d['serial']:<22} {d['state']}{extra}")
        out("")
        return
    if cmd == "pair":
        target = args[0]
        code = args[1] if len(args) > 1 else sys.stdin.readline().strip()
        if len(args) < 2:
            sys.stdout.write("Enter pairing code: ")
        p = st.get("pairing", {}).get(target)
        if p is None:
            fail(f"Failed: Unable to start pairing client.")
        if code != p["code"]:
            out("Failed: Wrong password or connection was dropped.")
            sys.exit(1)
        st.setdefault("paired", []).append(p["host"])
        save(st)
        out(f"Successfully paired to {target} [guid=adb-FAKE-{p['host']}]")
        return
    if cmd == "connect":
        target = args[0]
        ep = st.get("connectable", {}).get(target)
        if ep is None:
            out(f"cannot connect to {target}: No connection could be made because the target machine "
                f"actively refused it. (10061)")
            sys.exit(1)
        if ep.get("requires_pair") and ep["requires_pair"] not in st.get("paired", []):
            out(f"failed to authenticate to {target}")
            sys.exit(1)
        if any(d["serial"] == ep["serial"] for d in st.get("devices", [])):
            out(f"already connected to {target}")
            return
        st.setdefault("devices", []).append({"serial": ep["serial"], "state": "device",
                                             "model": ep.get("model", "Pixel_8"), "tid": 9})
        save(st)
        out(f"connected to {target}")
        return
    if cmd == "disconnect":
        target = args[0] if args else None
        before = len(st.get("devices", []))
        st["devices"] = [d for d in st.get("devices", []) if target and d["serial"] != target]
        save(st)
        if target and before == len(st["devices"]):
            fail(f"error: no such device '{target}'")
        out(f"disconnected {target or 'everything'}")
        return
    if cmd == "mdns":
        for name, kind, addr in st.get("mdns", []):
            out(f"{name}\t_adb-tls-{kind}._tcp\t{addr}")
        return
    dev = find_device(st, serial)
    sid = dev["serial"]
    if cmd == "shell":
        shell(st, dev, " ".join(args))
        return
    if cmd == "exec-out" and args[:2] == ["screencap", "-p"]:
        sys.stdout.buffer.write(PNG)
        return
    if cmd == "push":
        src, dst = Path(args[0]), storage(sid, args[1])
        unlock()
        time.sleep(float(st.get("slow", 0)))
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copyfile(src, dst)
        out(f"{args[0]}: 1 file pushed, 0 skipped. 30.0 MB/s")
        return
    if cmd == "pull":
        src, dst_dir = storage(sid, args[0]), Path(args[1])
        if not src.exists():
            fail(f"adb: error: failed to stat remote object '{args[0]}': No such file or directory")
        unlock()
        time.sleep(float(st.get("slow", 0)))
        # like adb: an existing folder receives the item inside it; otherwise the path is the target
        target = dst_dir / src.name if dst_dir.is_dir() else dst_dir
        if src.is_dir():
            shutil.copytree(src, target, dirs_exist_ok=True)
        else:
            shutil.copyfile(src, target)
        out(f"{args[0]}: 1 file pulled, 0 skipped. 30.0 MB/s")
        return
    if cmd == "install":
        apk = Path(args[-1])
        out("Performing Streamed Install")
        if st.get("install_failure"):
            out(f"adb: failed to install {apk}: Failure [{st['install_failure']}: newer version installed]")
            sys.exit(1)
        if apk.read_bytes()[:2] != b"PK":
            out(f"adb: failed to install {apk}: Failure [INSTALL_PARSE_FAILED_NOT_APK: not an apk]")
            sys.exit(1)
        st.setdefault("packages", {}).setdefault(sid, []).append(st.get("apk_package", "com.example.app"))
        save(st)
        out("Success")
        return
    if cmd == "uninstall":
        pkg = args[-1]
        pk = st.setdefault("packages", {}).setdefault(sid, [])
        if pkg not in pk:
            out("Failure [DELETE_FAILED_INTERNAL_ERROR]")
            sys.exit(1)
        pk.remove(pkg)
        save(st)
        out("Success")
        return
    if cmd == "logcat":
        if args[:1] == ["-c"]:
            return
        for i in range(5):
            lvl = "VDIWE"[i]
            out(f"12-10 14:22:0{i}.123  1234  1250 {lvl} FakeTag{i}: message number {i}")
        sys.stdout.flush()
        if "-d" in args:                 # dump mode: print and exit
            return
        if st.get("logcat_exit"):
            fail("- waiting for device -\nerror: device disconnected")
        unlock()
        while True:
            time.sleep(0.2)
    if cmd == "tcpip":
        out(f"restarting in TCP mode port: {args[0]}")
        return
    if cmd in ("reconnect", "reboot"):
        return
    fail(f"adb: unknown command {cmd}")


if __name__ == "__main__":
    main(sys.argv[1:])
