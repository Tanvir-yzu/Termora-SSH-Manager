"""Termora SSH Manager entry point.

Usage:
    python main.py                      start the application
    python main.py --screenshot DIR     (diagnostics) render every page to PNG files and exit
    python main.py --smoke-test         (diagnostics) start, show the window briefly and exit 0
"""
from __future__ import annotations

import ctypes
import logging
import sys
import traceback
from pathlib import Path


def _run_gui(argv: list[str]) -> int:
    import config
    from app.core.logging_setup import setup_logging

    setup_logging(config.log_dir())
    log = logging.getLogger("termora")
    log.info("Starting %s %s (frozen=%s)", config.APP_NAME, config.APP_VERSION, config.IS_FROZEN)

    if config.IS_WINDOWS:
        # Match the installer shortcuts across upgrades, before creating any windows.
        try:
            ctypes.oledll.shell32.SetCurrentProcessExplicitAppUserModelID("Termora.SSHManager")
        except OSError:
            log.warning("Could not set the Windows taskbar identity", exc_info=True)

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv)
    app.setApplicationName(config.APP_NAME)
    app.setApplicationVersion(config.APP_VERSION)
    app.setOrganizationName(config.APP_ORG)

    # "termora" typed in Explorer / Win+R / "Open in Termora": open a terminal in that folder.
    import os

    from app.core import launch, single_instance
    internal = launch.is_internal(argv)
    request = None if internal else launch.parse_launch(argv[1:], os.getcwd(), config.app_base_dir())
    if request is None and not internal and "--no-terminal" not in argv:
        # Started through the shortcut (e.g. the "Termora.lnk" suggestion under Explorer's address bar):
        # if a File Explorer window is in front, open the terminal in the folder it shows.
        from app.core.explorer_folder import foreground_explorer_folder
        folder = foreground_explorer_folder()
        if folder:
            request = launch.LaunchRequest(None, folder)
    log.info("Launch: cwd=%s args=%s -> %s", os.getcwd(), argv[1:],
             f"terminal in {request.directory} ({request.shell or 'default shell'})" if request else "app only")
    pipe = single_instance.server_name(str(config.data_dir()))
    if not internal:
        payload = ({"action": "open_terminal", "shell": request.shell, "dir": request.directory} if request
                   else {"action": "activate"})
        try:
            ctypes.windll.user32.AllowSetForegroundWindow(-1)   # let the running window come to the front
        except Exception:
            pass
        if single_instance.send_to_running(pipe, payload):
            log.info("Handed the request to the running instance")
            return 0

    from app.core.context import AppContext
    from app.core.errors import AppError
    from app.ui.main_window import MainWindow
    from app.ui.themes.theme import apply_theme

    app.setWindowIcon(MainWindow.app_icon())

    def excepthook(exc_type, exc, tb):
        if isinstance(exc, KeyboardInterrupt):
            log.info("KeyboardInterrupt received — shutting down")
            app.quit()
            return
        log.error("Unhandled exception:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))
        try:
            from app.ui.components.widgets import show_error
            show_error(None, "Unexpected error", exc if isinstance(exc, AppError) else
                       f"{exc_type.__name__}: {exc}\n\nDetails were written to the log file.")
        except Exception:
            pass

    sys.excepthook = excepthook

    try:
        ctx = AppContext(config.database_path())
    except AppError as e:
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(None, config.APP_NAME, f"Could not start: {e.user_message}")
        return 1
    apply_theme(app, ctx.settings.get("theme"))
    window = MainWindow(ctx)
    if not internal and ctx.settings.get("startup_intro"):
        from app.ui.components.startup_intro import StartupIntro
        StartupIntro(window, window.app_logo(120))
    window.show()
    window.start()
    instance = single_instance.InstanceServer(app)
    if not internal:
        instance.listen(pipe)
        instance.received.connect(window.handle_remote_request)
        window.pages["about"].start_updates()
    if request is not None:
        QTimer.singleShot(200, lambda: window.open_local_terminal(request.shell, request.directory))

    if "--smoke-test" in argv:
        QTimer.singleShot(2500, window.close)
    if "--screenshot" in argv:
        out = Path(argv[argv.index("--screenshot") + 1])
        out.mkdir(parents=True, exist_ok=True)
        keys = [k for k in window.pages]

        def shoot(i: int = 0) -> None:
            if i >= len(keys):
                ctx.settings.set("confirm_on_close_sessions", ctx.settings.get("confirm_on_close_sessions"))
                window.close()
                return
            window.navigate(keys[i])
            QTimer.singleShot(700, lambda: (window.grab().save(str(out / f"{i:02d}_{keys[i]}.png")), shoot(i + 1)))

        QTimer.singleShot(1500, shoot)

    code = app.exec()
    updates = window.pages["about"]
    ready = updates.update_on_exit() if not internal and code == 0 else None
    if ready:
        ctx.settings.set("app_update_from", config.APP_VERSION)
    ctx.close()
    if ready:
        from app.services.app_updates import launch_installer
        try:
            launch_installer(ready, updates.restart_requested)
        except (OSError, ValueError) as exc:
            log.error("Could not start update: %s", exc)
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(None, "Termora update", f"Update could not start. {exc}")
    log.info("Exited with code %s", code)
    return code


def _self_test_pty() -> int:
    """Packaging check: run a fixed command through ConPTY and verify its output.

    Exit 0 = PTY works. Used by scripts/build.ps1 against the frozen executable, because a
    missing pywinpty helper (OpenConsole.exe) only breaks terminals in packaged builds.
    """
    import os
    import time

    from app.terminal.ptyproc import PtyProcess

    marker = "OSM_PTY_SELF_TEST_OK"
    if sys.platform == "win32":
        argv = [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"), "/c", "echo", marker]
    else:
        argv = ["/bin/sh", "-c", f"echo {marker}"]
    proc = PtyProcess.spawn(argv, dimensions=(24, 80))
    out, deadline = "", time.time() + 15
    while time.time() < deadline and marker not in out:
        try:
            out += proc.read(4096)
        except EOFError:
            break
    deadline = time.time() + 5
    while proc.isalive() and time.time() < deadline:
        time.sleep(0.05)
    ok = marker in out and proc.exitstatus == 0
    if not ok:
        try:
            import config
            (config.log_dir() / "pty_self_test.txt").write_text(
                f"exit={proc.exitstatus}\noutput={out!r}\n", encoding="utf-8")
        except Exception:
            pass
    return 0 if ok else 3


def _self_test_keyring() -> int:
    """Packaging check: write, read and delete a throwaway Windows Credential Manager entry.

    Uses a separate service name so no real saved password is touched. Exit 0 = OK.
    """
    import uuid

    from app.security.credentials import CredentialStore

    store = CredentialStore("OpenSSHManager-SelfTest")
    key, secret = 999_999_999, uuid.uuid4().hex
    try:
        store.set_password(key, secret)
        ok = store.get_password(key) == secret
    except Exception as e:  # noqa: BLE001
        ok = False
        try:
            import config
            (config.log_dir() / "keyring_self_test.txt").write_text(f"{type(e).__name__}: {e}\n", encoding="utf-8")
        except Exception:
            pass
    try:
        store.delete_password(key)
    except Exception:
        pass
    return 0 if ok else 4


def _self_test_plugins() -> int:
    """Packaging check: start the bundled Broadcast plugin in termora-plugin-host and talk to it.

    Uses a throwaway data folder. Verifies the authenticated JSON-RPC session, the plugin API inside the
    host (the plugin renders its panel) and shutdown. Exit 0 = OK; details in logs/plugins_self_test.txt.
    """
    import tempfile
    import time
    from pathlib import Path

    from PySide6.QtCore import QCoreApplication

    import config
    app = QCoreApplication.instance() or QCoreApplication(sys.argv)
    report: list[str] = []
    ok = False
    tmp = Path(tempfile.mkdtemp(prefix="termora_plugin_selftest_"))
    try:
        from app.core.context import AppContext
        from app.core.openssh import detect
        from app.plugins.manager import PluginManager
        ctx = AppContext(tmp / "t.db", openssh=detect(probe_version=False))
        pm = PluginManager(ctx, root=tmp / "plugins", bundled=config.resource_dir() / "plugins")
        from app.plugins import sandbox as sb
        from app.services.plugin_store.store_service import PluginStoreService
        store = PluginStoreService(ctx, pm, cache_root=tmp / "store-cache")     # frozen imports + start policy
        report.append(f"plugin store: registry {store.registry.slug}; isolation: {sb.detect().summary}")
        found = {d["manifest"].id: d for d in pm.discover()}
        report.append(f"bundled: {sorted(found)}")
        p = pm.install_bundled(found["com.termora.broadcast"]["path"])
        pm.set_permissions(p.id, {perm: True for perm in p.manifest.permissions})
        pm.set_enabled(p.id, True)
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline and pm.state(p.id)[0] not in ("running", "failed"):
            app.processEvents()
            time.sleep(0.05)
        while time.monotonic() < deadline and (p.id, "broadcast") not in pm.panel_specs:
            app.processEvents()
            time.sleep(0.05)
        state = pm.state(p.id)
        rt = pm.runtimes.get(p.id)
        report.append(f"state: {state}; restricted: {bool(rt and rt.process and rt.process.restricted)}; "
                      f"sandboxed: {bool(rt and rt.process and rt.process.sandboxed)}")
        ok = state[0] == "running" and pm.ping(p.id) and (p.id, "broadcast") in pm.panel_specs
        report.append(f"ping/panel: {ok}")
        report.extend(f"log: {e['level']} {e['message'][:300]}" for e in reversed(pm.logger.entries(p.id, 30)))
        pm.shutdown()
        ctx.close()
    except Exception as e:  # noqa: BLE001 - reported in the log file
        report.append(f"{type(e).__name__}: {e}")
    try:
        (config.log_dir() / "plugins_self_test.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
    except OSError:
        pass
    return 0 if ok else 5


def _restore_child_environment() -> None:
    """Frozen Linux build: PyInstaller points ``LD_LIBRARY_PATH`` at the bundled libraries. Programs we
    start (ssh, sftp, the user's shell) must use the system's own libraries, so put the original back.
    The running app is unaffected: the dynamic loader only reads the variable at process start."""
    import os

    if not getattr(sys, "frozen", False) or sys.platform == "win32":
        return
    for var in ("LD_LIBRARY_PATH",):
        orig = os.environ.pop(var + "_ORIG", None)
        if orig:
            os.environ[var] = orig
        else:
            os.environ.pop(var, None)


def _self_test_engines() -> int:
    """Packaging check for the terminal engines: a real PTY session through each available engine.

    Exit 0 = the Python engine works and, if the native engine is bundled, it loads and works too.
    A build without the Rust engine is valid (Auto mode then uses Python); a bundled but broken one
    is not. Results are written to logs/engine_self_test.txt.
    """
    from app.terminal.engine.python_backend import PythonBackend
    from app.terminal.engine.rust_backend import RustBackend

    lines, code = [], 0
    for backend in (PythonBackend(), RustBackend()):
        h = backend.health_check(deep=True)
        lines.append(f"{h.engine}: {h.status} version={h.version!r} {h.detail} {h.facts}")
        if h.engine == "python" and not h.healthy:
            code = 3
        if h.engine == "rust" and h.available and not h.healthy:
            code = 4
    try:
        import config
        (config.log_dir() / "engine_self_test.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass
    return code


def main() -> int:
    _restore_child_environment()
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test-engines":
        return _self_test_engines()
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test-pty":
        return _self_test_pty()
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test-keyring":
        return _self_test_keyring()
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test-plugins":
        return _self_test_plugins()
    if len(sys.argv) > 1 and sys.argv[1] == "--askpass":
        from app.security.askpass import main as askpass_main
        return askpass_main(sys.argv[2:])
    return _run_gui(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
