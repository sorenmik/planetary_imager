"""Report a problem: a text with what the program knows, to read, edit and post (report.py). Nothing is sent from
here: GitHub's page opens in the browser with the text filled in, or the text is copied for the forum."""
from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout)

from .. import config, report


def open_log_folder() -> None:
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(config.CONFIG_DIR)))


class ReportDialog(QDialog):
    def __init__(self, parent, facts: list[str], messages: list[str]) -> None:
        super().__init__(parent)
        from .widgets import tip

        self.setWindowTitle("Report a problem")
        self.resize(720, 560)
        lay = QVBoxLayout(self)
        intro = QLabel("Something wrong, missing or confusing? Write it at the top, and look through the rest: it helps "
                       "to find the cause. The program sends nothing by itself.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.text = QPlainTextEdit(report.compose(facts, messages))
        tip(self.text, "The report. Everything can be changed or deleted before you post it.")
        lay.addWidget(self.text)
        self.state = QLabel("")
        self.state.setWordWrap(True)
        lay.addWidget(self.state)
        row = QHBoxLayout()
        self.github_b = QPushButton("Open GitHub")
        self.copy_b = QPushButton("Copy")
        self.folder_b = QPushButton("Open log folder")
        self.close_b = QPushButton("Close")
        for b in (self.github_b, self.copy_b, self.folder_b):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.close_b)
        lay.addLayout(row)
        tip(self.github_b, "Open a new issue on the project's GitHub page in the browser, with this text filled in. You "
                           "need a (free) GitHub account, and everybody can read what you post.")
        tip(self.copy_b, "Copy the text, for example to paste it in the forum where you found the program. No account "
                         "on GitHub needed.")
        tip(self.folder_b, "Open the folder with the log file (app.log) and the settings.")
        tip(self.close_b, "Close without reporting.")
        self.github_b.clicked.connect(self._github)
        self.copy_b.clicked.connect(self._copy)
        self.folder_b.clicked.connect(open_log_folder)
        self.close_b.clicked.connect(self.reject)
        self.text.setFocus()

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.text.toPlainText())
        self.state.setText("Copied. Paste it in the forum where you found the program.")

    def _github(self) -> None:
        text = self.text.toPlainText()
        QApplication.clipboard().setText(text)  # (a long text does not fit in the address)
        QDesktopServices.openUrl(QUrl(report.issue_url(text)))
        self.state.setText("GitHub opens in your browser. Give the issue a title and press Submit there. The text is "
                           "also on your clipboard.")
