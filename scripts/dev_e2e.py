"""Developer end-to-end check: drives the real GUI against the local fake SSH server.

    venv\\Scripts\\python.exe scripts\\dev_e2e.py OUTPUT_DIR

Uses an isolated data directory, generates a throwaway key, seeds servers,
opens a terminal session (types a command), opens SFTP, starts monitoring,
toggles the light theme and saves a screenshot after each step. Exit code 0
means every automated assertion passed. Requires paramiko (requirements-dev.txt).
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="osm_e2e_"))
OUT.mkdir(parents=True, exist_ok=True)
DATA = Path(tempfile.mkdtemp(prefix="osm_e2e_data_"))
os.environ["OSM_DATA_DIR"] = str(DATA)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import config  # noqa: E402
from app.core.context import AppContext  # noqa: E402
from app.core.logging_setup import setup_logging  # noqa: E402
from app.models.models import AuthMethod, Server  # noqa: E402
from app.services.key_service import KeyService  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.themes.theme import apply_theme  # noqa: E402
from tests.integration.fake_sshd import FakeSSHServer  # noqa: E402

failures: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("PASS " if cond else "FAIL ") + msg, flush=True)
    if not cond:
        failures.append(msg)


def main() -> int:
    setup_logging(config.log_dir())
    app = QApplication(sys.argv)
    ctx = AppContext(config.database_path())
    key = KeyService(ctx.openssh, DATA / "keys").generate("ed25519", "id_e2e", comment="e2e")
    remote_root = DATA / "remote"
    (remote_root / "projects").mkdir(parents=True)
    (remote_root / "README.md").write_text("# hello from the fake server\n")
    (remote_root / "deploy.sh").write_text("#!/bin/sh\necho deploy\n")
    srv = FakeSSHServer(remote_root, authorized_pubkeys=[Path(str(key) + ".pub").read_text()]).start()
    ctx.settings.set("known_hosts_file", str(DATA / "known_hosts"))
    ctx.host_keys.trust(ctx.host_keys.scan("127.0.0.1", srv.port))
    ctx.keys.create(ctx.key_service.build_model(key, "e2e-key"))
    k = ctx.keys.get_by_path(str(key))
    local = ctx.servers.create(Server(name="Local test server", host="127.0.0.1", port=srv.port, username="tester",
                                      auth_method=AuthMethod.KEY, key_id=k.id, private_key_path=str(key),
                                      group_name="Lab", favorite=True, description="paramiko fake sshd for E2E"))
    ctx.servers.create(Server(name="Production web 01", host="192.0.2.10", username="deploy", group_name="Production",
                              connect_timeout=3, description="TEST-NET address (unreachable on purpose)"))
    ctx.servers.create(Server(name="Database primary", host="192.0.2.20", port=2222, username="postgres",
                              group_name="Production", connect_timeout=3))
    ctx.settings.set("confirm_on_close_sessions", False)
    apply_theme(app, "dark")
    w = MainWindow(ctx)
    w.resize(1500, 920)
    w.show()
    w.start()

    steps = []

    def shot(name: str) -> None:
        w.grab().save(str(OUT / f"{len(list(OUT.glob('*.png'))):02d}_{name}.png"))

    def step(delay: int):
        def deco(fn):
            steps.append((delay, fn))
            return fn
        return deco

    @step(2500)
    def dashboard():
        check(w.status.state(local.id) == "online", "status probe marks fake server online")
        check(w.status.state(local.id + 1) in ("offline", "unknown"), "unreachable server not online")
        w.navigate("dashboard")

    @step(600)
    def dash_shot():
        shot("dashboard")
        w.navigate("servers")
        w.pages["servers"].select_server(local.id)

    @step(600)
    def servers_shot():
        shot("servers")
        ctx.bus.open_terminal.emit(local.id)

    @step(3500)
    def terminal_typed():
        tab = w.pages["terminal"].tabs_list()[0]
        check(tab.state == "connected", f"terminal connected (state={tab.state})")
        check("Welcome to fake-sshd" in "\n".join(tab.term.view.screen.display), "remote banner rendered by emulator")
        tab.session.write("uname -a\r")

    @step(1500)
    def terminal_shot():
        tab = w.pages["terminal"].tabs_list()[0]
        check("you typed: uname -a" in "\n".join(tab.term.view.screen.display), "keyboard input round-trips via ConPTY")
        check(w.pages["terminal"].active_count() == 1, "active session counted")
        shot("terminal")
        ctx.bus.open_sftp.emit(local.id)

    @step(3500)
    def sftp_shot():
        page = w.pages["sftp"]
        names = [e.name for e in page.remote_model.entries]
        check(page.server is not None and "README.md" in names and "projects" in names, f"SFTP listing {names}")
        upload = DATA / "upload_me.txt"
        upload.write_text("uploaded through the GUI transfer queue\n")
        page._queue_uploads([str(upload)], "/")
        shot("sftp")
        w.pages["monitoring"].open_server(local.id)
        w.monitors.start(local.id, 5)

    @step(9000)
    def monitoring_shot():
        last = w.monitors.last.get(local.id)
        check(last is not None and last.ssh_ok and last.mem_percent == 50.0, "monitoring snapshot collected")
        check(len(ctx.monitoring_repo.history(local.id)) >= 1, "snapshot persisted")
        check((remote_root / "upload_me.txt").is_file(), "GUI transfer queue uploaded file")
        check(all(j.status == "done" for j in w.pages["sftp"].jobs), "transfer job marked done")
        w.pages["monitoring"]._select(local.id)
        shot("monitoring")
        w.navigate("keys")

    @step(1500)
    def keys_shot():
        shot("keys")
        w.navigate("history")

    @step(600)
    def history_shot():
        check(len(ctx.history.recent()) >= 2, "connection history recorded")
        shot("history")
        w.set_theme("light")
        w.navigate("dashboard")

    @step(1200)
    def light_shot():
        shot("dashboard_light")
        w.navigate("terminal")

    @step(600)
    def light_term():
        shot("terminal_light")
        w.navigate("settings")

    @step(600)
    def settings_shot():
        shot("settings_light")
        tab = w.pages["terminal"].tabs_list()[0]
        tab.disconnect()
        check(not tab.running and w.pages["terminal"].active_count() == 0, "disconnect cleans up the session")
        w.navigate("store")

    @step(4000)
    def plugin_store():
        # The real registry may not exist yet: the page must show a catalog, an empty state or a clean
        # "not reachable" state, never crash. The start policy must be installed before plugins start.
        page = w.pages["store"]
        shot("plugin_store_light")
        check(page.isVisible(), "plugin store page opens")
        check(w.plugins.start_policy is not None, "plugin store start policy installed")
        check(page.discover.stack.currentIndex() in (0, 1, 2), "plugin store shows loading, results or a state")

    @step(800)
    def finish():
        w.set_theme("dark")
        w.close()

    def run(i: int = 0) -> None:
        if i >= len(steps):
            return
        delay, fn = steps[i]

        def go():
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                failures.append(f"{fn.__name__}: {e}")
                w.close()
                return
            run(i + 1)
        QTimer.singleShot(delay, go)

    run()
    app.exec()
    srv.stop()
    ctx.close()
    print(f"screenshots: {OUT}")
    print("RESULT:", "OK" if not failures else f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
