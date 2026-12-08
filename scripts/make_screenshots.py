"""Regenerate the README screenshots in docs/screenshots/.

    venv\\Scripts\\python.exe scripts\\make_screenshots.py

Runs the real GUI against the local fake SSH server (tests/integration/fake_sshd.py) with an isolated demo
home folder and data directory, so no personal files, keys, user names or host names end up in the images.
Requires paramiko (requirements-dev.txt).
"""
from __future__ import annotations

import os
import shutil
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "screenshots"
DEMO = ROOT / "build" / "screenshot-demo"          # build/ is git-ignored
HOME = DEMO / "home" / "alex"
DATA = DEMO / "data"

shutil.rmtree(DEMO, ignore_errors=True)
for d in (HOME / ".ssh", DATA):
    d.mkdir(parents=True, exist_ok=True)
for var in ("USERPROFILE", "HOME"):
    os.environ[var] = str(HOME)
os.environ["PROMPT"] = "$P$G"                       # no "(venv)" prefix in CMD
os.environ.pop("VIRTUAL_ENV", None)
os.environ["OSM_DATA_DIR"] = str(DATA)
socket.gethostname = lambda: "workstation"           # shown on the dashboard's "This PC" card

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402
from app.core.context import AppContext  # noqa: E402
from app.core.logging_setup import setup_logging  # noqa: E402
from app.models.models import AuthMethod, Server  # noqa: E402
from app.services.key_service import KeyService  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.pages import dashboard_page  # noqa: E402
from app.ui.themes.theme import apply_theme  # noqa: E402
from tests.integration.fake_sshd import FakeSSHServer  # noqa: E402

dashboard_page._display_name = lambda: "Alex"


def demo_files() -> Path:
    """A small, believable home folder for the SFTP local pane, and a remote tree for the server pane."""
    for rel, text in {
        "projects/webapp/app.py": "print('hello')\n",
        "projects/webapp/requirements.txt": "flask\n",
        "projects/webapp/README.md": "# webapp\n",
        "Documents/notes.md": "# notes\n",
        "Downloads/backup-2026-12-01.tar.gz": "x" * 48_000,
        "nginx.conf": "server {}\n",
        "deploy.sh": "#!/bin/sh\n",
    }.items():
        p = HOME / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    remote = DEMO / "remote"
    for rel, text in {
        "var/www/site/index.html": "<h1>ok</h1>\n",
        "etc/nginx/nginx.conf": "events {}\n",
        "app/main.py": "print('hi')\n" * 40,
        "app/docker-compose.yml": "services: {}\n" * 20,
        "logs/access.log": "GET / 200\n" * 900,
        "README.md": "# production web\n",
        "deploy.sh": "#!/bin/sh\necho deploy\n",
    }.items():
        p = remote / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return remote


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    setup_logging(config.log_dir())
    app = QApplication(sys.argv)
    ctx = AppContext(config.database_path())
    remote_root = demo_files()
    key = KeyService(ctx.openssh, HOME / ".ssh").generate("ed25519", "id_ed25519", comment="alex@workstation")
    srv = FakeSSHServer(remote_root, username="deploy", authorized_pubkeys=[Path(str(key) + ".pub").read_text()]).start()
    ctx.settings.set("known_hosts_file", str(HOME / ".ssh" / "known_hosts"))
    ctx.host_keys.trust(ctx.host_keys.scan("127.0.0.1", srv.port))
    ctx.keys.create(ctx.key_service.build_model(key, "workstation"))
    k = ctx.keys.get_by_path(str(key))
    web = ctx.servers.create(Server(name="Production web 01", host="127.0.0.1", port=srv.port, username="deploy",
                                    auth_method=AuthMethod.KEY, key_id=k.id, private_key_path=str(key),
                                    group_name="Production", favorite=True, description="nginx + gunicorn"))
    ctx.servers.create(Server(name="Database primary", host="192.0.2.20", port=2222, username="postgres",
                              group_name="Production", connect_timeout=3, description="PostgreSQL 16"))
    ctx.servers.create(Server(name="Staging", host="192.0.2.30", username="deploy", group_name="Staging",
                              connect_timeout=3))
    ctx.servers.create(Server(name="Raspberry Pi", host="192.0.2.40", username="pi", group_name="Home lab",
                              connect_timeout=3))
    ctx.settings.set("confirm_on_close_sessions", False)
    apply_theme(app, "dark")
    w = MainWindow(ctx)
    w.sb_data.setText("Data: ~/termora")
    w.resize(1500, 920)
    w.show()
    w.start()
    steps: list[tuple[int, object]] = []

    def shot(name: str) -> None:
        w.grab().save(str(OUT / f"{name}.png"))
        print("saved", name, flush=True)

    def step(delay: int):
        def deco(fn):
            steps.append((delay, fn))
            return fn
        return deco

    @step(3000)
    def dashboard():
        w.navigate("dashboard")

    @step(2500)
    def dash_shot():
        shot("dashboard")
        w.navigate("servers")
        w.pages["servers"].select_server(web.id)

    @step(800)
    def servers_shot():
        shot("servers")
        ctx.bus.open_terminal.emit(web.id)

    @step(3500)
    def terminal_local():
        tab = w.pages["terminal"].tabs_list()[0]
        tab.session.write("uptime\r")
        page = w.pages["terminal"]
        left = page.open_local("cmd", str(ROOT))
        QTimer.singleShot(2500, lambda: left.session.write("git log --oneline -12\r"))
        QTimer.singleShot(3000, lambda: page.split_pane(left, Qt.Horizontal))
        if page.side.isVisible():
            page.btn_snippets.click()

    @step(6500)
    def terminal_split():
        page = w.pages["terminal"]
        panes = [p for p in page.tabs_list() if not p.is_ssh]
        if len(panes) > 1:
            panes[-1].session.write("ssh -V\r")

    @step(2500)
    def terminal_shot():
        shot("terminal")
        ctx.bus.open_sftp.emit(web.id)

    @step(3500)
    def sftp_shot():
        page = w.pages["sftp"]
        if not page.quick.isHidden():
            page.quick.setVisible(False)
        page.local_cd(str(HOME))
        QTimer.singleShot(1200, lambda: (shot("sftp"), w.pages["monitoring"].open_server(web.id),
                                         w.monitors.start(web.id, 5)))
        # added now so the "Sharing ..." toast is gone before the LAN Share screenshot
        QTimer.singleShot(2000, lambda: w.pages["share"].share_paths(
            [str(HOME / "projects"), str(HOME / "Downloads" / "backup-2026-12-01.tar.gz"), str(HOME / "nginx.conf")]))

    @step(22000)
    def monitoring_shot():
        w.pages["monitoring"]._select(web.id)
        shot("monitoring")
        w.navigate("share")

    @step(1000)
    def share_shot():
        shot("lan_share")
        w.set_theme("light")
        w.navigate("dashboard")

    @step(1500)
    def light_shot():
        shot("dashboard_light")
        w.navigate("terminal")

    @step(800)
    def light_term():
        shot("terminal_light")

    @step(500)
    def finish():
        for p in list(w.pages["terminal"].tabs_list()):
            p.disconnect() if p.is_ssh else None
        w.set_theme("dark")
        w.close()

    def run(i: int = 0) -> None:
        if i >= len(steps):
            return
        delay, fn = steps[i]

        def go():
            try:
                fn()
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                w.close()
                return
            run(i + 1)
        QTimer.singleShot(delay, go)

    run()
    app.exec()
    srv.stop()
    ctx.close()
    print(f"screenshots: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
