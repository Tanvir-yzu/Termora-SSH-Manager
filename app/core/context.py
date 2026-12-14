"""Dependency container wiring database, repositories and services together."""
from __future__ import annotations

import logging
from pathlib import Path

from app.core.eventbus import EventBus
from app.core.openssh import OpenSSHInstallation, detect
from app.database.db import Database
from app.models.models import ActivityEntry, Server
from app.repositories.repositories import (ActivityRepository, CommandHistoryRepository,HistoryRepository, KeyRepository,
                                           MonitoringRepository, ServerRepository, SettingsRepository,
                                           SnippetRepository, TunnelRepository)
from app.security.credentials import CredentialStore
from app.services.host_keys import HostKeyService
from app.services.key_service import KeyService
from app.services.monitoring_service import MonitoringService
from app.services.sftp_service import SFTPService
from app.services.ssh_command import SSHCommandBuilder
from app.services.ssh_service import SSHService

log = logging.getLogger(__name__)


class AppContext:
    def __init__(self, db_path: Path | str, bus: EventBus | None = None,
                 credentials: CredentialStore | None = None, openssh: OpenSSHInstallation | None = None,
                 ai_credentials=None):
        self.bus = bus or EventBus()
        self.db = Database(db_path)
        self.settings = SettingsRepository(self.db)
        self.servers = ServerRepository(self.db)
        self.keys = KeyRepository(self.db)
        self.history = HistoryRepository(self.db)
        self.activity_repo = ActivityRepository(self.db)
        self.monitoring_repo = MonitoringRepository(self.db)
        self.snippets = SnippetRepository(self.db)
        self.tunnels = TunnelRepository(self.db)
        self.command_history = CommandHistoryRepository(self.db)
        self.credentials = credentials or CredentialStore()
        self.openssh = openssh or detect(self.settings.get("openssh_dir") or None)
        self._build_services()
        self._build_ai(ai_credentials)
        self._build_android()

    def _build_android(self) -> None:
        from app.android.manager import AndroidManager
        from app.android.repository import AndroidDeviceRepository
        from app.android.automation import AutomationRepository
        from app.android.notifications import NotificationCenter
        self.android_repo = AndroidDeviceRepository(self.db)
        self.android = AndroidManager(self.settings, self.android_repo)
        self.automation_repo = AutomationRepository(self.db)
        self.notifications = NotificationCenter(self.db, self.settings, self.bus)
        try:
            self.automation_repo.mark_interrupted()
        except Exception as e:  # noqa: BLE001 - never block start-up on history bookkeeping
            log.warning("Could not close interrupted automation runs: %s", e)

    def _build_services(self) -> None:
        self.builder = SSHCommandBuilder(self.openssh, self.settings, self.credentials)
        self.host_keys = HostKeyService(self.openssh, self.settings)
        self.ssh = SSHService(self.builder)
        self.sftp = SFTPService(self.builder)
        self.monitoring = MonitoringService(self.ssh)
        from app.terminal.share_registry import TerminalRegistry
        self.terminals = TerminalRegistry()         # open terminal panes (watched/typed into by plugins)
        from app.terminal.engine.engine_manager import TerminalEngineManager
        self.terminal_engines = TerminalEngineManager(self.settings)   # Python / Rust / Auto selection
        keys_dir = self.settings.get("keys_directory")
        self.key_service = KeyService(self.openssh, Path(keys_dir) if keys_dir else None)

    def _build_ai(self, ai_credentials=None) -> None:
        from app.ai.credentials import AICredentialManager
        from app.ai.manager import ProviderManager
        from app.ai.repository import AIProviderRepository
        from app.ai.service import AIService, ServiceOptions

        self.ai_repo = AIProviderRepository(self.db)
        self.ai_credentials = ai_credentials or AICredentialManager()
        self.ai_manager = ProviderManager(self.ai_repo, self.ai_credentials)
        self.ai = AIService(self.ai_manager, self.ai_repo, lambda: ServiceOptions(
            retries=int(self.settings.get("ai_max_retries")),
            fallback_enabled=bool(self.settings.get("ai_fallback_enabled"))))

    def redetect_openssh(self) -> OpenSSHInstallation:
        self.openssh = detect(self.settings.get("openssh_dir") or None)
        self._build_services()
        return self.openssh

    # -- convenience --------------------------------------------------------------------
    def log_activity(self, category: str, message: str, level: str = "info",
                     server: Server | None = None) -> None:
        try:
            entry: ActivityEntry = self.activity_repo.log(category, message, level,
                                                          server.id if server else None)
        except Exception as e:  # never let auditing break the action itself
            log.warning("Could not write activity log: %s", e)
            return
        log.log(logging.WARNING if level in ("warning", "error") else logging.INFO, "[%s] %s", category, message)
        self.bus.activity_logged.emit(entry)

    def apply_retention(self) -> None:
        try:
            self.history.prune(int(self.settings.get("history_retention_days")))
            self.activity_repo.prune(int(self.settings.get("history_retention_days")))
            self.monitoring_repo.prune(int(self.settings.get("monitoring_retention_days")))
            self.ai_repo.prune(int(self.settings.get("history_retention_days")))
            self.android_repo.prune(int(self.settings.get("adb_transfer_retention_days")))
        except Exception as e:
            log.warning("Retention cleanup failed: %s", e)

    def close(self) -> None:
        self.ai.cancel_all()
        self.db.close()
