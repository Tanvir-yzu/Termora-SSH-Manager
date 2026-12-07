"""Keep apps opened from a terminal running: GUI programs leave the cleanup job, console ones stay in it."""
from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from app.terminal.jobs import (IMAGE_SUBSYSTEM_WINDOWS_CUI, IMAGE_SUBSYSTEM_WINDOWS_GUI, image_subsystem,
                               process_snapshot)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")

PYTHONW = str(Path(sys.executable).with_name("pythonw.exe"))

HOST = textwrap.dedent(r'''
    import sys, time
    sys.path.insert(0, sys.argv[1])
    from winpty import PtyProcess
    from app.terminal.jobs import session_job
    proc = PtyProcess.spawn(["cmd.exe", "/c", sys.argv[2]])
    assert session_job().assign(proc.pid)
    print(proc.pid, flush=True)
    time.sleep(120)
''')


def descendants(root: int) -> dict[int, str]:
    snap = process_snapshot()
    found: dict[int, str] = {}
    frontier = {root}
    while frontier:
        nxt = {p for p, (pp, _n) in snap.items() if pp in frontier and p not in found and p != root}
        for p in nxt:
            found[p] = snap[p][1].lower()
        frontier = nxt
    return found


def alive(pid: int) -> bool:
    return pid in process_snapshot()


def test_subsystem_detection():
    assert image_subsystem(PYTHONW) == IMAGE_SUBSYSTEM_WINDOWS_GUI
    assert image_subsystem(sys.executable) == IMAGE_SUBSYSTEM_WINDOWS_CUI
    assert image_subsystem(r"C:\Windows\System32\cmd.exe") == IMAGE_SUBSYSTEM_WINDOWS_CUI
    assert image_subsystem(r"C:\Windows\System32\notepad.exe") == IMAGE_SUBSYSTEM_WINDOWS_GUI
    assert image_subsystem(__file__) is None


@pytest.mark.skipif(not Path(PYTHONW).is_file(), reason="pythonw.exe not available")
def test_gui_apps_survive_a_crash_but_console_programs_do_not(tmp_path):
    bat = tmp_path / "start_apps.bat"
    bat.write_text(textwrap.dedent(f'''\
        @echo off
        start "" "{PYTHONW}" -c "import time; time.sleep(90)"
        ping -n 120 127.0.0.1 >nul
    '''), encoding="ascii")
    script = tmp_path / "host.py"
    script.write_text(HOST, encoding="utf-8")
    root = str(Path(__file__).resolve().parents[1])
    app = subprocess.Popen([sys.executable, str(script), root, str(bat)], stdout=subprocess.PIPE, text=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    gui: list[int] = []
    try:
        shell = int(app.stdout.readline().strip())
        deadline = time.monotonic() + 15
        kids: dict[int, str] = {}
        while time.monotonic() < deadline:
            kids = descendants(shell)
            if "ping.exe" in kids.values() and "pythonw.exe" in kids.values():
                break
            time.sleep(0.2)
        console = [p for p, n in kids.items() if n == "ping.exe"]
        gui = [p for p, n in kids.items() if n == "pythonw.exe"]
        assert console and gui, kids
        time.sleep(1.5)                                    # let the sweeper see them
        app.kill()                                         # TerminateProcess: simulates a crash
        app.wait(10)
        end = time.monotonic() + 10
        while time.monotonic() < end and (alive(shell) or any(alive(p) for p in console)):
            time.sleep(0.2)
        assert not alive(shell), "the shell outlived the app"
        assert not any(alive(p) for p in console), "a console program outlived the app"
        assert any(alive(p) for p in gui), "a windowed app started from the terminal was closed"
    finally:
        for p in gui + [p for p in descendants(app.pid)]:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p)], capture_output=True)
        if app.poll() is None:
            app.kill()


def test_strict_mode_keeps_everything_in_the_job():
    from app.terminal.jobs import ProcessJob
    job = ProcessJob(keep_gui_apps=False)
    try:
        p = subprocess.Popen(["cmd.exe", "/c", "ping -n 30 127.0.0.1 >nul"], creationflags=subprocess.CREATE_NO_WINDOW)
        assert job.assign(p.pid) and job.contains(p.pid)
        time.sleep(1)
        ping = [c for c, n in descendants(p.pid).items() if n == "ping.exe"]
        assert ping and job.contains(ping[0]), "without breakaway children join the job automatically"
    finally:
        job.close()
    assert p.wait(10) is not None


@pytest.mark.skipif(not Path(PYTHONW).is_file(), reason="pythonw.exe not available")
def test_sweeper_adopts_console_children_and_releases_gui_ones(tmp_path):
    from app.terminal.jobs import ProcessJob
    bat = tmp_path / "both.bat"
    bat.write_text(f'@echo off\nstart "" "{PYTHONW}" -c "import time; time.sleep(60)"\nping -n 60 127.0.0.1 >nul\n',
                   encoding="ascii")
    job = ProcessJob()
    p = subprocess.Popen(["cmd.exe", "/c", str(bat)], creationflags=subprocess.CREATE_NO_WINDOW)
    gui: list[int] = []
    try:
        assert job.assign(p.pid)
        deadline = time.monotonic() + 15
        ping, gui = [], []
        while time.monotonic() < deadline:
            kids = descendants(p.pid)
            ping = [c for c, n in kids.items() if n == "ping.exe"]
            gui = [c for c, n in kids.items() if n == "pythonw.exe"]
            if ping and gui and job.contains(ping[0]):
                break
            time.sleep(0.2)
        assert ping and job.contains(ping[0]), "console child adopted by the sweeper"
        assert gui and not any(job.contains(g) for g in gui), "GUI app left outside the job"
    finally:
        job.close()
        for g in gui:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(g)], capture_output=True)
    p.wait(10)
