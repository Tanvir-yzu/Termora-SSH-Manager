from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.core.errors import AppError
from app.models.models import MonitoringSnapshot, RemoteEntry
from app.services.monitoring_service import (MONITOR_COMMAND, cpu_percent, parse_df, parse_netdev,
                                             parse_probe)
from app.services.sftp_service import TransferJob, SFTPService, parse_ls, sftp_quote
from tests.integration.fake_sshd import FIXTURE_PROC


def test_monitor_command_is_read_only_constant():
    for forbidden in ("rm ", "kill", ">", "sudo", "chmod", "mv "):
        assert forbidden not in MONITOR_COMMAND.replace("2>/dev/null", "")
    assert MONITOR_COMMAND.startswith("sh -c '") and MONITOR_COMMAND.count("'") == 2


def test_cpu_percent():
    assert cpu_percent("cpu 100 0 100 800 0 0 0 0", "cpu 150 0 150 900 0 0 0 0") == pytest.approx(50.0)
    assert cpu_percent("cpu 1 0 0 1 0", "cpu 1 0 0 1 0") == 0.0


def test_parse_probe_fixture():
    snap = parse_probe(FIXTURE_PROC, 3, now=datetime(2026, 1, 1, 12, 0, 0))
    assert snap.ssh_ok and snap.server_id == 3
    assert snap.cpu_percent == pytest.approx(33.3)  # busy 150 / total 450
    assert snap.mem_total_kb == 2048000 and snap.mem_used_kb == 1024000 and snap.mem_percent == 50.0
    assert snap.swap_percent == 25.0
    assert snap.disk_percent == 27.0 and snap.disk_total_kb == 41152736
    assert [m["mount"] for m in snap.mounts] == ["/"]  # tmpfs filtered
    assert (snap.load1, snap.load5, snap.load15) == (0.15, 0.10, 0.05)
    assert snap.uptime_seconds == pytest.approx(356400.5)
    assert snap.net_rx_bytes == 98765432 and snap.net_tx_bytes == 12345678  # lo excluded
    assert snap.cpu_count == 4 and snap.hostname == "fake-test-host"
    assert snap.net_rx_rate is None


def test_parse_probe_network_rate():
    t0 = datetime(2026, 1, 1, 12, 0, 0)
    prev = MonitoringSnapshot(server_id=1, ts=t0.isoformat(), ssh_ok=True, net_rx_bytes=98765432 - 10000,
                              net_tx_bytes=12345678 - 5000)
    snap = parse_probe(FIXTURE_PROC, 1, prev, now=t0 + timedelta(seconds=10))
    assert snap.net_rx_rate == pytest.approx(1000) and snap.net_tx_rate == pytest.approx(500)


def test_parse_probe_incomplete():
    with pytest.raises(AppError):
        parse_probe("garbage", 1)


def test_parse_df_and_netdev_edge_cases():
    assert parse_df(["Filesystem 1024-blocks Used Available Capacity Mounted on", "bad line"]) == []
    assert parse_netdev(["  eth0: notanumber"]) == (0, 0)
    mounts = parse_df(["h", "/dev/sdb1 100 50 50 50% /mnt/my data"])
    assert mounts[0]["mount"] == "/mnt/my data"


def test_parse_ls():
    out = """sftp> ls -lan "/home/u"
drwxr-xr-x    5 1000     1000         4096 Dec  1 10:17 .
drwxr-xr-x    3 0        0            4096 Jan  5  2024 ..
-rw-r--r--    1 1000     1000          220 Dec  1 10:17 .bashrc
drwxr-xr-x    2 1000     1000         4096 Mar  3  2025 my dir
lrwxrwxrwx    1 1000     1000           11 Nov 30 09:00 link -> target
-rwxr-x---    1 1000     1000      1048576 Feb 28 23:59 /home/u/script.sh
"""
    now = datetime(2026, 12, 7, 12, 0)
    entries = parse_ls(out, "/home/u", now)
    names = [e.name for e in entries]
    assert names == ["my dir", ".bashrc", "link", "script.sh"]
    d = entries[0]
    assert d.is_dir and d.path == "/home/u/my dir" and d.modified == "2025-03-03"
    sh = entries[-1]
    assert sh.size == 1048576 and sh.mode == 0o750 and sh.modified == "2026-02-28 23:59"
    assert entries[2].is_link


def test_remote_entry_mode_special_bits():
    e = RemoteEntry("x", "/x", False, 0, "-rwsr-xr-T", "")
    assert e.mode == 0o754


@pytest.mark.parametrize("raw,expected", [
    ("/a b/c", '"/a b/c"'),
    ('/q"uote', "'/q\"uote'"),
    ("/glob*?[x]", "\"/glob*?[x]\""),
    ("/it's", "\"/it's\""),
])
def test_sftp_quote(raw, expected):
    assert sftp_quote(raw) == expected


def test_sftp_quote_rejects_unsupported():
    assert sftp_quote("/a*", glob_escape=False) == '"/a*"'
    for bad in ("/a\nrm -rf /", "/back\\slash", "/both'\"q"):
        with pytest.raises(Exception):
            sftp_quote(bad)


def test_transfer_commands(tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("x")
    svc = SFTPService(builder=None)  # type: ignore[arg-type]
    up = svc.transfer_commands(TransferJob("upload", str(f), "/remote/f.txt"))
    assert up[0] == "progress" and up[1].startswith("put ") and up[1].endswith('"/remote/f.txt"')
    dn = svc.transfer_commands(TransferJob("download", str(tmp_path / "d"), "/r/d", is_dir=True))
    assert dn[1].startswith('get -r "/r/d" ') and dn[1].endswith(str(tmp_path).replace("\\", "/") + '"')


def test_progress_parsing():
    job = TransferJob("upload", "a", "/b")
    SFTPService._update_progress(job, "big.bin      0%    0   0.0KB/s   --:-- ETA\rbig.bin     47%   14MB  10MB/s 00:01 ETA")
    assert job.percent == 47 and job.current_file == "big.bin"


def test_parse_ls_day_month_order_and_server_longname():
    out = "-rw-rw-rw-   1 0        0               1 07 Dec 10:55 a b.txt\n"
    e = parse_ls(out, "/", datetime(2026, 12, 7, 12, 0))[0]
    assert e.name == "a b.txt" and e.path == "/a b.txt" and e.modified == "2026-12-07 10:55"
    assert e.mode == 0o666


def test_exact_mode_passes_path_via_stdin_only():
    from types import SimpleNamespace
    calls = {}

    class FakeSSH:
        def run(self, server, command, timeout=None, input_text=None):
            calls.update(command=command, input=input_text)
            return SimpleNamespace(stdout="755\n")

    svc = SFTPService(builder=None)  # type: ignore[arg-type]
    evil = "/tmp/x; rm -rf / $(id)"
    mode = svc.exact_mode(FakeSSH(), SimpleNamespace(connect_timeout=5), evil)
    assert mode == 0o755
    assert calls["command"] == SFTPService.STAT_MODE_COMMAND  # constant: no path inside
    assert evil not in calls["command"] and calls["input"] == evil + "\n"


def test_masked_permissions_flagged():
    e = RemoteEntry("x", "/x", True, 0, "drwx******", "")
    assert not e.mode_exact and e.mode == 0o700
    assert RemoteEntry("y", "/y", False, 0, "-rw-r--r--", "").mode_exact
