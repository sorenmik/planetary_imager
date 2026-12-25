"""The Help window (at the right end of the toolbar, or F1). It opens on the keyboard shortcuts (from ``shortcuts``).
The About tab has the version, the licence, and the credits: every camera maker whose SDK is included (with the SDK's
version), the other makers whose cameras are supported with their own software's library, the data the app downloads and
the libraries it is built with. The last tab holds the licence texts. Both come from ``planetary_imager.credits``."""
from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QPlainTextEdit, QTabWidget, QTextBrowser, QVBoxLayout

from .. import credits, update
from . import shortcuts


#: a note under an entry: dimmed, not italic (the theme's font has no italic, so Qt would use another font)
NOTE = '<br><span style="color:#8a8a8a">'


def about_html(settings=None) -> str:
    e = html.escape
    sdks = credits.included_sdks(settings)
    parts = [f"<h2>Planetary Imager {e(update.version_text())}</h2>",
             "<p>Capture software for imaging the Moon and the planets.</p>",
             f"<p>Free and open source under the MIT licence (the Licences tab).<br>{e(credits.COPYRIGHT)}<br>"
             f'<a href="{credits.HOMEPAGE}">{e(credits.HOMEPAGE.removeprefix("https://"))}</a></p>',
             f"<p>Made by {e(credits.AUTHOR)}, for everyone who likes to look up. Ideas and feedback are always welcome: "
             f'<a href="mailto:{credits.AUTHOR_EMAIL}">{e(credits.AUTHOR_EMAIL)}</a></p>',
             "<h3>Camera SDKs included</h3>"]
    if sdks:
        parts.append("<p>Planetary Imager includes these camera makers' libraries, unchanged, with their licence "
                     "or permission. Thank you to each of them.</p><ul>")
        for c in sdks:
            line = f"<b>{e(c.maker.name)}</b>: {e(credits.sdk_detail(c))}"
            if c.chosen:
                line += f"{NOTE}Camera setup uses another copy of this library: {e(c.chosen)}</span>"
            elif not c.present:
                line += f"{NOTE}Not downloaded yet (scripts/fetch_sdks.py).</span>"
            parts.append(f"<li>{line}</li>")
        parts.append("</ul>")
    else:
        parts.append("<p>None on this system.</p>")
    others = [s for s in credits.supported_sdks(settings) if s.included is None]
    if others:
        parts.append("<h3>Other cameras supported</h3><p>These makers' libraries are not included: their cameras "
                     "use the copy that the maker's own software installs (or the one chosen in Camera setup ⚙), "
                     "under the maker's own licence terms.</p><ul>")
        for s in others:
            where = {"installed": f"found on this computer: {s.where}", "chosen": f"chosen in Camera setup: {s.where}",
                     }.get(s.how, "not found on this computer")
            parts.append(f"<li><b>{e(s.maker.name)}</b>: {e(credits.sdk_name(s.maker))}{NOTE}{e(where)}</span></li>")
        parts.append("</ul>")
    parts.append("<p>Any other camera works through ASCOM (Windows), ASCOM Alpaca or INDI, with the driver from its "
                 "maker or the INDI project.</p>")
    parts.append("<h3>Data</h3><ul>" + "".join(f"<li>{e(t)}</li>" for t in credits.data_credits()) + "</ul>")
    parts.append("<h3>Built with</h3><ul>"
                 + "".join(f"<li>{e(name)}{' ' + e(v) if v else ''} ({e(lic)})</li>"
                           for name, v, lic in credits.built_with()) + "</ul>"
                 "<p>Qt is used unchanged under the LGPL v3; its source code is at "
                 '<a href="https://download.qt.io/archive/qt/">download.qt.io</a>. The licence texts are on the '
                 "Licences tab.</p>" if credits.library_licences() else "</ul>")
    return "\n".join(parts)


def licences_text(settings=None) -> str:
    out = []
    for title, text in credits.licence_texts(settings):
        out.append(f"{'=' * 78}\n{title}\n{'=' * 78}\n\n{text}\n")
    return "\n".join(out)


class AboutDialog(QDialog):
    def __init__(self, parent=None, settings=None) -> None:
        # Tool: above the main window, which can be used meanwhile, as a detached tab is. It leaves the keyboard there
        super().__init__(parent, Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Help")
        self.resize(600, 520)
        self.tabs = QTabWidget()
        self.about = QTextBrowser()
        self.about.setOpenExternalLinks(True)
        self.about.setHtml(about_html(settings))
        self.keys = QTextBrowser()
        self.keys.setOpenExternalLinks(True)
        self.keys.setHtml(shortcuts.list_html())
        self.licences = QPlainTextEdit()
        self.licences.setReadOnly(True)
        self.licences.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.licences.setPlainText(licences_text(settings))
        self.tabs.addTab(self.keys, "Shortcuts")
        self.tabs.addTab(self.about, "About")
        self.tabs.addTab(self.licences, "Licences")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.tabs)
        lay.addWidget(buttons)
