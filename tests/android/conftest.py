from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
FAKE_ADB = [sys.executable, str(HERE / "fake_adb.py")]
FAKE_SCRCPY = [sys.executable, str(HERE / "fake_scrcpy.py")]

USB1 = {"serial": "R58M12ABCDE", "state": "device", "model": "SM_S918B", "usb": "1-1", "tid": 1}
USB2 = {"serial": "2A291FDH300", "state": "device", "model": "Pixel_7", "usb": "1-2", "tid": 2}


class FakeAdb:
    def __init__(self, base: Path):
        self.base = base
        self.command = list(FAKE_ADB)
        self.scrcpy = list(FAKE_SCRCPY)

    @property
    def state(self) -> dict:
        import time
        p = self.base / "state.json"
        for _ in range(50):              # the fake replaces the file atomically; Windows may refuse a read meanwhile
            try:
                return json.loads(p.read_text("utf-8")) if p.exists() else {}
            except (PermissionError, ValueError):
                time.sleep(0.02)
        return json.loads(p.read_text("utf-8"))

    def set(self, **kw) -> None:
        st = self.state
        st.update(kw)
        (self.base / "state.json").write_text(json.dumps(st), "utf-8")

    def storage(self, serial: str) -> Path:
        p = self.base / "storage" / serial.replace(":", "_")
        p.mkdir(parents=True, exist_ok=True)
        return p

    def calls(self) -> list[list[str]]:
        p = self.base / "calls.log"
        return [json.loads(x) for x in p.read_text("utf-8").splitlines()] if p.exists() else []

    def scrcpy_calls(self) -> list[dict]:
        p = self.base / "scrcpy_calls.log"
        return [json.loads(x) for x in p.read_text("utf-8").splitlines()] if p.exists() else []


@pytest.fixture
def fake(tmp_path, monkeypatch) -> FakeAdb:
    base = tmp_path / "fakeadb"
    base.mkdir()
    monkeypatch.setenv("FAKE_ADB_DIR", str(base))
    f = FakeAdb(base)
    f.set(devices=[])
    return f
