"""Developer Center: guides, manifest validator, submission generator and submission status."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.errors import AppError
from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store import submission as subm
from app.ui.components.widgets import button, error_text, hbox, label
from app.workers.tasks import run_task

GUIDE = """
<h3>1. Create the plugin</h3>
<p>A plugin is a folder with <code>termora-plugin.json</code> and a Python entry file. It runs in its own process
and talks to Termora only through the <code>termora_plugin</code> API, with the permissions the user grants.
See <b>docs/PLUGIN_DEVELOPER_GUIDE.md</b>. Start from the bundled <i>Broadcast Command</i> plugin.</p>
<h3>2. Test it locally</h3>
<p>Settings → Plugins → <b>Install from ZIP…</b>, grant permissions, enable, and watch the plugin log.</p>
<h3>3. Publish a GitHub Release</h3>
<p>Push the plugin to a <b>public</b> GitHub repository you own. Zip the folder (manifest at the root), create a release
(e.g. tag <code>v1.0.0</code>) and attach the ZIP. Never replace an asset; publish a new version instead. Turn on
<i>immutable releases</i> if you can.</p>
<h3>4. Submit to the registry</h3>
<p>Use <b>Submit plugin</b> to check the ZIP, compute its SHA-256 and generate <code>submissions/&lt;id&gt;.json</code>.
Open the pull request on GitHub. GitHub Actions validates it, then a maintainer reviews the code. Automated checks are
not a security approval.</p>
<h3>Rules</h3>
<ul><li>Never ask users for passwords, private keys or API tokens.</li>
<li>Request only the permissions you need, and explain sensitive ones in <code>permission_details</code>.</li>
<li>Source code only: no binaries, no obfuscation, no downloading code at run time.</li></ul>
"""


def _scroll(w: QWidget) -> QScrollArea:
    s = QScrollArea()
    s.setWidgetResizable(True)
    s.setFrameShape(QFrame.NoFrame)
    w.setObjectName("ScrollContent")
    s.setWidget(w)
    return s


class DeveloperView(QWidget):
    def __init__(self, store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.report: subm.PackageReport | None = None
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        tabs.addTab(self._guide_tab(), "Create plugin guide")
        tabs.addTab(self._validator_tab(), "Manifest validator")
        tabs.addTab(self._submit_tab(), "Submit plugin")
        tabs.addTab(self._status_tab(), "Submission status")
        v.addWidget(tabs)

    # -- guide --------------------------------------------------------------------------------------------
    def _guide_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 12, 8, 4)
        g = label(GUIDE, wrap=True)
        g.setTextFormat(Qt.RichText)
        v.addWidget(g)
        reg = self.store.registry
        links = QHBoxLayout()
        links.addWidget(button("Registry repository", "globe", on_click=lambda: _open(reg.repository_url)))
        links.addWidget(button("Contributing guide", "file",
                               on_click=lambda: _open(f"{reg.repository_url}/blob/{reg.ref}/CONTRIBUTING.md")))
        links.addWidget(button("Publishing policy", "shield",
                               on_click=lambda: _open(f"{reg.repository_url}/blob/{reg.ref}/policies/"
                                                      "publishing-policy.md")))
        links.addWidget(button("GitHub: create a release", "upload",
                               on_click=lambda: _open("https://docs.github.com/repositories/releasing-projects-on-"
                                                      "github/managing-releases-in-a-repository")))
        links.addStretch(1)
        v.addLayout(links)
        v.addStretch(1)
        return _scroll(w)

    # -- validator ----------------------------------------------------------------------------------------
    def _validator_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 12, 8, 4)
        v.setSpacing(10)
        v.addWidget(label("Check a plugin ZIP or folder exactly as Termora checks it before installing, or paste a "
                          "manifest. Plugin code is never run.", "subtle", wrap=True))
        v.addLayout(hbox(button("Check ZIP…", "package", "primary", on_click=self._pick_zip),
                         button("Check folder…", "folder", on_click=self._pick_folder), None))
        self.manifest_edit = QPlainTextEdit()
        self.manifest_edit.setPlaceholderText('{"id": "com.example.plugin", "name": "...", "version": "1.0.0", '
                                              '"api_version": 1, "entry": "plugin.py", "permissions": []}')
        self.manifest_edit.setMaximumHeight(150)
        v.addWidget(self.manifest_edit)
        v.addLayout(hbox(button("Validate pasted manifest", "check", on_click=self._validate_text), None))
        self.result = label("", wrap=True, selectable=True)
        self.result.setTextFormat(Qt.RichText)
        v.addWidget(self.result)
        v.addStretch(1)
        return _scroll(w)

    def _pick_zip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Plugin ZIP", "", "Plugin ZIP (*.zip)")
        if path:
            self._inspect(path)

    def _pick_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Plugin folder")
        if path:
            self._inspect(path)

    def _inspect(self, path: str) -> None:
        self.result.setText("Checking…")
        run_task(subm.inspect_package, path, on_done=self._show_report,
                 on_error=lambda e: self.result.setText(escape(error_text(e))), context=self)

    def _show_report(self, rep: subm.PackageReport) -> None:
        self.report = rep if rep.ok and rep.sha256 else self.report
        parts = []
        if rep.ok and rep.manifest:
            m = rep.manifest
            parts.append(f"<b style='color:#22c55e'>✓ Valid plugin</b> — {escape(m.name)} {escape(m.version)} "
                         f"(<code>{escape(m.id)}</code>), API {m.api_version}")
            parts.append("Permissions: " + (escape(", ".join(m.permissions)) or "none"))
            if rep.sha256:
                parts.append(f"SHA-256: <code>{rep.sha256}</code> · {rep.size} bytes")
            parts.append(f"{len(rep.files)} file(s)")
        for e in rep.errors:
            parts.append(f"<b style='color:#ef4444'>✗ {escape(e)}</b>")
        for w in rep.warnings:
            parts.append(f"⚠ {escape(w)}")
        if rep.advisory:
            parts.append("<b>Advisory scan</b> (hints for reviewers, not a verdict):")
            parts += [f"• {escape(a)}" for a in rep.advisory[:40]]
        self.result.setText("<br>".join(parts))
        if rep.ok and rep.sha256:
            self._fill_submission(rep)

    def _validate_text(self) -> None:
        try:
            m = subm.validate_manifest_text(self.manifest_edit.toPlainText())
            self.result.setText(f"<b style='color:#22c55e'>✓ Valid manifest</b> — {escape(m.name)} "
                                f"{escape(m.version)}, permissions: {escape(', '.join(m.permissions)) or 'none'}")
        except AppError as e:
            self.result.setText(f"<b style='color:#ef4444'>✗ {escape(e.user_message)}</b>")

    # -- submit -------------------------------------------------------------------------------------------
    def _submit_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 12, 8, 4)
        v.setSpacing(10)
        v.addWidget(label("1. Check your release ZIP (computes the SHA-256)  2. Fill in the release details  "
                          "3. Generate the submission  4. Open GitHub and create the pull request.", "subtle",
                          wrap=True))
        self.zip_label = label("No ZIP checked yet.", "muted")
        v.addLayout(hbox(button("Check ZIP…", "package", "primary", on_click=self._pick_zip), self.zip_label, None))
        form = QFormLayout()
        form.setSpacing(8)
        self.f_repo = QLineEdit()
        self.f_repo.setPlaceholderText("https://github.com/you/your-plugin")
        self.f_tag = QLineEdit()
        self.f_tag.setPlaceholderText("v1.0.0")
        self.f_asset = QLineEdit()
        self.f_asset.setPlaceholderText("your-plugin-1.0.0.zip (the asset name on the release)")
        self.f_publisher = QLineEdit()
        self.f_category = QComboBox()
        for c in cs.CATEGORIES:
            self.f_category.addItem(c.capitalize(), c)
        self.f_tags = QLineEdit()
        self.f_tags.setPlaceholderText("comma separated, e.g. servers, uptime")
        self.f_license = QLineEdit("MIT")
        self.f_icon = QLineEdit()
        self.f_icon.setPlaceholderText("optional https://raw.githubusercontent.com/... PNG")
        self.f_changelog = QLineEdit()
        plat = QHBoxLayout()
        self.f_win = QCheckBox("Windows")
        self.f_linux = QCheckBox("Linux")
        self.f_win.setChecked(True)
        self.f_linux.setChecked(True)
        plat.addWidget(self.f_win)
        plat.addWidget(self.f_linux)
        plat.addStretch(1)
        for k, wdg in (("Repository", self.f_repo), ("Release tag", self.f_tag), ("Asset name", self.f_asset),
                       ("Publisher name", self.f_publisher), ("Category", self.f_category), ("Tags", self.f_tags),
                       ("License", self.f_license), ("Icon URL", self.f_icon), ("Changelog", self.f_changelog)):
            form.addRow(k, wdg)
        form.addRow("Platforms", plat)
        v.addLayout(form)
        self.sub_error = label("", "danger", wrap=True)
        v.addWidget(self.sub_error)
        self.sub_out = QPlainTextEdit()
        self.sub_out.setReadOnly(True)
        self.sub_out.setMinimumHeight(200)
        v.addLayout(hbox(button("Generate submission", "braces", "primary", on_click=self._generate), None))
        v.addWidget(self.sub_out)
        self.copy_btn = button("Copy", "copy", on_click=self._copy)
        self.open_btn = button("Open GitHub to submit", "globe", on_click=self._open_submit)
        self.copy_btn.setEnabled(False)
        self.open_btn.setEnabled(False)
        v.addLayout(hbox(self.copy_btn, self.open_btn, None))
        v.addWidget(label("GitHub opens a new file in submissions/ (it forks the registry for you). Paste the JSON, "
                          "commit to a new branch and open the pull request with the plugin-submission template.",
                          "subtle", wrap=True))
        v.addStretch(1)
        return _scroll(w)

    def _fill_submission(self, rep: subm.PackageReport) -> None:
        m = rep.manifest
        self.zip_label.setText(f"{m.name} {m.version} · SHA-256 {rep.sha256[:16]}…")
        if not self.f_tag.text():
            self.f_tag.setText(f"v{m.version}")
        if not self.f_publisher.text():
            self.f_publisher.setText(m.author)
        if m.homepage.startswith("https://github.com/") and not self.f_repo.text():
            self.f_repo.setText(m.homepage)

    def _generate(self) -> None:
        self.sub_error.setText("")
        rep = self.report
        if rep is None or rep.manifest is None or not rep.sha256:
            self.sub_error.setText("Check the release ZIP first.")
            return
        platforms = [p for p, c in (("windows", self.f_win), ("linux", self.f_linux)) if c.isChecked()]
        tags = [t.strip().lower() for t in self.f_tags.text().split(",") if t.strip()]
        try:
            sub = subm.build_submission(
                rep.manifest, sha256=rep.sha256, size=rep.size, repository=self.f_repo.text(), tag=self.f_tag.text(),
                asset=self.f_asset.text(), publisher_name=self.f_publisher.text(),
                category=self.f_category.currentData(), tags=tags, license_name=self.f_license.text(),
                platforms=platforms, changelog=self.f_changelog.text(), icon=self.f_icon.text())
        except AppError as e:
            self.sub_error.setText(e.user_message)
            return
        self._submission = sub
        self.sub_out.setPlainText(subm.submission_json(sub))
        self.copy_btn.setEnabled(True)
        self.open_btn.setEnabled(True)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.sub_out.toPlainText())
        self.store.ctx.bus.toast.emit("Submission copied", "success")

    def _open_submit(self) -> None:
        self._copy()
        _open(self.store.registry.new_submission_url(self._submission["id"]))

    # -- status -------------------------------------------------------------------------------------------
    def _status_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 12, 8, 4)
        v.setSpacing(10)
        v.addWidget(label("Your pull requests in the registry repository (public GitHub search, no sign-in).",
                          "subtle", wrap=True))
        self.user = QLineEdit(self.store.ctx.settings.get("plugin_store_github_user") or "")
        self.user.setPlaceholderText("GitHub user name")
        self.user.returnPressed.connect(self._check_status)
        v.addLayout(hbox(self.user, button("Check", "refresh", "primary", on_click=self._check_status)))
        self.status_box = QVBoxLayout()
        v.addLayout(self.status_box)
        v.addStretch(1)
        return _scroll(w)

    def _check_status(self) -> None:
        from app.ui.components.plugin_store.common import clear_layout
        clear_layout(self.status_box)
        user = self.user.text().strip()
        self.store.ctx.settings.set("plugin_store_github_user", user)
        self.status_box.addWidget(label("Checking…", "muted"))

        def done(rows: list[dict]) -> None:
            clear_layout(self.status_box)
            if not rows:
                self.status_box.addWidget(label("No pull requests found.", "muted"))
            for r in rows:
                role = {"merged": "badge-success", "open": "badge-accent", "closed": "badge"}.get(r["state"], "badge")
                row = QHBoxLayout()
                row.addWidget(label(r["state"].capitalize(), role))
                link = label(f"#{r['number']} " + _link(r["url"], r["title"]), wrap=True)
                link.setTextFormat(Qt.RichText)
                link.setOpenExternalLinks(True)
                row.addWidget(link, 1)
                row.addWidget(label(r["updated_at"][:10], "subtle"))
                self.status_box.addLayout(row)

        def failed(e: BaseException) -> None:
            clear_layout(self.status_box)
            self.status_box.addWidget(label(error_text(e), "danger", wrap=True))
        run_task(subm.submission_status, self.store.client, self.store.registry, user, on_done=done,
                 on_error=failed, context=self)


def _link(url: str, text: str) -> str:
    if url.startswith("https://github.com/"):
        return f"<a href='{escape(url, quote=True)}'>{escape(text)}</a>"
    return escape(text)


def _open(url: str) -> None:
    if url.startswith("https://"):
        QDesktopServices.openUrl(QUrl(url))
