"""Live 'This PC' data on the home dashboard."""
from __future__ import annotations

import sys
import time

import pytest

from app.core.sysinfo import GpuInfo, Sample, SystemSampler, fmt_bytes_rate, fmt_rate, fmt_uptime


def test_formatters():
    assert fmt_rate(12_000) == "96.0 Kbps" and fmt_rate(6_000) == "48.0 Kbps" and fmt_rate(None) == "—"
    assert fmt_bytes_rate(5.5 * 1024 * 1024) == "5.5 MB/s" and fmt_bytes_rate(10) == "10 B/s"
    assert fmt_uptime(4 * 86400 + 4 * 3600 + 39 * 60 + 18) == "4:04:39:18"
    assert Sample(ts=0, mem_used=1, mem_total=4).mem_percent == 25.0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows counters")
def test_sampler_reads_real_values():
    s = SystemSampler(nvidia_smi="")
    try:
        time.sleep(0.5)
        a = s.sample()
    finally:
        s.close()
    assert s.cpu_name and a.cpu is not None and 0 <= a.cpu <= 100
    assert a.mem_total > 1024 ** 3 and 0 < a.mem_used <= a.mem_total
    assert a.disk_total > 0 and a.uptime > 0
    assert a.disk_active is None or 0 <= a.disk_active <= 100
    assert a.processes and a.processes > 10


def test_dashboard_shows_this_pc(qtbot, tmp_path, memory_keyring):
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    ctx = AppContext(tmp_path / "s.db", credentials=CredentialStore("PcTest"), openssh=detect(probe_version=False))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    try:
        d = w.pages["dashboard"]
        d._sampler = type("S", (), {"host": "PC", "cpu_name": "Test CPU", "close": lambda self: None})()
        gib = 1024 ** 3
        d._show_pc(Sample(ts=0, cpu=7, cpu_ghz=4.64, mem_used=int(13.7 * gib), mem_total=int(15.7 * gib),
                          disk_active=3, disk_read=1024, disk_write=2048, disk_free=73 * gib, disk_total=501 * gib,
                          net_kind="Wi-Fi", net_name="Realtek WiFi", net_rx=6000, net_tx=12000, processes=359,
                          uptime=3600, gpus=[GpuInfo("NVIDIA GeForce RTX 4050 Laptop GPU", 0, 43, 0, 6141)]))
        assert d.pc_cpu.value.text() == "7%" and "4.64 GHz" in d.pc_cpu.detail.text()
        assert d.pc_mem.value.text() == "87%" and "13.7 / 15.7 GB" in d.pc_mem.detail.text()
        drive = "C:" if sys.platform == "win32" else "/"
        assert f"{drive} 73 GB free of 501 GB" in d.pc_disk.detail.text()
        assert d.pc_net.value.text() == "↓ 48.0 Kbps" and "↑ 96.0 Kbps" in d.pc_net.detail.text()
        assert d.pc_gpu.badge.text() == "43 °C" and "RTX 4050" in d.pc_gpu.detail.text()
        assert "359 processes" in d.pc_uptime.text() and d.pc_cpu.chart.a == [7]
        w.navigate("servers")
        assert not d._pc_timer.isActive(), "no sampling while the home page is hidden"
    finally:
        w.shutdown()
        ctx.close()
