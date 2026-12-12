"""Remote names are never trusted as local paths when downloading over SFTP (M4)."""
from __future__ import annotations

import sys
from pathlib import Path, PureWindowsPath

import pytest

from app.models.models import RemoteEntry
from app.services.sftp_service import (
    SFTPService,
    TransferJob,
    download_target,
    unsafe_local_name,
)


@pytest.mark.parametrize("name,expected", [
    ("C:evil.dll", r"D:\downloads\C_evil.dll"),      # a drive-relative name would leave the folder
    ("a:b", r"D:\downloads\a_b"),                   # would be an NTFS alternate data stream
    ("..", r"D:\downloads\file"),
    (r"..\..\Windows\evil.dll", r"D:\downloads\_.._Windows_evil.dll"),
    ("report.pdf", r"D:\downloads\report.pdf"),
])
def test_download_target_stays_in_the_folder_on_windows(name, expected):
    assert str(download_target(r"D:\downloads", name, PureWindowsPath)) == expected


def test_raw_join_would_have_escaped():
    """Why the check exists: the old code joined the remote name as-is."""
    assert PureWindowsPath(r"D:\downloads") / "C:evil.dll" == PureWindowsPath("C:evil.dll")


def test_unsafe_local_name():
    for bad in ("C:evil.dll", "a:b", "..", ".", "", "x/y", "trailing.", 'q"uote', "a\x00b"):
        assert unsafe_local_name(bad, windows=True), bad
    assert not unsafe_local_name("normal name.txt", windows=True)
    assert not unsafe_local_name("a:b", windows=False)        # fine on Linux
    for bad in ("..", ".", "", "x/y", "a\x00b"):
        assert unsafe_local_name(bad, windows=False), bad


def test_folder_download_with_an_unsafe_descendant_is_refused(monkeypatch, tmp_path):
    svc = SFTPService(builder=None)  # type: ignore[arg-type]
    tree = {
        "/srv/site": [RemoteEntry("ok.txt", "/srv/site/ok.txt", False, 1, "", ""),
                      RemoteEntry("sub", "/srv/site/sub", True, 0, "", "")],
        "/srv/site/sub": [RemoteEntry("C:evil.dll", "/srv/site/sub/C:evil.dll", False, 1, "", "")],
    }
    monkeypatch.setattr(svc, "list_dir", lambda server, path: tree[path])

    def no_batch(_commands):
        raise AssertionError("nothing may be transferred")
    monkeypatch.setattr(svc, "_write_batch", no_batch)
    monkeypatch.setattr("app.services.sftp_service.IS_WINDOWS", True)
    job = TransferJob("download", str(tmp_path / "site"), "/srv/site", is_dir=True)
    svc.run_transfer(None, job)  # type: ignore[arg-type]
    assert job.status == "failed" and "C:evil.dll" in job.message
    assert svc.unsafe_descendant(None, "/srv/site") == "C:evil.dll"  # type: ignore[arg-type]


def test_folder_download_with_safe_names_is_transferred(monkeypatch, tmp_path):
    svc = SFTPService(builder=None)  # type: ignore[arg-type]
    monkeypatch.setattr(svc, "list_dir", lambda server, path: [RemoteEntry("a.txt", path + "/a.txt", False, 1, "", "")])
    batches = []

    def stop_after_batch(commands):
        batches.append(commands)
        raise RuntimeError("stop here")
    monkeypatch.setattr(svc, "_write_batch", stop_after_batch)
    job = TransferJob("download", str(tmp_path / "site"), "/srv/site", is_dir=True)
    with pytest.raises(RuntimeError):
        svc.run_transfer(None, job)  # type: ignore[arg-type]
    assert batches and batches[0][1].startswith("get -r ")


def test_queue_downloads_skips_unsafe_folders_and_renames_unsafe_files(qtbot, tmp_path, memory_keyring, monkeypatch):
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    from app.ui.main_window import MainWindow
    ctx = AppContext(tmp_path / "d.db", credentials=CredentialStore("SftpNames"), openssh=detect(probe_version=False))
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    page = w.pages["sftp"]
    jobs = []
    monkeypatch.setattr(page, "_add_job", jobs.append)
    toasts = []
    ctx.bus.toast.connect(lambda m, lvl: toasts.append((m, lvl)))
    out = tmp_path / "dl"
    out.mkdir()
    page._queue_downloads([RemoteEntry("C:evil.dll", "/x/C:evil.dll", False, 1, "", ""),
                           RemoteEntry("x:y", "/x/x:y", True, 0, "", ""),
                           RemoteEntry("..", "/x/..", True, 0, "", ""),
                           RemoteEntry("ok.txt", "/x/ok.txt", False, 1, "", "")], str(out))
    base = out.resolve()
    for job in jobs:
        assert Path(job.local_path).parent == base
    names = sorted(Path(j.local_path).name for j in jobs)
    if sys.platform == "win32":
        assert names == ["C_evil.dll", "ok.txt"]                  # folder "x:y" can't keep its name: skipped
        assert toasts and toasts[-1][1] == "warning" and "x:y" in toasts[-1][0]
    else:
        assert names == ["C_evil.dll", "ok.txt", "x:y"]
    assert all(Path(j.local_path).name != ".." for j in jobs)
    w.shutdown()
    ctx.close()
