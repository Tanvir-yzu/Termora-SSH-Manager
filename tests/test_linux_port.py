"""Linux port: /proc parsers (testable anywhere), platform choices, and real checks that run on Linux CI."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from app.core import sysinfo_linux as sl

STAT = """cpu  4705 356 584 3699 23 0 34 0 0 0
cpu0 1393 280 307 909 7 0 20 0 0 0
intr 114930548 113199788 3 0 5 263 0 4 [... lots more numbers ...]
procs_running 2
"""

MEMINFO = """MemTotal:       16314404 kB
MemFree:         2152196 kB
MemAvailable:    9824312 kB
Buffers:          604764 kB
Cached:          6732492 kB
"""

CPUINFO = """processor\t: 0
vendor_id\t: GenuineIntel
model name\t: Intel(R) Core(TM)   i7-10750H CPU @ 2.60GHz
cpu MHz\t\t: 2600.000
processor\t: 1
model name\t: Intel(R) Core(TM)   i7-10750H CPU @ 2.60GHz
cpu MHz\t\t: 3400.000
"""

DISKSTATS = """   8       0 sda 1000 0 2000 300 500 0 4000 200 0 450 500 0 0 0 0
   8       1 sda1 900 0 1900 290 400 0 3900 190 0 440 480 0 0 0 0
 259       0 nvme0n1 10 0 80 5 20 0 160 9 0 12 14
   7       0 loop0 99 0 99 1 0 0 0 0 0 1 1
"""

NETDEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo:  123456     100    0    0    0     0          0         0   123456     100    0    0    0     0       0          0
wlp2s0: 9000000    7000    0    0    0     0          0         0  1000000    3000    0    0    0     0       0          0
docker0:     500       5    0    0    0     0          0         0      600       6    0    0    0     0       0          0
  eth0: 2000       20    0    0    0     0          0         0     3000      30    0    0    0     0       0          0
"""


def test_cpu_times():
    busy, total = sl.parse_cpu_times(STAT)
    assert total == 4705 + 356 + 584 + 3699 + 23 + 0 + 34 + 0
    assert busy == total - 3699 - 23


def test_meminfo_uses_mem_available():
    total, used = sl.parse_meminfo(MEMINFO)
    assert total == 16314404 * 1024
    assert used == (16314404 - 9824312) * 1024


def test_cpu_model_and_speed():
    assert sl.parse_cpu_model(CPUINFO) == "Intel(R) Core(TM) i7-10750H CPU @ 2.60GHz"
    assert sl.parse_cpu_mhz(CPUINFO) == pytest.approx(3000.0)
    assert sl.parse_cpu_model("") == "Processor"


def test_diskstats_whole_disks_only():
    d = sl.parse_diskstats(DISKSTATS)
    assert set(d) == {"sda", "nvme0n1"}           # no partitions, no loop devices
    assert d["sda"] == (2000, 4000, 450)
    assert d["nvme0n1"] == (80, 160, 12)


def test_net_dev_skips_virtual():
    n = sl.parse_net_dev(NETDEV)
    assert set(n) == {"wlp2s0", "eth0"}
    assert n["wlp2s0"] == (9000000, 1000000)


def test_wireless_detection(tmp_path):
    (tmp_path / "enp3s0").mkdir()
    (tmp_path / "radio0" / "wireless").mkdir(parents=True)
    assert sl.is_wireless("radio0", tmp_path)
    assert sl.is_wireless("wlp2s0", tmp_path)
    assert not sl.is_wireless("enp3s0", tmp_path)


def test_requirements_pick_the_right_pty_backend():
    req = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text(encoding="utf-8")
    assert 'pywinpty==3.1.2; sys_platform == "win32"' in req
    assert 'ptyprocess==0.7.0; sys_platform != "win32"' in req


def test_linux_build_files_present():
    root = Path(__file__).resolve().parents[1]
    for rel in ("scripts/build_linux.sh", "packaging/linux/AppRun", "packaging/linux/termora.desktop",
                ".github/workflows/build-linux.yml"):
        data = (root / rel).read_bytes()
        assert b"\r\n" not in data, f"{rel} must use LF line endings"
    assert "Exec=Termora" in (root / "packaging/linux/termora.desktop").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------------------------- Linux only
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")


@linux
def test_local_shell_is_login_shell():
    from app.terminal.profiles import available_local_profiles, local_command, local_environment
    kinds = [p.kind for p in available_local_profiles()]
    assert "cmd" in kinds and "powershell" not in kinds
    argv = local_command("cmd")
    assert os.access(argv[0], os.X_OK) and argv[1:] == ["-l"]
    env = local_environment({"DISPLAY": ":0", "OSM_ASKPASS_KEY": "server:1", "PATH": "/usr/bin"})
    assert env["DISPLAY"] == ":0" and "OSM_ASKPASS_KEY" not in env


@linux
def test_openssh_found_in_usr_bin():
    from app.core.openssh import detect
    inst = detect(probe_version=False)
    assert inst.available, inst.missing
    assert not inst.path("ssh").endswith(".exe")


@linux
def test_askpass_wrapper_is_private_shell_script(tmp_path, monkeypatch):
    monkeypatch.setenv("OSM_DATA_DIR", str(tmp_path))
    from app.security.askpass import helper_command
    w = helper_command()
    assert w.suffix == ".sh"
    assert w.read_text().startswith("#!/bin/sh\nexec ")
    assert (w.stat().st_mode & 0o777) == 0o700


@linux
def test_pty_round_trip():
    import time

    from app.terminal.ptyproc import PtyProcess
    proc = PtyProcess.spawn(["/bin/sh", "-c", "printf 'caf\\303\\251 ok\\n'"], dimensions=(24, 80))
    out, deadline = "", time.time() + 10
    while time.time() < deadline and "ok" not in out:
        try:
            out += proc.read(4096)
        except EOFError:
            break
    assert "café ok" in out


@linux
def test_sampler_reports_real_numbers():
    from app.core.sysinfo import SystemSampler
    s = SystemSampler(nvidia_smi="").sample()
    assert s.mem_total > 0 and 0 <= s.mem_used <= s.mem_total
    assert s.cpu is not None and 0 <= s.cpu <= 100
    assert s.uptime > 0 and s.disk_total > 0


def test_data_folders_are_private_on_posix(tmp_path, monkeypatch):
    """L7: data, logs, backups and runtime folders are 0700 (and existing ones are tightened)."""
    import os
    import stat
    import sys

    import config
    if sys.platform == "win32":
        pytest.skip("POSIX permissions (Windows profile folders have user-only ACLs)")
    root = tmp_path / "data"
    root.mkdir(mode=0o755)
    os.chmod(root, 0o755)
    monkeypatch.setenv("OSM_DATA_DIR", str(root))
    for fn in (config.data_dir, config.log_dir, config.backup_dir, config.runtime_dir):
        assert stat.S_IMODE(os.stat(fn()).st_mode) == 0o700, fn.__name__
